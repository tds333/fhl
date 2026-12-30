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
IMAGE_EXT_RE = re.compile(r"\.(?:png|jpe?g|gif|webp)", re.IGNORECASE)
_UNQUOTED_EXT_RE = re.compile(r"\.(?:png|jpe?g|gif|webp)(?=$|[\s,.;:)!?])", re.IGNORECASE)
_BARRIER_RE = re.compile(r"\n|(?<!\\)(?:['\"]|(?:(?!\u00a0|\u202f)\s))")
_WS_RE = re.compile(r"[^\S\u00a0\u202f]+")
_IMAGE_TRAILERS = frozenset(",.;:)!?")


def _iter_image_candidates(text: str) -> Iterable[tuple[str, bool]]:
    """Scan image paths in O(n) while keeping left-to-right quoted and unquoted matching exact."""
    if not IMAGE_EXT_RE.search(text):
        return
    n = len(text)
    pos = 0
    next_q = {"'": text.find("'"), '"': text.find('"')}
    next_ext = _UNQUOTED_EXT_RE.search(text)
    seg_start = seg_end = 0
    best: list[int] | None = None

    def advance_q(quote: str, at: int) -> int:
        q = next_q[quote]
        if q != -1 and q < at:
            q = text.find(quote, at)
            next_q[quote] = q
        return q

    def next_any_q(at: int, limit: int) -> int:
        q_pos = limit
        for quote in ("'", '"'):
            q = advance_q(quote, at)
            if q != -1 and q < q_pos:
                q_pos = q
        return q_pos

    while pos < n:
        ch = text[pos]
        if ch in ("'", '"'):
            close = advance_q(ch, pos + 1)
            if close - pos >= 6:
                ext = IMAGE_EXT_RE.search(text, max(pos + 2, close - 5), close)
                if ext and ext.end() == close:
                    yield text[pos + 1 : close], False
                    pos = close + 1
                    continue
            pos += 1
            continue
        if ch.isspace() and ch not in "\u00a0\u202f":
            ws = _WS_RE.match(text, pos)
            pos = ws.end() if ws else pos + 1
            continue
        if next_ext is not None and next_ext.start() < pos:
            next_ext = _UNQUOTED_EXT_RE.search(text, pos)
        if next_ext is None:
            pos = next_any_q(pos, n)
            continue
        if pos >= seg_end:
            seg_start = pos
            barrier = _BARRIER_RE.search(text, pos)
            seg_end = barrier.start() if barrier else n
            best = None
        if next_ext.start() >= seg_end:
            pos = next_any_q(pos, seg_end)
            if pos == seg_end and pos < n and text[pos] not in ("'", '"'):
                pos += 1
            continue
        if best is None:
            best = [0] * (seg_end - seg_start + 1)
            for ext in IMAGE_EXT_RE.finditer(text, seg_start, seg_end):
                e = ext.end()
                if e == n or text[e].isspace() or text[e] in _IMAGE_TRAILERS:
                    best[ext.start() - seg_start] = e
            for i in range(seg_end - 1, seg_start - 1, -1):
                c = text[i]
                if c == "\\":
                    nxt = i + 2 if i + 1 < seg_end else -1
                elif c in ("'", '"') or (c.isspace() and c not in "\u00a0\u202f"):
                    nxt = -1
                else:
                    nxt = i + 1
                if nxt != -1 and best[nxt - seg_start] > best[i - seg_start]:
                    best[i - seg_start] = best[nxt - seg_start]
        nxt = (pos + 2 if pos + 1 < seg_end else -1) if ch == "\\" else pos + 1
        end = best[nxt - seg_start] if nxt != -1 else 0
        if end:
            yield text[pos:end], True
            pos = end
            continue
        pos += 1


def existing(raw: str, cwd: Path) -> Path | None:
    """The file *raw* names, relative to *cwd* unless absolute; a typed or copied screenshot name with a plain space
    before AM/PM also finds the file macOS wrote with a narrow no-break space there, and the other way round."""
    try:
        path = Path(raw).expanduser()
        path = path if path.is_absolute() else cwd / path
        if path.is_file():
            return path
        for a, b in ((" ", "\u202f"), ("\u202f", " ")):
            other = Path(re.sub(a + r"(?=[AP]M\.\w+$)", b, str(path)))
            if other != path and other.is_file():
                return other
    except OSError, RuntimeError:
        pass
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
                encoding="utf-8",
                errors="surrogateescape",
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
        if query.startswith(("/", "../")):
            return [label for _, label, _ in shell_paths(query, self.root, limit)]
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

    def set_cwd(self, cwd: Path) -> None:
        """Switch the folder whose messages come first and reload the cached history."""
        self.cwd = str(cwd)
        self._loaded = False
        self._loaded_strings = []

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
    for raw, shell_escaped in _iter_image_candidates(text):
        path = _image_file(raw, cwd, shell_escaped=shell_escaped)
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


SHELL_BUILTINS = frozenset(
    {
        ".",
        ":",
        "[",
        "alias",
        "bg",
        "bind",
        "break",
        "builtin",
        "caller",
        "cd",
        "command",
        "compgen",
        "complete",
        "compopt",
        "continue",
        "declare",
        "dirs",
        "disown",
        "echo",
        "enable",
        "eval",
        "exec",
        "exit",
        "export",
        "false",
        "fc",
        "fg",
        "getopts",
        "hash",
        "help",
        "history",
        "jobs",
        "kill",
        "let",
        "local",
        "logout",
        "mapfile",
        "popd",
        "printf",
        "pushd",
        "pwd",
        "read",
        "readarray",
        "readonly",
        "return",
        "set",
        "shift",
        "shopt",
        "source",
        "suspend",
        "test",
        "times",
        "trap",
        "true",
        "type",
        "typeset",
        "ulimit",
        "umask",
        "unalias",
        "unset",
        "wait",
    }
)
SHELL_KEYWORDS = frozenset(
    {
        "!",
        "case",
        "coproc",
        "do",
        "done",
        "elif",
        "else",
        "esac",
        "fi",
        "for",
        "function",
        "if",
        "in",
        "select",
        "then",
        "time",
        "until",
        "while",
        "{",
        "}",
    }
)
_SHELL_WORD = re.compile(r"[^\w@%+=:,./-]")
_commands_cache: tuple[str, float, list[str]] = ("", 0.0, [])


def shell_escape(word: str) -> str:
    """A shell word escaped so bash/sh reads it as written (spaces, quotes, globs)."""
    return _SHELL_WORD.sub(r"\\\g<0>", word)


def shell_escape_path(path: str) -> str:
    """A path escaped for insertion, keeping a leading ~ or ~user active for the shell to expand."""
    if path.startswith("~"):
        cut = path.find("/")
        if cut >= 0:
            return path[: cut + 1] + shell_escape(path[cut + 1 :])
        return path if path == "~" else shell_escape(path)
    return shell_escape(path)


def shell_commands() -> list[str]:
    """Executable names on PATH, shell builtins, keywords and exported functions, sorted; rescanned when PATH
    changes or after 15 seconds."""
    global _commands_cache
    path = os.environ.get("PATH", "")
    now = time.time()
    if path != _commands_cache[0] or now - _commands_cache[1] > 15:
        names = set(SHELL_BUILTINS) | set(SHELL_KEYWORDS)
        for key in os.environ:
            if key.startswith("BASH_FUNC_") and key.endswith("%%"):
                names.add(key.removeprefix("BASH_FUNC_").removesuffix("%%"))
        for directory in path.split(os.pathsep):
            if not directory:
                continue
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        try:
                            if entry.is_file() and os.access(entry.path, os.X_OK):
                                names.add(entry.name)
                        except OSError:
                            continue
            except OSError:
                continue
        _commands_cache = (path, now, sorted(names))
    return _commands_cache[2]


def shell_context(before: str) -> tuple[str, str, int] | None:
    """For the `!`/`!!` command line typed *before* the cursor: the shell word being typed (quotes and escapes
    removed), the command it belongs to ("" when it is the command word), and how many characters of *before* the
    word takes. None when the input is not a shell command or the cursor is not in a word."""
    if not before.startswith("!"):
        return None
    text = before[2:] if before.startswith("!!") else before[1:]
    words: list[str] = []
    cur: list[str] = []
    word_start: int | None = None
    quote: str | None = None
    escape = False
    for i, ch in enumerate(text):
        if escape:
            cur.append(ch)
            escape = False
        elif quote:
            if ch == "\\" and quote == '"':
                escape = True
            elif ch == quote:
                quote = None
            else:
                cur.append(ch)
        elif ch in "'\"":
            if word_start is None:
                word_start = i
            quote = ch
        elif ch == "\\":
            if word_start is None:
                word_start = i
            escape = True
        elif ch in ";|&()\n":
            if word_start is not None:
                words.append("".join(cur))
                cur, word_start = [], None
            words = []
        elif ch.isspace() or ch in "<>":
            if word_start is not None:
                words.append("".join(cur))
                cur, word_start = [], None
        else:
            if word_start is None:
                word_start = i
            cur.append(ch)
    if word_start is None:
        return None
    command = next(
        (word for word in words if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", word)),
        "",
    )
    return command, "".join(cur), len(text) - word_start


def shell_paths(
    token: str, cwd: Path, limit: int = 30, *, dirs_only: bool = False, executable_only: bool = False
) -> list[tuple[str, str, bool]]:
    """Paths under *cwd* whose last segment starts with *token*'s last segment, as (word to insert, label,
    is_dir). Directories end in "/" and keep the menu open for the next segment; files end in a space."""
    if token == "~":
        return [("~/", "~/", True)]
    slash = token.rfind("/")
    head, base = (token[: slash + 1], token[slash + 1 :]) if slash >= 0 else ("", token)
    expanded = os.path.expanduser(head) if head.startswith("~") else head
    folder = cwd / expanded if expanded and not os.path.isabs(expanded) else Path(expanded or cwd)
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return []
    found: list[tuple[bool, str, bool, str, str]] = []
    for entry in entries:
        name = entry.name
        if base:
            if not name.startswith(base):
                continue
        elif name.startswith("."):
            continue
        try:
            is_dir = entry.is_dir(follow_symlinks=True)
        except OSError:
            continue
        if dirs_only and not is_dir:
            continue
        if executable_only and not is_dir and not os.access(entry.path, os.X_OK):
            continue
        insert = shell_escape_path(head) + shell_escape(name) + ("/" if is_dir else " ")
        label = head + name + ("/" if is_dir else "")
        found.append((not is_dir, name, is_dir, insert, label))
    found.sort(key=lambda x: (x[0], x[1].lower(), x[1]))
    return [(insert, label, is_dir) for _, _, is_dir, insert, label in found[:limit]]


def shell_envs(token: str, limit: int = 30) -> list[str]:
    """Words for completing a `$NAME` or `${NAME}` token from the environment."""
    if not token.startswith("$"):
        return []
    braced = token.startswith("${")
    prefix = token[2:] if braced else token[1:]
    if prefix and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", prefix):
        return []
    names = sorted(k for k in os.environ if k.startswith(prefix))
    return [("${" + name + "} " if braced else "$" + name + " ") for name in names[:limit]]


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
