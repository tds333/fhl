"""Per-turn snapshots of the working directory, for /undo.

Every folder worked in has one private git repository under ~/.local/share/fhl/snapshots/, shared by all its
sessions. Its work tree is the folder, and before every turn the current files are committed there; /undo compares that
checkpoint with the files now and restores what the turn changed. A session only keeps the list of its own
checkpoints (snapshots.json), so a second session in a folder adds what changed, not another copy of everything.
In a git repository the private one borrows the project's object store (objects/info/alternates): files the project
has committed are already there. Uncommitted blobs get a private copy because Git can prune them. Nothing is written
to the project's own repository, index or branches. Files the project's .gitignore excludes are not snapshotted (and
so not restored). Sessions from before this keep their own <session>/snapshots.git.
"""

import contextlib
import hashlib
import itertools
import json
import os
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

from fhl import safepath, session
from fhl.config import SettingsError
from fhl.runtime import sessionconfig
from fhl.runtime.workdir import resolve_workdir

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

TIMEOUT_S = 30
TOOL_WAIT_S = 2.0
SKIPPED = "File snapshot timed out. File changes from this turn cannot be undone."
LEFT_OUT = "left out: "  # the last line of a checkpoint's message, before a JSON list of paths
MAX_FILE_BYTES = 10 * 1024**2
MAX_TURN_BYTES = 100 * 1024**2
MIN_FREE_BYTES = 512 * 1024**2
MAX_CHECKPOINTS = 100
RETENTION_DAYS = 30
DOWNLOAD_SUFFIXES = (".part", ".crdownload", ".download")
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


class SnapshotLimit(SnapshotError):
    pass


class SnapshotTimeout(SnapshotError):
    pass


class SnapshotMissing(SnapshotError):
    """A saved Git object is no longer available in either the private store or its alternate."""


def _is_missing_git_error(message: str | bytes) -> bool:
    if isinstance(message, bytes):
        message = message.decode("utf-8", "replace")
    lowered = message.lower()
    return any(
        part in lowered
        for part in (
            "unable to read tree",
            "unable to read sha1 file",
            "could not read",
            "bad object",
            "bad file",
            "not a tree object",
            "not a valid object name",
            "unknown revision",
            "invalid object",
        )
    )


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
                    try:
                        store._stage(warm=True)
                    except BaseException:
                        (store.git_dir / "warm-index").unlink(missing_ok=True)
                        raise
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
        private = session.sessions_dir().parent.resolve()
        root = workdir.resolve()
        self._private = private.relative_to(root) if private.is_relative_to(root) else None
        self._scope = ["--", f":(exclude,literal){self._private.as_posix()}"] if self._private else []
        if root in (home, private, Path("/")):
            self.disabled = f"undo is off when working directly in {workdir}"
            self._permanent_disabled = True

    def _clear_stale_index_lock(self) -> None:
        for name in ("index.lock", "warm-index.lock"):
            try:
                (self.git_dir / name).unlink(missing_ok=True)
            except OSError:
                pass

    @contextlib.contextmanager
    def _locked(self, *, blocking: bool = True, cleanup: bool = True) -> Any:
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
                if fcntl is not None:
                    try:
                        fcntl.flock(f, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
                        flocked = True
                    except OSError:
                        if not blocking:
                            raise
                self._held = 1
                self._flocked = flocked
                try:
                    if flocked and cleanup:
                        self._clear_stale_index_lock()
                    yield
                finally:
                    self._held = 0
                    self._flocked = False

    def _check_expired(self) -> None:
        gate = getattr(getattr(self, "_worker", None), "gate", None)
        if gate and gate.expired:
            raise SnapshotTimeout(SKIPPED)

    def _git(
        self,
        *args: str,
        check: bool = True,
        stdin: str | None = None,
        warm: bool = False,
        staging: Path | None = None,
        objects: Path | None = None,
    ) -> str:
        env = _git_env()
        if objects is not None:
            env["GIT_OBJECT_DIRECTORY"] = str(objects)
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
                    [
                        *GIT,
                        *case,
                        f"--git-dir={self.git_dir}",
                        f"--work-tree={staging or self.workdir}",
                        *IDENTITY,
                        *args,
                    ],
                    cwd=staging or self.workdir,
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
            message = (out.stderr or out.stdout).strip()[:500]
            raise (SnapshotMissing if _is_missing_git_error(message) else SnapshotError)(message)
        return out.stdout

    def _stage(self, *, warm: bool = False) -> list[str]:
        """Stage only changes. Never let Git reopen a growing download after the size check."""
        try:
            if shutil.disk_usage(self.git_dir).free < MIN_FREE_BYTES + 2 * MAX_TURN_BYTES:
                raise SnapshotLimit("Not enough disk space for a file snapshot.")
            return self._stage_changes(warm)
        except OSError as exc:
            raise SnapshotError(f"Cannot prepare the file snapshot: {exc}") from None

    def _stage_changes(self, warm: bool) -> list[str]:
        if not (self.git_dir / "HEAD").exists():
            self._git("init", "-q")
            (self.git_dir / "info").mkdir(exist_ok=True)
            (self.git_dir / "workdir").write_text(str(self.workdir.resolve()) + "\n", encoding="utf-8")
            self._borrow_objects()
        attrs = self.git_dir / "info" / "attributes"
        if not attrs.exists():
            attrs.write_text("* -text -crlf -filter -ident -working-tree-encoding\n", encoding="utf-8")
        cached = self.git_dir / "warm-index"
        reuse = not warm and cached.is_file()
        index = cached if warm else self.git_dir / "index"
        policy = self.git_dir / "bounded-index"
        if not policy.exists():
            self._upgrade_excludes()
        if not reuse and not index.exists():
            policy.unlink(missing_ok=True)
            self._seed_from_project(warm)
        upgrade = not reuse and not policy.exists() and index.is_file()
        remove: set[str] = set()
        try:
            pending = self._git(
                "ls-files", "--modified", "--others", "--exclude-standard", "-z", *self._scope, warm=reuse or warm
            )
            if self._private:
                # Older indexes and borrowed project trees can already contain these paths.
                tracked = self._git(
                    "ls-files", "--cached", "-z", "--", f":(literal){self._private.as_posix()}", warm=reuse or warm
                )
                remove.update(tracked.split("\0")[:-1])
            # A tracked file can become ignored between any two boundaries.
            ignored = self._git("ls-files", "--cached", "--ignored", "--exclude-standard", "-z", warm=reuse or warm)
            omitted = ignored.split("\0")[:-1]
            remove.update(omitted)
            if reuse:
                cached.replace(index)
        except SnapshotError, OSError:
            if not reuse:
                raise
            cached.unlink(missing_ok=True)
            self._check_expired()
            return self._stage_changes(warm)

        changes = dict.fromkeys(pending.split("\0")[:-1])
        # Neither borrowed trees nor legacy indexes have passed our size and partial-download checks.
        if upgrade:
            for path in self._git("ls-files", "--cached", "-z", *self._scope, warm=warm).split("\0")[:-1]:
                if path.lower().endswith(DOWNLOAD_SUFFIXES) or _too_large(self.workdir / path):
                    changes[path] = None
        added, skipped, links = [], omitted, {}
        remaining = getattr(self._worker, "remaining", MAX_TURN_BYTES)
        with tempfile.TemporaryDirectory(prefix="stage-", dir=self.git_dir) as scratch:
            root = Path(scratch).resolve()
            for name in changes:
                self._check_expired()
                path = name.rstrip("/")
                if path in remove:
                    continue
                source = self.workdir / path
                try:
                    info = source.lstat()
                except FileNotFoundError, NotADirectoryError:
                    remove.add(path)
                    continue
                try:
                    safepath.check_within(self.workdir, source)
                    target = safepath.check_within(root, root / path)
                except safepath.OutsideRoot:
                    raise SnapshotError(f"Cannot snapshot {path}: reached through a link.") from None
                if stat.S_ISDIR(info.st_mode):
                    if not (source / ".git").exists():
                        remove.add(path)  # A file was replaced by a folder.
                        continue
                    # Resolve relative gitfiles in the real submodule, not in the staging folder.
                    head = self._nested_head(path)
                    if head:
                        links[path] = head
                    else:
                        skipped.append(path + "/")
                        remove.add(path)
                    continue
                elif stat.S_ISLNK(info.st_mode):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.symlink_to(os.readlink(source))
                else:
                    size = self._copy_bounded(source, target, info, remaining)
                    if size is None:
                        remove.add(path)
                        skipped.append(path)
                        continue
                    remaining -= size
                added.append(f":(literal){path}\0")
            if remove:
                self._git(
                    "update-index",
                    "--force-remove",
                    "-z",
                    "--stdin",
                    warm=warm,
                    stdin="".join(p + "\0" for p in remove),
                )
            for path, head in links.items():
                self._git("update-index", "--add", "--replace", "--cacheinfo", "160000", head, path, warm=warm)
            # Explicit paths: a new file arriving during the scan must not bypass the budget. Git may read
            # attributes from the index; snapshot bytes are not subject to project clean filters.
            if added:
                self._git(
                    "add",
                    "-f",
                    "--pathspec-from-file=-",
                    "--pathspec-file-nul",
                    warm=warm,
                    staging=root,
                    stdin="".join(added),
                )
        self._protect_index(warm)
        if not warm and not policy.exists():
            policy.touch()
        self._worker.bytes_read = MAX_TURN_BYTES - remaining
        if self._private:
            skipped.append(self._private.as_posix() + "/")
        return skipped

    def _copy_bounded(self, source: Path, target: Path, info: os.stat_result, remaining: int) -> int | None:
        if (
            not stat.S_ISREG(info.st_mode)
            or source.name.lower().endswith(DOWNLOAD_SUFFIXES)
            or info.st_size > MAX_FILE_BYTES
        ):
            return None
        if info.st_size > remaining:
            raise SnapshotLimit("Changes exceed the file snapshot budget. No partial checkpoint was saved.")
        # Bounded read, not copyfile: a background writer can append between lstat and open, or during read.
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            with os.fdopen(os.open(source, flags), "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    return None
                data = stream.read(info.st_size + 1)
        except OSError:
            return None
        if len(data) != info.st_size:
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        if info.st_mode & stat.S_IXUSR:
            target.chmod(0o700)
        return len(data)

    def _upgrade_excludes(self) -> None:
        # Old versions appended absolute patterns for files over 1 MiB. Keep the Git template prefix,
        # built-in exclusions and any custom list we cannot identify as fhl's.
        path = self.git_dir / "info" / "exclude"
        base = "\n".join(ALWAYS_LEFT_OUT) + "\n"
        previous = path.read_text(encoding="utf-8") if path.is_file() else ""
        prefix, block, tail = previous.partition(base)
        if not block:
            with path.open("a", encoding="utf-8", newline="\n") as f:
                f.write(base)
        elif tail and all(line.startswith("/") for line in tail.splitlines()):
            path.write_text(prefix + base, encoding="utf-8", newline="\n")

    def _seed_from_project(self, warm: bool) -> None:
        """Borrow unchanged contents for free. HEAD:./ is scoped to the opened subfolder, not its whole repo."""
        if not (self.git_dir / "objects" / "info" / "alternates").is_file():
            return
        tree = self._project_tree()
        if tree:
            self._git("read-tree", tree, warm=warm)

    def _project_tree(self) -> str:
        env = _git_env()
        try:
            return subprocess.run(
                [*GIT, "rev-parse", "--verify", "-q", "HEAD:./"],
                cwd=self.workdir,
                capture_output=True,
                timeout=TIMEOUT_S,
                env=env,
                text=True,
                check=True,
            ).stdout.strip()
        except OSError, subprocess.SubprocessError:
            return ""  # No commit yet, or this folder is new.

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

    def _project_objects(self) -> Path | None:
        alternates = self.git_dir / "objects" / "info" / "alternates"
        objects = Path(alternates.read_text(encoding="utf-8").rstrip("\r\n")) if alternates.is_file() else None
        return objects if objects and objects.is_dir() else None

    def _missing(self, oids: set[str], objects: Path | None = None) -> set[str]:
        if not oids:
            return set()
        rows = self._git("cat-file", "--batch-check", objects=objects, stdin="".join(f"{oid}\n" for oid in oids))
        return {row.split()[0] for row in rows.splitlines() if row.endswith(" missing")}

    def _walk_tree(self, treeish: str, paths: list[str] | None = None) -> tuple[set[str], dict[str, str]]:
        """Tree IDs and path -> blob IDs reachable from *treeish*, optionally only the requested paths."""
        try:
            root = self._git("rev-parse", f"{treeish}^{{tree}}").strip()
        except OSError as exc:
            raise SnapshotError(f"Cannot read the snapshot: {exc}") from None
        trees, blobs = {root}, {}
        if paths is not None and not paths:
            return trees, blobs
        batches = [f":(literal){path}" for path in paths] if paths else []
        specs = [batches[i : i + 200] for i in range(0, len(batches), 200)] if batches else [[]]
        try:
            for spec in specs:
                args = ["--", *spec] if spec else []
                for row in self._git("ls-tree", "-r", "-t", "-z", "--full-tree", treeish, *args).split("\0"):
                    if not row:
                        continue
                    meta, _, path = row.partition("\t")
                    _, kind, oid = meta.split(" ", 2)
                    if kind == "tree":
                        trees.add(oid)
                    elif kind == "blob":
                        blobs[path] = oid
        except OSError as exc:
            raise SnapshotError(f"Cannot read the snapshot: {exc}") from None
        return trees, blobs

    def _project_layout(self) -> tuple[set[str], set[str]]:
        tree = self._project_tree()
        if not tree:
            return set(), set()
        trees, blobs = self._walk_tree(tree)
        return trees, set(blobs.values())

    def _pack_ids(self, index: Path) -> set[str]:
        with index.open("rb") as stream:
            try:
                out = subprocess.run(
                    [*GIT, f"--git-dir={self.git_dir}", "show-index"],
                    check=False,
                    env=_git_env(),
                    stdin=stream,
                    capture_output=True,
                    text=True,
                    timeout=TIMEOUT_S,
                )
            except subprocess.TimeoutExpired:
                raise SnapshotTimeout("Reading the snapshot pack index timed out.") from None
        if out.returncode != 0:
            raise SnapshotError(out.stderr.strip()[:500])
        return {row.split()[1] for row in out.stdout.splitlines()}

    def _local_objects(self) -> set[str]:
        """Objects stored in the private repository itself, not only in the project's alternate."""
        objects = self.git_dir / "objects"
        own = {path.parent.name + path.name for path in objects.glob("[0-9a-f][0-9a-f]/*")}
        for index in objects.glob("pack/pack-*.idx"):
            own.update(self._pack_ids(index))
        return own

    def _kept_packs(self) -> dict[Path, set[str]]:
        packs = self.git_dir / "objects" / "pack"
        return {
            index.with_suffix(".keep"): self._pack_ids(index)
            for index in packs.glob("pack-*.idx")
            if index.with_suffix(".keep").exists()
        }

    def _marked_objects(self) -> set[str]:
        return {oid for oids in self._kept_packs().values() for oid in oids}

    def _protect_objects(
        self, required: set[str], *, project: Path | None = None, local: set[str] | None = None
    ) -> set[str]:
        """Privately copy required project objects under a keep marker so pruning cannot consume them.
        Returns object IDs that are in neither the project nor the private store."""
        if not required:
            return set()
        project = self._project_objects() if project is None else project
        local = self._local_objects() if local is None else local
        present = required - self._missing(required, project) if project else set()
        missing = required - present - local
        if present:
            need = present - self._marked_objects()
            if need:
                self._keep(need)
        return missing

    def _required_commits(self, commits: set[str], *, ignore_missing: bool = False) -> set[str]:
        head_trees, head_blobs = self._project_layout()
        required: set[str] = set()
        for obj in commits:
            try:
                trees, blobs = self._walk_tree(obj)
            except SnapshotMissing:
                if ignore_missing:
                    continue
                raise
            required.update(trees - head_trees)
            required.update(oid for oid in blobs.values() if oid not in head_blobs)
        return required

    def _protect_commits(self, commits: set[str], *, ignore_missing: bool = False) -> set[str]:
        project = self._project_objects()
        if not project:
            return set()
        required = self._required_commits(commits, ignore_missing=ignore_missing)
        return self._protect_objects(required, project=project)

    def _index_objects(self, warm: bool) -> set[str]:
        name = "warm-index" if warm else "index"
        if not (self.git_dir / name).is_file():
            return set()
        rows = self._git("ls-files", "--stage", "-z", warm=warm).split("\0")
        return {row.partition("\t")[0].split()[1] for row in rows if row and not row.startswith("160000 ")}

    @staticmethod
    def _gone_error(shown: str = "") -> SnapshotError:
        subject = f"Cannot restore {shown}: " if shown else "Cannot restore: "
        return SnapshotError(
            subject + "the saved content is gone, probably because Git cleaned up the project's repository. "
            "No files were changed; checkpoints were kept."
        )

    def _protect_existing(self, commits: set[str]) -> None:
        try:
            self._protect_commits(commits)
        except SnapshotMissing:
            raise self._gone_error() from None

    def _protect_index(self, warm: bool) -> None:
        project = self._project_objects()
        if not project:
            return
        _, head_blobs = self._project_layout()
        required = {oid for oid in self._index_objects(warm) if oid not in head_blobs}
        missing = self._protect_objects(required, project=project)
        if missing:
            raise SnapshotError("Cannot protect the staged files: saved content is no longer available.")

    def _keep(self, oids: set[str]) -> set[Path]:
        """Pack copies of *oids* here. `git gc` drops an object the project has too, unless its pack is marked."""
        if not oids:
            return set()
        packs = self.git_dir / "objects" / "pack"
        names = self._git(
            "pack-objects", "-q", str(packs.resolve() / "pack"), stdin="".join(f"{oid}\n" for oid in sorted(oids))
        ).splitlines()
        marks = {packs / f"pack-{name}.keep" for name in names}
        for mark in marks:
            mark.touch()
        return marks

    def keep_live(self, commits: set[str]) -> None:
        """Before a `git gc` here: keep only the copies that live commits or reusable indexes need."""
        objects, project = self.git_dir / "objects", self._project_objects()
        if not project:
            return
        self._local_objects()  # Verify pack indexes are readable before unreferencing old copies.
        required = self._required_commits(commits, ignore_missing=True)
        _, head_blobs = self._project_layout()
        for warm in (False, True):
            required.update(oid for oid in self._index_objects(warm) if oid not in head_blobs)
        present = required - self._missing(required, project)
        kept = {mark: oids for mark, oids in self._kept_packs().items() if oids and oids <= present}
        covered = {oid for oids in kept.values() for oid in oids}
        need = present - covered
        marks = set(kept) | (self._keep(need) if need else set())
        for mark in objects.glob("pack/pack-*.keep"):
            if mark not in marks:
                mark.unlink()

    def _nested_head(self, path: str) -> str:
        env = _git_env()
        try:
            return subprocess.run(
                [*GIT, "rev-parse", "--verify", "-q", "HEAD"],
                cwd=self.workdir / path,
                check=False,
                capture_output=True,
                timeout=TIMEOUT_S,
                env=env,
                text=True,
            ).stdout.strip()
        except OSError, subprocess.SubprocessError:
            return ""


def _too_large(path: Path) -> bool:
    try:
        info = path.lstat()
        return stat.S_ISREG(info.st_mode) and info.st_size > MAX_FILE_BYTES
    except FileNotFoundError, NotADirectoryError:
        return False


def retained(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Idle time starts at the last recorded boundary, not at session creation or an undo."""
    if not entries:
        return []
    last = max(e.get("end_time") or e.get("time") or 0 for e in entries)
    if last and last < time.time() - RETENTION_DAYS * 86400:
        return []
    return entries[-MAX_CHECKPOINTS:]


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
            data = json.loads(self.index.read_text(encoding="utf-8"))
        except FileNotFoundError, ValueError:
            return []
        if not isinstance(data, list) or not all(isinstance(entry, dict) for entry in data):
            return []
        return retained(data)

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
            tmp.write_text(json.dumps(entries[-MAX_CHECKPOINTS:], indent=1) + "\n", encoding="utf-8")
            os.replace(tmp, self.index)
        except BaseException:
            with contextlib.suppress(OSError):  # Cleanup must not hide the original write error.
                tmp.unlink()
            raise

    def _commit(self, message: str, list_left_out: bool = False) -> str:
        with self._locked():
            skipped = self._stage()
            if list_left_out or skipped:
                omitted = self._ignored() if list_left_out else []
                message += f"\n\n{LEFT_OUT}{json.dumps(omitted + skipped)}"
            # A parent would pin every earlier turn in this folder, including other sessions' expired history.
            # Even two identical turns within one second must get distinct checkpoint IDs.
            tree = self._git("write-tree").strip()
            missing = self._protect_commits({tree})
            if missing:
                raise SnapshotError("Cannot protect the snapshot: saved content is no longer available.")
            commit = self._git("commit-tree", tree, stdin=f"{uuid.uuid4().hex} {message}\n").strip()
            # Do not pin the latest commit via HEAD or its reflog indefinitely. Maintenance reconciles
            # these independent references against all sessions, forks and trash.
            self._git("update-ref", f"refs/fhl/{commit}", commit)
            self._protect_history()
            return commit

    def _protect_history(self) -> None:
        """Upgrade old checkpoints once so borrowed content in their history gets a private copy."""
        migrated = self.git_dir / "borrowed-history"
        if migrated.exists():
            return
        from fhl import snapshot_gc

        try:
            commits = snapshot_gc._live(self)
        except OSError, ValueError, TypeError, KeyError:
            return
        if self._protect_commits(commits, ignore_missing=True):
            return  # Keep retrying if an old checkpoint's content is already gone; new checkpoints still work.
        migrated.touch()

    def _ignored(self) -> list[str]:
        rows = self._git(
            "status",
            "--porcelain",
            "-z",
            "--no-renames",
            "--untracked-files=all",
            "--ignored=matching",
            "--ignore-submodules=all",
            *self._scope,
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
                    {
                        "commit": commit,
                        "label": label[:200],
                        "time": time.time(),
                        "owner": self.index.parent.name,
                        "bytes": self._worker.bytes_read,
                    }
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
        from fhl import snapshot_gc

        snapshot_gc.schedule(self.git_dir)

    def plan(self, entries: list[dict[str, Any]]) -> tuple[str, list[tuple[str, str, Any, str]]] | None:
        """What going back before *entries* (oldest first) does to each file they changed, as (path, how, result,
        source). The turns' own edits are taken back newest first, as `git revert` would, so what changed between
        and after them stays. *how*: "restore" (no one else touched it), "kept" (taken back around someone else's
        change), "conflict" (someone changed the same lines; *result* is then the file before the first turn).
        *result*: (mode, object) from commit *source*, merged bytes, or None (no file). Also returns the commit of
        the files now. None for older checkpoints without an end boundary."""
        # Budgeted checkpoints always record an end unless capture failed or was interrupted.
        if any("bytes" in e and not e.get("end") for e in entries):
            raise SnapshotError(
                "This checkpoint has no recorded turn end. Inspect the diff and restore individual files in Git instead."
            )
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
                cfg = sessionconfig.read(index.parent)
            except OSError, ValueError:
                continue
            if not isinstance(others, list):
                continue
            recorded = session.info(index.parent).get("cwd")
            fallback = Path(recorded) if isinstance(recorded, str) and recorded else None
            if resolve_workdir(cfg, fallback) != self.workdir.resolve():
                continue
            for other in others:
                if not isinstance(other, dict):
                    continue
                if other.get("owner") != index.parent.name or other.get("commit") in {e["commit"] for e in entries}:
                    continue
                if other.get("time", 0) < last["end_time"] and other.get("end_time", float("inf")) > first["time"]:
                    raise SnapshotError(
                        "Another session overlapped this turn in the same folder. Authorship is "
                        "ambiguous; review the diff and restore individual changes in Git, or use "
                        "separate worktrees for parallel work."
                    )
        self._protect_existing({oid for e in entries for key in ("commit", "end") if (oid := e.get(key))})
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
            if (path not in trees[now] and self._was_left_out(now, path)) or any(
                path in trees[e["commit"]] and path not in trees[e["end"]] and self._was_left_out(e["end"], path)
                for e in entries
            ):
                continue  # A file that grew out of coverage was not deleted, even on a forced rewind.
            result: Any = trees[now].get(path)
            how, source = "restore", now
            for entry in reversed(entries):
                before, after = trees[entry["commit"]].get(path), trees[entry["end"]].get(path)
                if before == after or before is None and self._was_left_out(entry["commit"], path):
                    continue
                if result == after:
                    result, source = before, entry["commit"]
                    continue
                try:
                    merged = self._merge(result, after, before)
                except SnapshotMissing:
                    raise self._gone_error(path) from None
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
            batch = [f":(literal){path}" for path in paths[i : i + 200]]
            for row in self._git("ls-tree", "-r", "-z", "--full-tree", commit, "--", *batch).split("\0"):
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
            message = out.stderr.decode("utf-8", "replace").strip()[:500]
            raise (SnapshotMissing if _is_missing_git_error(message) else SnapshotError)(message)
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
        self._protect_existing({commit})
        now = self._commit("now")
        pairs = self._pairs(self._git("diff", "--name-status", "--no-renames", "-z", commit, now))
        return [(status, path) for status, path in pairs if not self._omitted_change(status, path, commit, now)]

    def _omitted_change(self, status: str, path: str, before: str, after: str) -> bool:
        return (status == "A" and self._was_left_out(before, path)) or (
            status == "D" and self._was_left_out(after, path)
        )

    def _capture_end(self, commit: str) -> str:
        # Only a pending boundary shares a budget. A later diff of an already completed turn is independent.
        entries = self.entries()
        pending = next((e for e in entries if e["commit"] == commit and not e.get("end")), None)
        if pending is None:
            return self._commit("now")
        self._worker.remaining = MAX_TURN_BYTES - pending.get("bytes", 0)
        try:
            return self._commit("now")
        except SnapshotLimit as exc:
            # Do not expose a half-recorded turn to legacy recovery, which has no authorship check.
            self.drop(commit)
            self.disabled = f"undo is off until the next checkpoint succeeds: {exc}"
            raise
        finally:
            del self._worker.remaining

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
            to = to or self._capture_end(commit)
            status = {
                path: state
                for state, path in self._pairs(
                    self._git("diff", "--name-status", "--no-renames", "-z", commit, to, *spec)
                )
            }
            excluded = [p for p, kind in status.items() if self._omitted_change(kind, p, commit, to)]
            if excluded:
                spec = [*(spec or ["--"]), *(f":(exclude,literal){p}" for p in excluded)]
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
            if result is not None and not isinstance(result, bytes):
                by_source.setdefault(source, []).append(path)
        self._check_saved(by_source)
        for path, _, result, _ in steps:
            if result is None:
                self._remove(path)
            elif isinstance(result, bytes):
                self._clear_dir(path)
                safepath.write_bytes(self.workdir, self.workdir / path, result)
            else:
                self._clear_dir(path)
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

    def _check_saved(self, sources: dict[str, list[str]]) -> None:
        """Git deletes files before discovering missing content. Materialize every source privately first."""
        lost: list[str] = []
        project = self._project_objects()
        for commit, paths in sources.items():
            try:
                tree = self._tree(commit, paths)
                trees, blobs = self._walk_tree(commit, paths)
            except SnapshotTimeout:
                raise
            except SnapshotMissing:
                lost.extend(paths)
                continue
            absent = [path for path in paths if path not in tree]
            required = trees | set(blobs.values())
            if project:
                missing = self._protect_objects(required, project=project)
            else:
                missing = required - self._local_objects()
            saved = {path: oid for path, (mode, oid) in tree.items() if mode != "160000"}
            if missing & trees:
                lost.extend(path for path in paths if path not in absent)
            else:
                lost.extend(path for path, oid in saved.items() if oid in missing)
            lost.extend(absent)
        if lost:
            shown = ", ".join(lost[:10]) + (f" and {len(lost) - 10} more" if len(lost) > 10 else "")
            raise self._gone_error(shown)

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
                if self._private and (Path(path).is_relative_to(self._private) or self._private.is_relative_to(path)):
                    raise SnapshotBlocked([path])
                # Every path is checked before anything changes: a link on the way would carry the restore out of
                # the working folder, so the whole restore is refused rather than done in part.
                try:
                    safepath.check_within(self.workdir, target)
                except safepath.OutsideRoot:
                    raise SnapshotError(
                        f"Cannot restore files: {path} is reached through a link or lies outside "
                        f"{self.workdir}. No files were changed; checkpoints were kept."
                    ) from None
                if _too_large(target) or (target.name.lower().endswith(DOWNLOAD_SUFFIXES) and target.is_file()):
                    raise SnapshotBlocked([path])
                # Old file paths can now be inside a repository, even when that repository is not selected.
                for parent in target.parents:
                    if parent == self.workdir or parent in checked:
                        break
                    check(parent)
                    checked.add(parent)
                if target.is_dir() and not target.is_symlink():
                    # Do not follow links: removing a link does not remove the repository it points to.
                    for directory, _, files in os.walk(target, onerror=unreadable, followlinks=False):
                        check(Path(directory))
                        if any(
                            name.lower().endswith(DOWNLOAD_SUFFIXES) or _too_large(Path(directory) / name)
                            for name in files
                        ):
                            raise SnapshotBlocked([path])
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
        to_checkout = [path for status, path in changes if status != "A"]
        self._check_saved({commit: to_checkout})
        for status, path in changes:
            if status == "A":
                self._remove(path)
            else:
                self._clear_dir(path)
        for i in range(0, len(to_checkout), 200):
            self._git("checkout", commit, "--", *(f":(literal){p}" for p in to_checkout[i : i + 200]))
        return changes


def _status(now: Any, result: Any) -> str:
    """As changes_since() says it: A (the file is there now, and goes), D (it is not, and comes back), M."""
    return "D" if now is None else "A" if result is None else "M"
