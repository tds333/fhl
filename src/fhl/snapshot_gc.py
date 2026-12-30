"""Collect only objects that no session in a shared snapshot store still needs."""

import json
import re
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path

from fhl import safepath, session, snapshots
from fhl.runtime import sessionconfig
from fhl.runtime.workdir import resolve_workdir

DAY = 86400
PIN = "refs/fhl/"


def _workdir(folder: Path) -> Path:
    cfg = sessionconfig.path(folder)
    if cfg.is_symlink():
        raise ValueError("linked session metadata")
    settings = sessionconfig.read(folder)
    if not settings.get("workdir"):
        recorded = folder / "session.json"
        if recorded.is_symlink():
            raise ValueError("linked session metadata")
        data = json.loads(recorded.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not data.get("cwd"):
            raise ValueError("unknown original working directory")
        settings["workdir"] = data["cwd"]
    # The collector's cwd is not necessarily the cwd in which the user started the session.
    if not Path(settings["workdir"]).expanduser().is_absolute():
        raise ValueError("unknown original working directory")
    return resolve_workdir(settings)


def _live(store: snapshots._Store) -> set[str]:
    """Scan under the writer lock. Unknown history must not be interpreted as unused."""
    private = store.git_dir.name == "snapshots.git"
    home = store.git_dir.parent.parent
    folders = [home] if private else [home / "sessions", home / "trash"]
    live = set()
    for folder in folders:
        if not folder.exists():
            continue
        if folder.is_symlink():
            raise ValueError("linked session root")
        for d in [store.git_dir.parent] if private else folder.iterdir():
            if not d.is_dir() or d.is_symlink():
                continue
            index = d / "snapshots.json"
            if index.is_symlink():
                raise ValueError("linked session metadata")
            if not private:
                if not index.is_file() or (d / "snapshots.git" / "HEAD").exists():
                    continue
                if _workdir(d) != store.workdir.resolve():
                    continue
            entries = json.loads(index.read_text(encoding="utf-8"))
            if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
                raise TypeError("invalid checkpoint index")
            if folder.name != "trash":
                entries = snapshots.retained(entries)
            for entry in entries:
                live.add(entry["commit"])
                if entry.get("end"):
                    live.add(entry["end"])
    if not all(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", oid) for oid in live):
        raise ValueError("invalid checkpoint")
    return live


def repositories(home: Path):
    """Shared stores and pre-sharing private stores. Trashed private stores stay with their session."""
    root = home / "snapshots"
    if root.is_dir() and not root.is_symlink():
        for repo in sorted(root.iterdir()):
            if repo.is_dir() and not repo.is_symlink() and (repo / "workdir").is_file():
                yield repo
    sessions = home / "sessions"
    if sessions.is_dir() and not sessions.is_symlink():
        for d in sessions.iterdir():
            repo = d / "snapshots.git"
            if not d.is_symlink() and not repo.is_symlink() and (repo / "HEAD").is_file():
                yield repo


def _temporaries(repo: Path, cutoff: float) -> list[Path]:
    stale = []
    objects = repo / "objects"
    if not objects.is_dir() or objects.is_symlink():
        return stale
    for directory in objects.iterdir():
        if not re.fullmatch("[a-f0-9]{2}", directory.name) or directory.is_symlink() or not directory.is_dir():
            continue
        for path in directory.glob("tmp_obj_*"):
            if path.is_file() and not path.is_symlink() and path.stat().st_mtime < cutoff:
                stale.append(path)
    for path in repo.glob("stage-*"):
        if path.is_dir() and not path.is_symlink() and path.stat().st_mtime < cutoff:
            stale.append(path)
    return stale


def maintain(
    repo: Path,
    *,
    dry: bool = False,
    remove: Callable[[Path, str], None] | None = None,
    missing_before: float | None = None,
) -> list[str]:
    """Never run GC in a project repository. Leave recent objects alone even after losing their last pin."""
    actions = []
    try:
        managed = (
            repo.parent,
            repo,
            repo / "workdir",
            repo / "HEAD",
            repo / "objects",
            repo / "refs",
            repo / "fhl.lock",
        )
        if snapshots.fcntl is None or any(p.is_symlink() for p in managed):
            return []
        private = repo.name == "snapshots.git"
        if private:
            if repo.parent.parent != session.sessions_dir() or repo.parent.parent.is_symlink():
                return []
            work = _workdir(repo.parent)
        else:
            work = Path((repo / "workdir").read_text(encoding="utf-8").rstrip("\r\n"))
        store = snapshots._Store(work, repo)
        if not work.exists():
            # Missing mounts look just like deleted folders. Never remove retained or busy stores.
            if not private and remove and missing_before is not None and repo.stat().st_mtime < missing_before:
                if dry and not (repo / "fhl.lock").exists():
                    return []
                with store._locked(blocking=False, cleanup=False):
                    if not _live(store) and not work.exists():
                        remove(repo, f"snapshots/{repo.name} (missing workdir)")
            return []
        if (not private and snapshots.store_for(work) != repo) or not work.is_dir() or not (repo / "HEAD").is_file():
            return []
        if dry and not (repo / "fhl.lock").exists():
            return []
        with store._locked(blocking=False, cleanup=not dry):
            cutoff = time.time() - DAY
            stale = _temporaries(repo, cutoff)
            for path in stale:
                if remove:
                    remove(path, f"{path.relative_to(session.sessions_dir().parent)} (stale temporary data)")
                elif not dry:
                    safepath.remove(repo, path)
            live = _live(store)
            needed = set(live)
            pins = store._git("for-each-ref", "--format=%(refname) %(objectname) %(committerdate:unix)", PIN)
            updates = []
            active = bool(live)
            for row in pins.splitlines():
                ref, oid, stamp = row.split()
                if oid in live:
                    live.remove(oid)
                elif ref == PIN + oid and int(stamp) < cutoff:
                    updates.append(f"delete {ref}\0{oid}\0")
                else:
                    needed.add(oid)
            if updates:
                actions.append(f"  {repo.name}: {len(updates)} unused snapshot references")
            # Old versions attached every snapshot to the same branch. Remove that extra root in the
            # same transaction as the pins, never from a detached HEAD or a branch not written by fhl.
            head = store._git("symbolic-ref", "-q", "HEAD", check=False).strip()
            if head.startswith("refs/heads/"):
                tip = store._git("show", "-s", "--format=%H %ct %ce", "HEAD", check=False).split()
                if len(tip) == 3 and tip[2] == "fhl@localhost" and int(tip[1]) < cutoff:
                    actions.append(f"  {repo.name}: replace legacy snapshot chain with per-checkpoint references")
                    updates.append(f"delete {head}\0{tip[0]}\0")
            if dry:
                return actions
            # Pin still-live legacy commits before any old HEAD or reflog can expire.
            updates.extend(f"update {PIN}{oid}\0{oid}\0\0" for oid in live)
            if updates:
                # Text mode would send CRLF on Windows, leaving a stray CR after each object ID.
                store._git("update-ref", "--stdin", "-z", stdin="".join(updates))
            # Git treats the index as a live root even after the last checkpoint expires.
            if not active:
                for name in ("index", "warm-index"):
                    cache = repo / name
                    if cache.is_file() and cache.stat().st_mtime < cutoff:
                        cache.unlink()
            if shutil.disk_usage(repo).free > snapshots.MIN_FREE_BYTES + snapshots.MAX_TURN_BYTES:
                store.keep_live(needed)
                store._git("-c", "pack.threads=2", "-c", "pack.windowMemory=64m", "gc", "--quiet", "--prune=1.day.ago")
    except (OSError, ValueError, TypeError, AttributeError, KeyError, snapshots.SnapshotError) as exc:
        actions.append(f"  skipped snapshot maintenance for {repo.name}: {exc}")
    return actions


def schedule(repo: Path) -> None:
    """At most one sweep a day. Skip a busy folder instead of queuing behind its next turn."""
    root = repo.parent
    if repo.name == "snapshots.git" and repo.parent.parent == session.sessions_dir():
        root = repo.parent.parent.parent / "snapshots"
    marker = root / ".last-maintenance"
    try:
        if root.name != "snapshots" or root.is_symlink() or marker.is_symlink():
            return
        if marker.exists() and marker.stat().st_mtime > time.time() - DAY:
            return
        root.mkdir(exist_ok=True)
        marker.touch()
    except OSError:
        return

    def run() -> None:
        try:
            for directory in repositories(root.parent):
                created = directory / ("HEAD" if directory.name == "snapshots.git" else "workdir")
                if created.stat().st_mtime < time.time() - DAY:
                    maintain(directory)
        except OSError:
            pass

    threading.Thread(target=run, name="fhl-snapshot-gc", daemon=True).start()
