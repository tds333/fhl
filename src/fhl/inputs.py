"""What the person types: slash-command and @file completion, image paths in a message, and `!command`."""

import builtins
import codecs
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable
from pathlib import Path, PureWindowsPath
from typing import Any

from prompt_toolkit.history import FileHistory

from fhl import attachments
from fhl.runtime import shellenv
from fhl.runtime.agent import truncate_middle
from fhl.session import GIT

SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    "dist",
    "build",
    ".tox",
    ".next",
    "target",
}
MAX_FILES = 20000
# Written by tools, never by a person: left out of @ suggestions even where nothing ignores them (no .gitignore).
GENERATED = re.compile(
    r"(^|/)(__pycache__|\.pytest_cache|\.mypy_cache|\.ruff_cache|node_modules)/"
    r"|\.py[co]$|\.DS_Store$"
)
# Unquoted, a path runs to the first space a shell would split it at. No-break spaces are not such a space: macOS
# names screenshots "Screenshot 2026-11-03 at 11.27.37\u202fAM.png", and a terminal escapes the plain spaces of a
# dragged-in file but not that one.
IMAGE_RE = re.compile(
    r"""'([^']+?\.(?:png|jpe?g|gif|webp))'|"([^"]+?\.(?:png|jpe?g|gif|webp))"|"""
    r"""((?:[^\s'"\\]|[\u00a0\u202f]|\\.)+\.(?:png|jpe?g|gif|webp))(?=$|[\s,.;:)!?])""",
    re.IGNORECASE,
)


def existing(raw: str, cwd: Path) -> Path | None:
    """The file *raw* names, relative to *cwd* unless absolute; a typed or copied screenshot name with a plain space
    before AM/PM also finds the file macOS wrote with a narrow no-break space there, and the other way round."""
    path = Path(raw).expanduser()
    path = path if path.is_absolute() else cwd / path
    if path.is_file():
        return path
    for a, b in ((" ", "\u202f"), ("\u202f", " ")):
        other = Path(re.sub(a + r"(?=[AP]M\.\w+$)", b, str(path)))
        if other != path and other.is_file():
            return other
    return None


def _image_file(raw: str, cwd: Path, *, shell_escaped: bool) -> Path | None:
    """Try the literal filename first: backslashes may be part of a POSIX name or a Windows path separator."""
    path = existing(raw, cwd)
    if path is not None:
        return path
    if PureWindowsPath(raw).is_absolute():
        # Terminal can paste Windows paths into WSL unchanged; wslpath knows the actual drive and UNC mounts.
        if sys.platform != "linux":
            return None
        try:
            out = subprocess.run(["wslpath", "-a", "-u", raw], check=False, capture_output=True, text=True, timeout=2)
        except OSError, subprocess.SubprocessError:
            return None
        translated = out.stdout.rstrip("\r\n")
        if out.returncode == 0 and Path(translated).is_absolute():
            return existing(translated, cwd)
        return None
    if shell_escaped:
        unescaped = re.sub(r"\\(.)", r"\1", raw)
        if unescaped != raw:
            return existing(unescaped, cwd)
    return None


class FileIndex:
    """The project's files for @ completion: `git ls-files` (tracked and untracked, not ignored) in a repository,
    otherwise a walk that skips hidden and dependency directories. Refreshed at most every 15 seconds."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.files: list[str] = []
        self.dirs: list[str] = []
        self.loaded = 0.0

    def list(self) -> builtins.list[str]:
        if time.time() - self.loaded > 15:
            self.files, self.loaded = self._scan(), time.time()
            # the folders the files are in, as "src/" ("look at @src/" is asked as often as about one file)
            self.dirs = sorted({f.rsplit("/", i)[0] + "/" for f in self.files for i in range(1, f.count("/") + 1)})
        return self.files

    def _scan(self) -> builtins.list[str]:
        try:
            # NUL delimiters preserve names that Git otherwise quotes, including tabs, quotes and backslashes.
            out = subprocess.run(
                [*GIT, "ls-files", "-z", "-co", "--exclude-standard"],
                check=False,
                cwd=self.root,
                capture_output=True,
                text=True,
                timeout=5,
            )
            if out.returncode == 0:
                return [f for f in out.stdout.split("\0") if f and not GENERATED.search(f)][:MAX_FILES]
        except OSError, subprocess.SubprocessError:
            pass
        found: list[str] = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
            rel = os.path.relpath(dirpath, self.root)
            found += [p for p in (f if rel == "." else f"{rel}/{f}" for f in filenames) if not GENERATED.search(p)]
            if len(found) >= MAX_FILES:
                break
        return found[:MAX_FILES]

    def matches(self, query: str, limit: int = 30) -> builtins.list[str]:
        q = query.lower()

        def rank(path: str) -> int | None:
            p, base = path.lower(), path.rsplit("/", 1)[-1].lower()
            if p.startswith(q):
                return 0
            if base.startswith(q):
                return 1
            if q in base:
                return 2
            if q in p:
                return 3
            it = iter(p)
            return 4 if all(ch in it for ch in q) else None  # the letters in order: a loose fuzzy match

        files = self.list()
        scored = [(r, len(p), p) for p in files + self.dirs for r in [rank(p.rstrip("/"))] if r is not None]
        return [p for _, _, p in sorted(scored)[:limit]]


class ProjectHistory(FileHistory):
    """What was sent, from every folder, in one file (FileHistory's format, each entry's comment line naming the
    folder it was sent from): ↑ and Ctrl-R go through this folder's messages first, newest first, then the rest."""

    def __init__(self, filename: str, cwd: Path) -> None:
        self.cwd = str(cwd)
        super().__init__(filename)

    def load_history_strings(self) -> Iterable[str]:
        here: list[str] = []
        elsewhere: list[str] = []
        lines: list[str] = []
        where = ""

        def add() -> None:
            if lines:
                (here if where == self.cwd else elsewhere).append("".join(lines)[:-1])

        if os.path.exists(self.filename):
            with open(self.filename, "rb") as f:
                for raw in f:
                    line = raw.decode("utf-8", errors="replace")
                    if line.startswith("+"):
                        lines.append(line[1:])
                        continue
                    add()
                    lines = []
                    if line.startswith("# "):
                        where = line[2:].split(" · ", 1)[1].strip() if " · " in line else ""
            add()
        return list(reversed(here)) + list(reversed(elsewhere))  # newest first: this folder's are newer

    def store_string(self, string: str) -> None:
        import datetime

        with open(self.filename, "ab") as f:
            f.write(f"\n# {datetime.datetime.now()} · {self.cwd}\n".encode("utf-8", errors="replace"))
            f.writelines(f"+{line}\n".encode("utf-8", errors="replace") for line in string.split("\n"))


def find_images(
    text: str, cwd: Path, max_bytes: int = attachments.OUTPUT_MAX, *, remaining: int = attachments.IMAGES_MAX
) -> tuple[list[tuple[Path, bytes]], list[str]]:
    """Return the prepared bytes, so sending never reopens the unoptimized file."""
    images: list[tuple[Path, bytes]] = []
    problems: list[str] = []
    seen: set[Path] = set()
    for match in IMAGE_RE.finditer(text):
        raw = match.group(1) or match.group(2) or match.group(3)
        path = _image_file(raw, cwd, shell_escaped=match.group(3) is not None)
        if path is None or path in seen:
            continue
        seen.add(path)
        if len(images) >= remaining:
            problems.append(f"Only {attachments.IMAGES_MAX} images can be attached per message.")
            break
        try:
            images.append((path, attachments.prepare(attachments.read(path), max_bytes)))
        except (ValueError, OSError) as exc:
            problems.append(f"{path} was not attached ({exc})")
    return images, problems


def clipboard_image() -> bytes | None:
    """The image on the clipboard as PNG bytes, or None. macOS reads it with osascript (PNG, or TIFF converted with
    sips); Linux with wl-paste on Wayland or xclip on X11."""
    try:
        if sys.platform == "darwin":
            with tempfile.TemporaryDirectory() as tmp:
                for cls, name in (("PNGf", "clip.png"), ("TIFF", "clip.tiff")):
                    path = os.path.join(tmp, name)
                    script = (
                        f'set f to (open for access POSIX file "{path}" with write permission)\n'
                        f"try\nwrite (the clipboard as «class {cls}») to f\nend try\nclose access f"
                    )
                    subprocess.run(["osascript", "-e", script], check=False, capture_output=True, timeout=5)
                    if os.path.getsize(path) if os.path.exists(path) else 0:
                        if cls == "TIFF":
                            png = os.path.join(tmp, "clip.png")
                            subprocess.run(
                                ["sips", "-s", "format", "png", path, "--out", png],
                                check=False,
                                capture_output=True,
                                timeout=10,
                            )
                            path = png
                        data = Path(path).read_bytes()
                        return data or None
            return None
        if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-paste"):
            types = subprocess.run(
                ["wl-paste", "--list-types"], check=False, capture_output=True, text=True, timeout=5
            ).stdout
            if "image/png" in types.split():
                return (
                    subprocess.run(
                        ["wl-paste", "--type", "image/png"], check=False, capture_output=True, timeout=5
                    ).stdout
                    or None
                )
        if shutil.which("xclip"):
            targets = subprocess.run(
                ["xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"],
                check=False,
                capture_output=True,
                text=True,
                timeout=5,
            ).stdout
            if "image/png" in targets.split():
                return (
                    subprocess.run(
                        ["xclip", "-selection", "clipboard", "-t", "image/png", "-o"],
                        check=False,
                        capture_output=True,
                        timeout=5,
                    ).stdout
                    or None
                )
    except OSError, subprocess.SubprocessError:
        return None
    return None


def image_path(text: str, cwd: Path) -> Path | None:
    """The image file that *text* names, when the whole text is one path (a file dragged into the terminal)."""
    raw = text.strip()
    quoted = len(raw) > 1 and raw[0] == raw[-1] and raw[0] in "'\""
    if quoted:
        raw = raw[1:-1]
    if "\n" in raw or not re.search(r"\.(png|jpe?g|gif|webp)$", raw, re.IGNORECASE):
        return None
    return _image_file(raw, cwd, shell_escaped=not quoted)


def run_shell(
    command: str, cwd: Path, max_chars: int = 40000, started: Any = None, output: list[bytes] | None = None
) -> tuple[int, str]:
    """Run the person's own `!command` in their environment, with the same non-login shell the model's bash tool
    uses (bash -c, or sh -c when bash is absent). Returns (exit code, output, middle-truncated).
    *started* is given the process, so that it can be stopped (Esc in the terminal); it runs in a group of its own, so
    stopping it stops what it started too. *output* gets the output as it comes, for the screen to show it live."""
    proc = subprocess.Popen(
        [shellenv.command_shell(), "-c", command],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    if started:
        started(proc)
    chunks = output if output is not None else []
    try:
        assert proc.stdout is not None
        while True:
            chunk = proc.stdout.read1(65536)  # ty: ignore[missing-attribute]
            if not chunk:
                break
            chunks.append(chunk)
        proc.wait()
    except BaseException:  # Ctrl-C in the terminal: the command goes with it
        stop_shell(proc)
        raise
    return proc.returncode, truncate_middle(b"".join(chunks).decode("utf-8", "replace"), max_chars, None)


def shown_so_far(chunks: list[bytes], limit: int = 200_000) -> str:
    """The end of what a running command has written, as text, for its live tail: a line a progress bar redraws
    with carriage returns as it now stands."""
    text = b"".join(chunks[-200:])[-limit:].decode("utf-8", "replace").replace("\r\n", "\n")
    return "\n".join(line.rstrip("\r").rsplit("\r", 1)[-1] for line in text.split("\n"))


class OutputLines:
    """The text a running command has written, line by line as it comes. A newline ends a line and a carriage
    return starts the unfinished line again (a progress bar); a carriage return before a newline counts once.
    *lines* are the complete lines, *partial* is the line still being written; bytes are decoded as they come,
    so a character split across reads stays whole."""

    def __init__(self) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._cr = False
        self.lines: list[str] = []
        self.partial = ""

    def feed(self, data: bytes, final: bool = False) -> int:
        """Take the next bytes and return how many complete lines that ended."""
        before = len(self.lines)
        for ch in self._decoder.decode(data, final):
            if self._cr:
                self._cr = False
                if ch == "\n":
                    self._end()
                    continue
                self.partial = ""
            if ch == "\r":
                self._cr = True
            elif ch == "\n":
                self._end()
            else:
                self.partial += ch
        return len(self.lines) - before

    def finish(self) -> int:
        """End the stream: bytes still undecoded are read, a trailing carriage return leaves the text before it."""
        n = self.feed(b"", final=True)
        self._cr = False
        return n

    def shown(self) -> list[str]:
        """The lines as they stand now: the complete ones and the one still being written."""
        return self.lines + ([self.partial] if self.partial else [])

    def _end(self) -> None:
        self.lines.append(self.partial)
        self.partial = ""


def stop_shell(proc: Any) -> None:
    import signal

    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(2)
    except OSError, subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    proc.wait()
