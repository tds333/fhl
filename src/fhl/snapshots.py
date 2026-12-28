"""Per-turn snapshots of the working directory, for /undo.

Every folder worked in has one private git repository under ~/.local/share/fhl/snapshots/, shared by all its
work tree is the folder, and before every turn the current files are committed there; /undo compares that
checkpoint with the files now and restores what the turn changed. A session only keeps the list of its own
checkpoints (snapshots.json), so a second session in a folder adds what changed, not another copy of everything.
In a git repository the private one borrows the project's object store (objects/info/alternates): files the project
has committed are already there and are not stored again. Nothing is ever written
to the project's own repository, index or branches. Files the project's .gitignore excludes are not snapshotted (and
so not restored). Sessions from before this keep their own <session>/snapshots.git.
"""

import contextlib
import hashlib
import itertools
import json
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any

from fhl import safepath, session
from fhl.config import SettingsError
from fhl.runtime import sessionconfig
from fhl.runtime.workdir import resolve_workdir

TIMEOUT_S = 30
TOOL_WAIT_S = 2.0
SKIPPED = "File snapshot timed out. File changes from this turn cannot be undone."
LEFT_OUT = "left out: "  # the last line of a checkpoint's message, before a JSON list of paths
# Left out of snapshots: a file larger than this (data, media, archives: rarely what a turn edits, and copying them
# into every session cost seconds before the first model call and hundreds of megabytes per session), and what
# can be made again. A file once left out stays out for the session, so undo never mistakes it for a new file.
MAX_FILE_BYTES = 1024 * 1024
ALWAYS_LEFT_OUT = [
    "node_modules/",
    ".venv/",
    "venv/",
    "__pycache__/",
    "*.pyc",
    ".mypy_cache/",
    ".pytest_cache/",
    ".ruff_cache/",
    ".tox/",
    ".DS_Store",
]
# The project's own .git/config is read by rev-parse here, and core.fsmonitor there would run a command it names.
GIT = ("git", "-c", "core.fsmonitor=false", "-c", "core.quotePath=false")  # paths as they are: 说明.md, not "\350…"
IDENTITY = ["-c", "user.name=fhl", "-c", "user.email=fhl@localhost", "-c", "commit.gpgsign=false"]


class SnapshotError(Exception):
    pass


class SnapshotTimeout(SnapshotError):
    pass


class SnapshotConflict(SnapshotError):
    """Someone changed the same lines a turn changed. Nothing was restored; force=True overwrites *paths*."""

    def __init__(self, paths: list[str]) -> None:
        self.paths = paths
        shown = ", ".join(paths[:10]) + (f" and {len(paths) - 10} more" if len(paths) > 10 else "")
        super().__init__(
            f"{shown} changed after the agent edited {'them' if len(paths) > 1 else 'it'}, in the same "
            "places. Nothing was restored, so those changes are kept."
        )


class SnapshotBlocked(SnapshotError):
    """Files that could not be put back afterwards sit where a file is to return. Nothing was restored, forced or
    not: the person moves *paths* away first."""

    def __init__(self, paths: list[str]) -> None:
        self.paths = paths
        shown = ", ".join(paths[:10]) + (f" and {len(paths) - 10} more" if len(paths) > 10 else "")
        many = len(paths) > 1
        super().__init__(
            f"{shown} {'are' if many else 'is'} in the way of {'files' if many else 'a file'} the agent "
            f"removed, and {'hold' if many else 'holds'} files that could not be put back afterwards. "
            f"Nothing was restored. Move {'them' if many else 'it'} somewhere else, then try again."
        )


def store_for(workdir: Path) -> Path:
    """The folder's snapshot repository, shared by every session that works in it."""
    from fhl.runtime.auth import data_home

    root = data_home()
    key = hashlib.sha256(str(workdir.resolve()).encode("utf-8")).hexdigest()[:16]
    return root / "snapshots" / f"{workdir.resolve().name or 'root'}-{key}"


def ignores_case(folder: Path) -> bool:
    """Whether names in *folder* ignore case, as on a Windows drive in WSL. An entry with a letter in its name tells
    (the same file under the name with its case swapped); the folder's own name speaks for its parent, as a fallback."""
    try:
        entries = list(itertools.islice(folder.iterdir(), 200))
    except OSError:
        return False
    for path in [*entries, folder]:
        swapped = path.name.swapcase()
        if swapped == path.name:
            continue
        try:
            own = os.lstat(path)
        except OSError:
            continue
        try:
            other = os.lstat(path.with_name(swapped))
        except OSError:
            return False
        return (own.st_dev, own.st_ino) == (other.st_dev, other.st_ino)
    return False


def _git_env() -> dict[str, str]:
    """The environment git runs with: no inherited GIT_* variables. The copy can race another thread
    changing os.environ (a test fixture, the UI); retry instead of failing the background snapshot."""
    for _ in range(50):
        try:
            return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        except KeyError, RuntimeError:
            continue
    raise RuntimeError("os.environ kept changing while it was copied for git")


class CheckpointGate:
    """The worker starts with the model. Only the first command starts the extra wait budget."""

    def __init__(self, snapshots: Any, then: Any) -> None:
        self.snapshots = snapshots
        self.then = then
        self.done = threading.Event()
        self.lock = threading.Lock()
        self.deadline: float | None = None
        self.expired = False
        self.recorded = False
        self.committed = False
        self.commit: str | None = None

    def wait(self, timeout: float) -> bool:
        with self.lock:
            if self.deadline is None:
                self.deadline = time.monotonic() + TOOL_WAIT_S
            deadline = self.deadline
        if self.done.wait(min(timeout, max(0, deadline - time.monotonic()))):
            return True
        if time.monotonic() < deadline:
            return False
        with self.lock:
            if not self.recorded and not self.committed:
                self.expired = True
                self.snapshots.disabled = SKIPPED
                self.finish(None)
        return True

    def finish(self, commit: str | None) -> None:
        self.recorded = True
        try:
            self.then(commit)
        finally:
            self.done.set()


def warm_async(workdir: Path) -> threading.Thread:
    """Prepare only a cold shared store. Opening a project must not create a session or an undo point."""

    def run() -> None:
        try:
            store = _Store(workdir, store_for(workdir))
            home = store.git_dir.parent.parent.resolve()
            if store.disabled:
                return
            if home.is_relative_to(workdir.resolve()) or workdir.resolve().is_relative_to(home):
                return
            if (store.git_dir / "HEAD").exists() or session.trust(workdir) is not True:
                return
            with store._locked(blocking=False):
                if not (store.git_dir / "HEAD").exists():
                    store._stage(warm=True)
        except OSError, SnapshotError, SettingsError:
            pass  # Optional: the first turn always makes its own attempt.

    thread = threading.Thread(target=run, name="fhl-snapshot-warm", daemon=True)
    thread.start()
    return thread


class _Store:
    def __init__(self, workdir: Path, git_dir: Path) -> None:
        self.git_dir = git_dir
        self.workdir = workdir
        self.disabled: str | None = None
        self._permanent_disabled = False
        self._worker = threading.local()
        self.lock = threading.RLock()
        self._held = 0
        self._flocked = False
        self._ignore_case: bool | None = None
        home = Path.home().resolve()
        if workdir.resolve() in (home, Path("/")):
            self.disabled = f"undo is off when working directly in {workdir}"
            self._permanent_disabled = True

    def _clear_stale_index_lock(self) -> None:
        try:
            (self.git_dir / "index.lock").unlink(missing_ok=True)
        except OSError:
            pass

    @contextlib.contextmanager
    def _locked(self, *, blocking: bool = True) -> Any:
        """One git at a time in the repository: across threads (the lock) and across processes (a file lock, as
        two fhl processes may work in the same folder at once)."""
        with self.lock:
            if self._held:
                self._held += 1
                try:
                    yield
                finally:
                    self._held -= 1
                return
            self.git_dir.mkdir(parents=True, exist_ok=True)
            with open(self.git_dir / "fhl.lock", "a+") as f:
                flocked = False
                try:
                    import fcntl

                    fcntl.flock(f, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
                    flocked = True
                except ImportError:  # pragma: no cover
                    pass
                except OSError:  # pragma: no cover
                    if not blocking:
                        raise
                self._held = 1
                self._flocked = flocked
                try:
                    if flocked:
                        self._clear_stale_index_lock()
                    yield
                finally:
                    self._held = 0
                    self._flocked = False

    def _check_expired(self) -> None:
        gate = getattr(getattr(self, "_worker", None), "gate", None)
        if gate and gate.expired:
            raise SnapshotTimeout(SKIPPED)

    def _git(self, *args: str, check: bool = True, stdin: str | None = None, warm: bool = False) -> str:
        env = _git_env()
        if warm:
            env["GIT_INDEX_FILE"] = str((self.git_dir / "warm-index").resolve())
        # The repository sits on the data home's file system. Where the work tree's ignores case and that one does
        # not (a Windows drive in WSL), git must compare names as the work tree does: otherwise a case-only rename
        # looks like a new file beside the old one, and undo deletes the only copy.
        if self._ignore_case is None:
            self._ignore_case = ignores_case(self.workdir)
        case = ["-c", "core.ignorecase=true"] if self._ignore_case else []
        with self._locked():
            self._check_expired()
            try:
                out = subprocess.run(
                    [*GIT, *case, f"--git-dir={self.git_dir}", f"--work-tree={self.workdir}", *IDENTITY, *args],
                    cwd=self.workdir,
                    check=False,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=TIMEOUT_S,
                    env=env,
                    input=stdin,
                )
            except FileNotFoundError:
                self._permanent_disabled = True
                raise SnapshotError("git is not installed") from None
            except subprocess.TimeoutExpired:
                if self._flocked:
                    self._clear_stale_index_lock()
                raise SnapshotTimeout(f"snapshot took longer than {TIMEOUT_S}s (too many files?)") from None
        if check and out.returncode != 0:
            raise SnapshotError((out.stderr or out.stdout).strip()[:500])
        return out.stdout

    def _borrow_objects(self) -> None:
        """In a git repository: read the project's objects instead of storing a copy (never written to)."""
        env = _git_env()
        try:
            out = subprocess.run(
                [*GIT, "rev-parse", "--git-common-dir"],
                check=False,
                cwd=self.workdir,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_S,
                env=env,
            )
        except OSError, subprocess.SubprocessError:
            return
        common = out.stdout.strip() if out.returncode == 0 else ""
        objects = (self.workdir / common).resolve() / "objects" if common else None
        if objects and objects.is_dir() and objects.resolve() != (self.git_dir / "objects").resolve():
            (self.git_dir / "objects" / "info").mkdir(parents=True, exist_ok=True)
            (self.git_dir / "objects" / "info" / "alternates").write_text(str(objects) + "\n", encoding="utf-8")

    def _has_commit(self, path: str) -> bool:
        env = _git_env()
        try:
            return (
                subprocess.run(
                    [*GIT, "rev-parse", "--verify", "-q", "HEAD"],
                    check=False,
                    cwd=self.workdir / path,
                    capture_output=True,
                    timeout=TIMEOUT_S,
                    env=env,
                ).returncode
                == 0
            )
        except OSError, subprocess.SubprocessError:
            return False

    def _stage(self, *, warm: bool = False) -> list[str]:
        """Bring the index up to the files now. Returns the nested repositories it had to skip."""
        if not (self.git_dir / "HEAD").exists():
            self._git("init", "-q")
            (self.git_dir / "info").mkdir(exist_ok=True)
            with open(self.git_dir / "info" / "exclude", "a", encoding="utf-8", newline="\n") as f:
                f.write("\n".join(ALWAYS_LEFT_OUT) + "\n")
            (self.git_dir / "workdir").write_text(str(self.workdir.resolve()) + "\n", encoding="utf-8")
            self._borrow_objects()
        pending = None
        if not warm and (self.git_dir / "warm-index").is_file():
            pending = self._reuse_index()
        skip = self._skipped_paths(warm, pending)
        self._git("add", "-A", "--", ".", *(f":(exclude,literal){p.rstrip('/')}" for p in skip), warm=warm)
        return skip

    def _reuse_index(self) -> str | None:
        cached = self.git_dir / "warm-index"
        try:
            pending = self._git("ls-files", "--modified", "--others", "--exclude-standard", "-z", warm=True)
            ignored = self._git("ls-files", "--cached", "--ignored", "--exclude-standard", "-z", warm=True)
            paths = [path for path in ignored.split("\0") if path]
            for i in range(0, len(paths), 200):
                self._git("update-index", "--force-remove", "--", *paths[i : i + 200], warm=True)
            cached.replace(self.git_dir / "index")
            return pending
        except SnapshotError, OSError:
            cached.unlink(missing_ok=True)
            self._check_expired()
            return None

    def _skipped_paths(self, warm: bool, pending: str | None) -> list[str]:
        big: list[str] = []
        nested: list[str] = []
        files = pending if pending is not None else self._git("ls-files", "--others", "--exclude-standard", "-z")
        for path in files.split("\0"):
            self._check_expired()
            if path.endswith("/"):
                nested.append(path)
                continue
            try:
                if path and (self.workdir / path).stat().st_size > MAX_FILE_BYTES:
                    big.append(path)
            except OSError:
                continue
        self._check_expired()
        unborn = [p for p in nested if not self._has_commit(p)]
        if warm:
            return unborn + big
        if big:
            if pending is not None:
                for i in range(0, len(big), 200):
                    self._git("update-index", "--force-remove", "--", *big[i : i + 200])
            with open(self.git_dir / "info" / "exclude", "a", encoding="utf-8", newline="\n") as f:
                f.write("".join("/" + _literal(p) + "\n" for p in big))
        return unborn


class Snapshots(_Store):
    def __init__(self, session_dir: Path, workdir: Path) -> None:
        own = session_dir / "snapshots.git"
        super().__init__(workdir, own if (own / "HEAD").exists() else store_for(workdir))
        self.index = session_dir / "snapshots.json"
        self._consecutive_timeouts = 0
        self._left_out_at: dict[str, set[str]] = {}
        self.overwritten: tuple[str, list[str]] | None = None

    def entries(self) -> list[dict[str, Any]]:
        try:
            return json.loads(self.index.read_text(encoding="utf-8"))
        except FileNotFoundError, ValueError:
            return []

    def has_checkpoint(self, commit: str) -> bool:
        """Whether *commit* is still one of this session's checkpoints (an undo drops it)."""
        return any(entry.get("commit") == commit for entry in self.entries())

    def _checkpoint_index(self, commit: str, entries: list[dict[str, Any]]) -> int:
        at = next((i for i, entry in enumerate(entries) if entry.get("commit") == commit), None)
        if at is None:
            raise SnapshotError("That file checkpoint is no longer in this session; only the conversation can go back.")
        return at

    def _save(self, entries: list[dict[str, Any]]) -> None:
        """Through a temporary file: an interrupted write must not leave a truncated index that reads as no
        checkpoints at all (which silently drops the file history of every turn)."""
        tmp = self.index.with_name(f".{self.index.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(entries, indent=1) + "\n", encoding="utf-8")
            os.replace(tmp, self.index)
        except BaseException:
            with contextlib.suppress(OSError):  # Cleanup must not hide the original write error.
                tmp.unlink()
            raise

    def _commit(self, message: str, list_left_out: bool = False) -> str:
        with self._locked():
            skipped = self._stage()
            if list_left_out:
                message += f"\n\n{LEFT_OUT}{json.dumps(self._ignored() + skipped)}"
            self._git("commit", "-q", "--allow-empty", "--no-verify", "-F", "-", stdin=message)
            return self._git("rev-parse", "HEAD").strip()

    def _ignored(self) -> list[str]:
        rows = self._git(
            "status",
            "--porcelain",
            "-z",
            "--no-renames",
            "--untracked-files=all",
            "--ignored=matching",
            "--ignore-submodules=all",
        ).split("\0")
        return [row[3:] for row in rows if row.startswith("!! ")]

    def _left_out(self, commit: str) -> set[str]:
        if commit not in self._left_out_at:
            last = self._git("show", "-s", "--format=%B", commit).strip().rpartition("\n")[2]
            self._left_out_at[commit] = set(json.loads(last[len(LEFT_OUT) :]) if last.startswith(LEFT_OUT) else [])
        return self._left_out_at[commit]

    def _was_left_out(self, commit: str, path: str) -> bool:
        left_out = self._left_out(commit)
        return path in left_out or any(f"{folder}/" in left_out for folder in PurePosixPath(path).parents)

    def checkpoint_async(
        self, label: str, then: Any, lock: Any = None, *, after: threading.Event | None = None
    ) -> CheckpointGate:
        """checkpoint() in a thread of its own, so a turn's first model call does not wait for it; *then* gets the
        commit. Commands wait on the returned gate, with a bounded budget starting at the first command."""
        gate = CheckpointGate(self, then)
        guard = contextlib.ExitStack()
        guard.enter_context(session.checkpointing(self.index.parent))

        def run() -> None:
            commit = None
            try:
                with guard:
                    self._worker.gate = gate
                    if after is not None:
                        after.wait()
                    if not gate.expired:
                        if lock is not None:
                            with lock:
                                commit = self.checkpoint(label)
                        else:
                            commit = self.checkpoint(label)
            finally:
                with gate.lock:
                    if not gate.recorded:
                        if gate.committed:
                            commit = gate.commit
                        gate.finish(commit)

        try:
            threading.Thread(target=run, name="fhl-snapshot", daemon=True).start()
        except BaseException:
            guard.close()
            raise
        return gate

    def checkpoint(self, label: str) -> str | None:
        if self._permanent_disabled:
            return None
        gate = getattr(getattr(self, "_worker", None), "gate", None)
        try:
            commit = self._commit(f"before: {label[:200]}", list_left_out=True)
        except SnapshotError as exc:
            with gate.lock if gate else contextlib.nullcontext():
                if gate and gate.expired:
                    return None
                self._consecutive_timeouts = self._consecutive_timeouts + 1 if isinstance(exc, SnapshotTimeout) else 0
                if self._consecutive_timeouts >= 2:
                    self._permanent_disabled = True
                reason = "for this session" if self._permanent_disabled else "until the next checkpoint succeeds"
                self.disabled = f"undo is off {reason}: {exc}"
            return None
        with self._locked():
            entries = self.entries()
            with gate.lock if gate else contextlib.nullcontext():
                if gate and gate.expired:
                    return None
                entries.append(
                    {"commit": commit, "label": label[:200], "time": time.time(), "owner": self.index.parent.name}
                )
                self._save(entries)
                self._consecutive_timeouts = 0
                self.disabled = None
                if gate:
                    gate.committed = True
                    gate.commit = commit
        return commit

    def drop(self, commit: str) -> bool:
        """Forget one checkpoint, under the lock so a checkpoint another process adds meanwhile is not lost."""
        with self._locked():
            entries = self.entries()
            kept = [entry for entry in entries if entry.get("commit") != commit]
            if len(kept) == len(entries):
                return False
            self._save(kept)
            return True

    def finish(self, commit: str, end: str) -> None:
        """Record the end of a turn, so undo cannot claim later edits as that turn's work."""
        with self._locked():
            entries = self.entries()
            for entry in entries:
                if entry["commit"] == commit:
                    entry.update(end=end, end_time=time.time())
            self._save(entries)

    def plan(self, entries: list[dict[str, Any]]) -> tuple[str, list[tuple[str, str, Any, str]]] | None:
        """What going back before *entries* (oldest first) does to each file they changed, as (path, how, result,
        source). The turns' own edits are taken back newest first, as `git revert` would, so what changed between
        and after them stays. *how*: "restore" (no one else touched it), "kept" (taken back around someone else's
        change), "conflict" (someone changed the same lines; *result* is then the file before the first turn).
        *result*: (mode, object) from commit *source*, merged bytes, or None (no file). Also returns the commit of
        the files now. None for older checkpoints without an end boundary."""
        if not entries or not all(e.get("end") for e in entries):
            return None  # Older snapshots have no end boundary; their original semantics are retained.
        first, last = entries[0], entries[-1]
        # Checkpoints can overlap across processes. A whole-folder snapshot cannot establish authorship then.
        root = self.index.parent.parent
        for index in root.glob("*/snapshots.json"):
            if index == self.index:
                continue
            try:
                others = json.loads(index.read_text(encoding="utf-8"))
                cfg = json.loads(sessionconfig.path(index.parent).read_text(encoding="utf-8"))
            except OSError, ValueError:
                continue
            recorded = session.info(index.parent).get("cwd")
            fallback = Path(recorded) if isinstance(recorded, str) and recorded else None
            if resolve_workdir(cfg, fallback) != self.workdir.resolve():
                continue
            for other in others:
                if other.get("owner") != index.parent.name or other.get("commit") in {e["commit"] for e in entries}:
                    continue
                if other.get("time", 0) < last["end_time"] and other.get("end_time", float("inf")) > first["time"]:
                    raise SnapshotError(
                        "Another session overlapped this turn in the same folder. Authorship is "
                        "ambiguous; review the diff and restore individual changes in Git, or use "
                        "separate worktrees for parallel work."
                    )
        now = self._commit("before safe restore")
        owned = sorted(
            {
                p
                for e in entries
                for _, p in self._pairs(self._git("diff", "--name-status", "--no-renames", "-z", e["commit"], e["end"]))
            }
        )
        trees = {c: self._tree(c, owned) for c in {now, *(e[k] for e in entries for k in ("commit", "end"))}}
        out = []
        for path in owned:
            result: Any = trees[now].get(path)
            how, source = "restore", now
            for entry in reversed(entries):
                before, after = trees[entry["commit"]].get(path), trees[entry["end"]].get(path)
                if before == after or before is None and self._was_left_out(entry["commit"], path):
                    continue
                if result == after:
                    result, source = before, entry["commit"]
                    continue
                merged = self._merge(result, after, before)
                if merged is None:
                    how, source = "conflict", first["commit"]
                    result = trees[source].get(path)
                    break
                result, how = merged, "kept"
            unchanged = (
                result == trees[now].get(path)
                or isinstance(result, bytes)
                and result == self._text(trees[now].get(path))
            )
            if not unchanged:
                out.append((path, how, result, source))
        removed = [self.workdir / path for path, _, result, _ in out if result is None]
        out = [
            (path, self._in_the_way(self.workdir, self.workdir / path, removed) or how, result, source)
            if result is not None and path not in trees[now]
            else (path, how, result, source)
            for path, how, result, source in out
        ]
        return now, out

    @staticmethod
    def _in_the_way(root: Path, target: Path, removed: list[Path]) -> str | None:
        if not os.path.lexists(target):
            return None
        try:
            safepath.check_within(root, target)
        except safepath.OutsideRoot:
            return "conflict"
        if target.is_dir() and not target.is_symlink():
            found = [
                Path(folder) / name
                for folder, dirs, files in os.walk(target)
                for name in files + [d for d in dirs if (Path(folder) / d).is_symlink()]
            ]
            if not found:
                return "conflict"
        else:
            found = [target]
        going = set()
        for path in removed:
            try:
                info = os.lstat(path)
            except OSError:
                continue
            going.add((info.st_dev, info.st_ino))
        return "blocked" if any((info.st_dev, info.st_ino) not in going for info in map(os.lstat, found)) else None

    def _tree(self, commit: str, paths: list[str]) -> dict[str, tuple[str, str]]:
        """path -> (mode, object id) in *commit*, for those of *paths* it has."""
        wanted, found = set(paths), {}
        for i in range(0, len(paths), 200):
            for row in self._git("ls-tree", "-r", "-z", "--full-tree", commit, "--", *paths[i : i + 200]).split("\0"):
                meta, _, path = row.partition("\t")
                if path in wanted:
                    mode, _, oid = meta.split(" ")
                    found[path] = (mode, oid)
        return found

    def _blob(self, oid: str) -> bytes:
        env = _git_env()
        out = subprocess.run(
            [*GIT, f"--git-dir={self.git_dir}", "cat-file", "blob", oid],
            check=False,
            capture_output=True,
            timeout=TIMEOUT_S,
            env=env,
        )
        if out.returncode != 0:
            raise SnapshotError(out.stderr.decode("utf-8", "replace").strip()[:500])
        return out.stdout

    def _text(self, version: Any) -> bytes | None:
        """A version's bytes when lines can be merged: not absent, binary, a link or a nested repository."""
        if isinstance(version, tuple):
            version = self._blob(version[1]) if version[0] in ("100644", "100755") else None
        return version if isinstance(version, bytes) and b"\0" not in version else None

    def _merge(self, ours: Any, base: Any, theirs: Any) -> bytes | None:
        """*ours* with the change from *base* to *theirs* applied, or None when they overlap."""
        texts = [self._text(v) for v in (ours, base, theirs)]
        if any(t is None for t in texts):
            return None
        with tempfile.TemporaryDirectory(prefix="fhl-merge-") as tmp:
            names = []
            for name, data in zip(("current", "turn-end", "turn-start"), texts):
                assert data is not None
                (Path(tmp) / name).write_bytes(data)
                names.append(str(Path(tmp) / name))
            try:
                out = subprocess.run(
                    [*GIT, "merge-file", "-p", *names], check=False, capture_output=True, timeout=TIMEOUT_S
                )
            except OSError, subprocess.SubprocessError:
                return None
        return out.stdout if out.returncode == 0 else None

    def changes_since(self, commit: str) -> list[tuple[str, str]]:
        """(status, path) for every file that differs between *commit* and the files now: A added, M modified,
        D deleted since the checkpoint."""
        now = self._commit("now")
        pairs = self._pairs(self._git("diff", "--name-status", "--no-renames", "-z", commit, now))
        return [(status, path) for status, path in pairs if status != "A" or not self._was_left_out(commit, path)]

    def diff(
        self,
        commit: str,
        to: str | None = None,
        max_chars: int = 400_000,
        path: str = "",
        paths: list[str] | None = None,
    ) -> dict[str, Any]:
        """What changed between *commit* and *to* (the files now when None): each file with its status and line
        counts, and the unified diff (cut at *max_chars*). *path* narrows it to a file or a folder."""
        spec = ["--", path] if path else ["--", *(f":(literal){p}" for p in paths)] if paths else []
        with self._locked():
            to = to or self._commit("now")
            status = {
                path: state
                for state, path in self._pairs(
                    self._git("diff", "--name-status", "--no-renames", "-z", commit, to, *spec)
                )
            }
            files = []
            for row in self._git("diff", "--numstat", "--no-renames", "-z", commit, to, *spec).split("\0"):
                added, _, rest = row.partition("\t")
                deleted, _, path = rest.partition("\t")
                if path:
                    files.append(
                        {
                            "path": path,
                            "status": status.get(path, "M"),
                            "binary": added == "-",
                            "added": int(added) if added.isdigit() else 0,
                            "deleted": int(deleted) if deleted.isdigit() else 0,
                        }
                    )
            patch = (
                self._git("diff", "--no-renames", "--no-color", "--no-ext-diff", "--unified=3", commit, to, *spec)
                if max_chars
                else ""
            )
        cut = len(patch) > max_chars
        return {"commit": commit, "to": to, "files": files, "patch": patch[:max_chars], "cut": cut}

    @staticmethod
    def _pairs(out: str) -> list[tuple[str, str]]:
        parts = [p for p in out.split("\0") if p]
        return [(parts[i], parts[i + 1]) for i in range(0, len(parts) - 1, 2)]

    def undo(
        self, require_end: bool = False, force: bool = False
    ) -> tuple[dict[str, Any], list[tuple[str, str]]] | None:
        """Take back the last turn's edits and drop its checkpoint. Returns (checkpoint, changes), or None."""
        with self._locked():
            entries = self.entries()
            if not entries:
                return None
            last = entries[-1]
            planned = self.plan([last])
            if require_end and planned is None:
                raise SnapshotError(
                    "This checkpoint has no recorded turn end. Its authorship cannot be established; "
                    "inspect the diff and restore individual files in Git instead."
                )
            changes = self._restore(last["commit"]) if planned is None else self._apply(*planned, force=force)
            self._save(entries[:-1])
        return last, changes

    def restore_to(self, commit: str, require_end: bool = False, force: bool = False) -> list[tuple[str, str]]:
        """Rewind: take back the edits of the turns from *commit* on, which and the later checkpoints are dropped.
        A change someone else made to the same lines stops it (SnapshotConflict) unless *force*; the files as they
        were are then in `overwritten` for restore_paths()."""
        with self._locked():
            entries = self.entries()
            at = self._checkpoint_index(commit, entries)
            planned = self.plan(entries[at:])
            if require_end and planned is None:
                raise SnapshotError("These checkpoints have no recorded turn end. Use Git to restore reviewed files.")
            changes = self._restore(commit) if planned is None else self._apply(*planned, force=force)
            self._save(entries[:at])
        return changes

    def _apply(self, now: str, steps: list[tuple[str, str, Any, str]], force: bool = False) -> list[tuple[str, str]]:
        blocked = [path for path, how, _, _ in steps if how == "blocked"]
        if blocked:
            raise SnapshotBlocked(blocked)
        conflicts = [path for path, how, _, _ in steps if how == "conflict"]
        if conflicts and not force:
            raise SnapshotConflict(conflicts)
        current = self._tree(now, [path for path, *_ in steps])
        changes = [(_status(current.get(path), result), path) for path, _, result, _ in steps]
        self._check_restore(changes)
        by_source: dict[str, list[str]] = {}
        for path, _, result, source in steps:
            if result is None:
                self._remove(path)
            elif isinstance(result, bytes):
                self._clear_dir(path)
                safepath.write_bytes(self.workdir, self.workdir / path, result)
            else:
                self._clear_dir(path)
                by_source.setdefault(source, []).append(path)
        for source, paths in by_source.items():
            for i in range(0, len(paths), 200):
                self._git("checkout", source, "--", *(f":(literal){p}" for p in paths[i : i + 200]))
        # The files as they were, should the person want back what the overwrite replaced.
        self.overwritten = (now, conflicts) if conflicts else None
        return changes

    def restore_paths(self, commit: str, paths: list[str]) -> list[tuple[str, str]]:
        """Put back only *paths*, of the files that changed since *commit*; the checkpoint stays."""
        wanted = set(paths)
        with self._locked():
            return self._restore(commit, [c for c in self.changes_since(commit) if c[1] in wanted])

    def _check_restore(self, changes: list[tuple[str, str]]) -> None:
        """Gitlinks save commit IDs, not the repositories that a directory replacement would erase."""

        def check(directory: Path) -> None:
            try:
                (directory / ".git").lstat()
            except FileNotFoundError, NotADirectoryError:
                return
            path = directory.relative_to(self.workdir).as_posix()
            raise SnapshotError(
                f"Cannot restore files: nested Git repository at {path}. "
                "The checkpoint does not contain its files or history. "
                "No files were changed; checkpoints were kept. "
                "Restore other files individually or use Git for this repository."
            )

        def unreadable(error: OSError) -> None:
            raise error

        checked: set[Path] = set()
        try:
            for _, path in changes:
                target = self.workdir / path
                # Every path is checked before anything changes: a link on the way would carry the restore out of
                # the working folder, so the whole restore is refused rather than done in part.
                try:
                    safepath.check_within(self.workdir, target)
                except safepath.OutsideRoot:
                    raise SnapshotError(
                        f"Cannot restore files: {path} is reached through a link or lies outside "
                        f"{self.workdir}. No files were changed; checkpoints were kept."
                    ) from None
                # Old file paths can now be inside a repository, even when that repository is not selected.
                for parent in target.parents:
                    if parent == self.workdir or parent in checked:
                        break
                    check(parent)
                    checked.add(parent)
                if target.is_dir() and not target.is_symlink():
                    # Do not follow links: removing a link does not remove the repository it points to.
                    for directory, _, _ in os.walk(target, onerror=unreadable, followlinks=False):
                        check(Path(directory))
        except OSError as exc:
            raise SnapshotError(
                f"Cannot check restore paths: {exc}. No files were changed; checkpoints were kept."
            ) from None

    def _remove(self, path: str) -> None:
        target = self.workdir / path
        safepath.remove(self.workdir, target)
        parent = target.parent
        while parent != self.workdir and not parent.is_symlink() and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent

    def _clear_dir(self, path: str) -> None:
        target = self.workdir / path
        if target.is_dir() and not target.is_symlink():
            safepath.remove(self.workdir, target)

    def _restore(self, commit: str, changes: list[tuple[str, str]] | None = None) -> list[tuple[str, str]]:
        if changes is None:
            changes = self.changes_since(commit)
        self._check_restore(changes)
        to_checkout: list[str] = []
        for status, path in changes:
            if status == "A":
                self._remove(path)
            else:
                self._clear_dir(path)
                to_checkout.append(path)
        for i in range(0, len(to_checkout), 200):
            self._git("checkout", commit, "--", *(f":(literal){p}" for p in to_checkout[i : i + 200]))
        return changes


def _status(now: Any, result: Any) -> str:
    """As changes_since() says it: A (the file is there now, and goes), D (it is not, and comes back), M."""
    return "D" if now is None else "A" if result is None else "M"


def _literal(path: str) -> str:
    """A path as a gitignore pattern that matches only itself."""
    out = "".join("\\" + ch if ch in "*?[]\\!#" else ch for ch in path)
    return out[:-1] + "\\ " if out.endswith(" ") else out
