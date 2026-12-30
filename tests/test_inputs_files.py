"""File indexing, clipboard image acquisition and shell-process helpers."""

import subprocess
from types import SimpleNamespace

import pytest

from fhl import inputs


def test_file_index_scan_fallback_limits_and_matching(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x")
    (tmp_path / "b.py").write_text("x")
    index = inputs.FileIndex(tmp_path)

    monkeypatch.setattr(inputs.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout=""))
    assert "src/a.py" in index._scan() and "b.py" in index._scan()

    monkeypatch.setattr(inputs.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("no git")))
    assert index._scan()

    monkeypatch.setattr(inputs.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout="a\0b\0"))
    assert index._scan() == ["a", "b"]

    monkeypatch.setattr(inputs, "MAX_FILES", 1)
    monkeypatch.setattr(inputs.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=2, stdout=""))
    assert len(index._scan()) == 1

    index.list = lambda: ["dir/abc/file.py", "alpha/beta", "deep/nested/rest/z"]
    assert index.matches("abc")[0] == "dir/abc/file.py"
    assert index.matches("abf")[0] == "dir/abc/file.py"
    assert index.matches("ph")[0] == "alpha/beta"


def test_clipboard_image_macos_wayland_x11_and_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(inputs.sys, "platform", "darwin")
    monkeypatch.setattr(inputs.os.path, "exists", lambda p: p.endswith(".tiff"))
    monkeypatch.setattr(inputs.os.path, "getsize", lambda p: 3)
    runs = []
    monkeypatch.setattr(inputs.subprocess, "run", lambda cmd, **k: runs.append(cmd))
    monkeypatch.setattr(inputs.Path, "read_bytes", lambda self: b"png-bytes")
    assert inputs.clipboard_image() == b"png-bytes"
    assert any("sips" in cmd[0] for cmd in runs)

    monkeypatch.setattr(inputs.os.path, "exists", lambda p: False)
    assert inputs.clipboard_image() is None

    monkeypatch.setattr(inputs.sys, "platform", "linux")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setattr(inputs.shutil, "which", lambda name: "/bin/" + name if name == "wl-paste" else None)

    def wayland(cmd, **kwargs):
        if "--list-types" in cmd:
            return SimpleNamespace(stdout="image/png\n")
        return SimpleNamespace(stdout=b"wayland-bytes")

    monkeypatch.setattr(inputs.subprocess, "run", wayland)
    assert inputs.clipboard_image() == b"wayland-bytes"

    def wayland_empty(cmd, **kwargs):
        if "--list-types" in cmd:
            return SimpleNamespace(stdout="text/plain\n")
        return SimpleNamespace(stdout=b"")

    monkeypatch.setattr(inputs.subprocess, "run", wayland_empty)
    monkeypatch.setattr(inputs.shutil, "which", lambda name: None)
    assert inputs.clipboard_image() is None

    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(inputs.shutil, "which", lambda name: "/bin/xclip" if name == "xclip" else None)

    def xclip(cmd, **kwargs):
        if "TARGETS" in cmd:
            return SimpleNamespace(stdout="image/png\n")
        return SimpleNamespace(stdout=b"xclip-bytes")

    monkeypatch.setattr(inputs.subprocess, "run", xclip)
    assert inputs.clipboard_image() == b"xclip-bytes"

    monkeypatch.setattr(inputs.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("no clipboard")))
    assert inputs.clipboard_image() is None


def test_shell_completion_helpers_for_commands_paths_and_context(tmp_path, monkeypatch):
    assert inputs.shell_context("word") is None and inputs.shell_context("!") is None
    assert inputs.shell_context("!ec") == ("", "ec", 2)
    assert inputs.shell_context("!!ec") == ("", "ec", 2)
    assert inputs.shell_context("!echo hi; ec") == ("", "ec", 2)
    assert inputs.shell_context("!cat src/ma") == ("cat", "src/ma", 6)
    assert inputs.shell_context("!cat my\\ fi") == ("cat", "my fi", 6)
    assert inputs.shell_context("!cat 'my fi") == ("cat", "my fi", 6)
    assert inputs.shell_context("!cat >ou") == ("cat", "ou", 2)
    assert inputs.shell_context("!FOO=1 ec") == ("", "ec", 2)
    assert inputs.shell_context("!FOO=1 cat fi") == ("cat", "fi", 2)
    assert inputs.shell_escape("my file") == "my\\ file"

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "fhl-test-command").write_text("")
    (bin_dir / "fhl-test-command").chmod(0o755)
    (bin_dir / "not-executable").write_text("")
    monkeypatch.setenv("BASH_FUNC_fhltest%%", "() { :; }")
    monkeypatch.setenv("PATH", str(bin_dir))
    commands = inputs.shell_commands()
    assert (
        "fhl-test-command" in commands
        and "not-executable" not in commands
        and "cd" in commands
        and "if" in commands
        and "fhltest" in commands
    )

    work = tmp_path / "work"
    (work / "src").mkdir(parents=True)
    (work / "src" / "main.py").write_text("")
    (work / "src" / "my file.txt").write_text("")
    (work / "src" / ".hidden").write_text("")
    (work / "run.sh").write_text("")
    (work / "run.sh").chmod(0o755)
    (work / "my dir").mkdir()
    (work / "my dir" / "fi le.txt").write_text("")
    assert inputs.shell_escape_path("my dir/") == "my\\ dir/"
    assert inputs.shell_escape_path("~/my dir/") == "~/my\\ dir/"
    assert [m[0] for m in inputs.shell_paths("my dir/fi", work)] == ["my\\ dir/fi\\ le.txt "]
    assert [m[0] for m in inputs.shell_paths("src/", work)] == ["src/main.py ", "src/my\\ file.txt "]
    assert inputs.shell_paths("src/.", work)[0][0] == "src/.hidden "
    assert [m[0] for m in inputs.shell_paths("src/", work, dirs_only=True)] == []
    assert [m[0] for m in inputs.shell_paths("sr", work, dirs_only=True)] == ["src/"]
    assert [m[0] for m in inputs.shell_paths("./ru", work, executable_only=True)] == ["./run.sh "]
    assert [m[0] for m in inputs.shell_paths("sr", work, executable_only=True)] == ["src/"]

    monkeypatch.setenv("FHL_TEST_VAR", "1")
    assert "$FHL_TEST_VAR " in inputs.shell_envs("$FHL_TEST") and inputs.shell_envs("$FHL_TEST_") == ["$FHL_TEST_VAR "]


def test_output_lines_reads_split_bytes_progress_and_the_unfinished_line():
    out = inputs.OutputLines()
    encoded = "hé".encode()
    assert out.feed(encoded[:1]) == 0 and out.feed(encoded[1:]) == 0
    assert out.partial == "hé"
    assert out.feed(b"\n50%\r75%") == 1  # a progress bar rewrites its unfinished line
    assert out.lines == ["hé"] and out.partial == "75%"
    assert out.feed(b"\r100%\r\nnext\r") == 1  # CRLF ends a line once; a trailing CR leaves the text before it
    assert out.lines == ["hé", "100%"] and out.partial == "next"
    out.finish()
    assert out.shown() == ["hé", "100%", "next"]


def test_run_shell_uses_the_models_non_login_shell_with_sh_fallback(tmp_path, monkeypatch):
    calls = []

    class Proc:
        returncode = 0

        def __init__(self):
            chunks = [b"hi", b""]
            self.stdout = SimpleNamespace(read1=lambda n: chunks.pop(0))

        def wait(self):
            return 0

    monkeypatch.setattr(inputs.shellenv, "command_shell", lambda: "/bin/sh")
    monkeypatch.setattr(inputs.subprocess, "Popen", lambda argv, **kw: calls.append(argv) or Proc())
    assert inputs.run_shell("echo hi", tmp_path) == (0, "hi")
    assert calls == [["/bin/sh", "-c", "echo hi"]]


def test_run_shell_and_stop_shell_edges(tmp_path, monkeypatch):
    class Proc:
        pid = 42
        returncode = 0

        def __init__(self):
            self.chunks = [b"out", b""]
            self.stdout = SimpleNamespace(read1=lambda n: self.chunks.pop(0))

        def wait(self, timeout=None):
            return 0

    created = []
    monkeypatch.setattr(inputs.subprocess, "Popen", lambda *a, **k: created.append(Proc()) or created[-1])
    assert inputs.run_shell("echo hi", tmp_path) == (0, "out")
    assert created

    class BrokenProc(Proc):
        def __init__(self):
            self.stdout = SimpleNamespace(read1=lambda n: (_ for _ in ()).throw(KeyboardInterrupt()))
            self.returncode = 1

    monkeypatch.setattr(inputs.subprocess, "Popen", lambda *a, **k: BrokenProc())
    stopped = []
    real_stop = inputs.stop_shell
    monkeypatch.setattr(inputs, "stop_shell", stopped.append)
    with pytest.raises(KeyboardInterrupt):
        inputs.run_shell("bad", tmp_path)
    assert len(stopped) == 1
    monkeypatch.setattr(inputs, "stop_shell", real_stop)

    signals = []

    class StopProc:
        pid = 7

        def __init__(self):
            self.waits = 0

        def wait(self, timeout=None):
            self.waits += 1
            if timeout is not None and self.waits == 1:
                raise subprocess.TimeoutExpired("x", timeout)
            return 0

    def killpg(pid, sig):
        signals.append(sig)

    monkeypatch.setattr(inputs.os, "killpg", killpg)
    proc = StopProc()
    inputs.stop_shell(proc)
    assert len(signals) == 2 and signals[0] != signals[1]

    signals.clear()

    def kill_fails(pid, sig):
        signals.append(sig)
        raise OSError("gone")

    monkeypatch.setattr(inputs.os, "killpg", kill_fails)
    inputs.stop_shell(StopProc())
    assert len(signals) == 2


def test_image_file_unescaping_falls_through_for_missing_paths(tmp_path):
    assert inputs._image_file("no\\such\\file", tmp_path, shell_escaped=False) is None
    assert inputs._image_file("no-such\\", tmp_path, shell_escaped=True) is None
    assert inputs._image_file("no\\such", tmp_path, shell_escaped=True) is None


def test_clipboard_falls_back_from_wayland_to_xclip_and_handles_missing_targets(tmp_path, monkeypatch):
    monkeypatch.setattr(inputs.sys, "platform", "linux")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setattr(inputs.shutil, "which", lambda name: "/bin/" + name)

    def wayland_text_then_xclip(cmd, **kwargs):
        if cmd[0] == "wl-paste":
            if "--list-types" in cmd:
                return SimpleNamespace(stdout="text/plain\n")
            return SimpleNamespace(stdout=b"")
        if cmd[0] == "xclip":
            if "TARGETS" in cmd:
                return SimpleNamespace(stdout="image/png\n")
            return SimpleNamespace(stdout=b"xclip-bytes")
        raise AssertionError(cmd)

    monkeypatch.setattr(inputs.subprocess, "run", wayland_text_then_xclip)
    assert inputs.clipboard_image() == b"xclip-bytes"

    def xclip_no_image(cmd, **kwargs):
        return SimpleNamespace(stdout="text/plain\n")

    monkeypatch.setattr(inputs.subprocess, "run", xclip_no_image)
    assert inputs.clipboard_image() is None


def test_shell_commands_cache_empty_path_entries_and_scandir_errors(tmp_path, monkeypatch):
    import os

    first = tmp_path / "one"
    first.mkdir()
    second = tmp_path / "two"
    second.mkdir()
    monkeypatch.setenv("PATH", f"{first}::{second}")
    real_scandir = os.scandir

    class BadEntry:
        name = "bad"

        def is_file(self):
            raise OSError("gone")

    class GoodEntry:
        name = "fhl-test-good"
        path = str(second / "fhl-test-good")

        def is_file(self):
            return True

    from contextlib import nullcontext

    def fake_scandir(path):
        if str(path) == str(first):
            raise OSError("unreadable")
        return nullcontext(iter([BadEntry(), GoodEntry()]))

    monkeypatch.setattr(inputs.os, "scandir", fake_scandir)
    monkeypatch.setattr(inputs.os, "access", lambda path, mode: path.endswith("fhl-test-good"))
    monkeypatch.setattr(inputs, "time", SimpleNamespace(time=lambda: 100.0))
    commands = inputs.shell_commands()
    assert "fhl-test-good" in commands
    assert inputs.shell_commands() is commands

    monkeypatch.setattr(inputs.os, "scandir", real_scandir)


def test_more_shell_context_and_completion_edges(tmp_path, monkeypatch):
    assert inputs.shell_context('!cat "my \\"file"') == ("cat", 'my "file', 11)
    assert inputs.shell_context("!cat 'closed'") == ("cat", "closed", 8)
    assert inputs.shell_context('!cat "opened"') == ("cat", "opened", 8)
    assert inputs.shell_context("!\\x") == ("", "x", 2)
    parsed = inputs.shell_context("!;word")
    assert parsed == ("", "word", 4)
    assert inputs.shell_context("!verb; ec") == ("", "ec", 2)

    assert inputs.shell_escape_path("~") == "~"
    assert inputs.shell_paths("~", tmp_path) == [("~/", "~/", True)]

    with monkeypatch.context() as patch:
        patch.setattr(inputs.os, "scandir", lambda path: (_ for _ in ()).throw(OSError("no")))
        assert inputs.shell_paths("any", tmp_path) == []

    class BadDir:
        name = "badentry"
        path = str(tmp_path / "badentry")

        def is_dir(self, follow_symlinks=True):
            raise OSError("gone")

    with monkeypatch.context() as patch:
        patch.setattr(inputs.os, "scandir", lambda path: iter([BadDir()]))
        assert inputs.shell_paths("bad", tmp_path) == []

    (tmp_path / "plain.txt").write_text("x")
    assert inputs.shell_paths("plain", tmp_path, executable_only=True) == []
    assert inputs.shell_envs("no-dollar") == []
    assert inputs.shell_envs("$1") == []
    assert inputs.shell_envs("${bad-name") == []


def test_shell_context_quote_mid_word():
    assert inputs.shell_context("!cat ab'cd") == ("cat", "abcd", 5)


def test_project_history_reloads_after_the_folder_changes(tmp_path):
    import asyncio

    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    path = tmp_path / "history"
    writer = inputs.ProjectHistory(str(path), a)
    writer.append_string("from a")
    writer.cwd = str(b)
    writer.append_string("from b")

    async def loaded(history):
        return [text async for text in history.load()]

    history = inputs.ProjectHistory(str(path), a)
    assert asyncio.run(loaded(history)) == ["from a", "from b"]
    history.set_cwd(b)
    assert asyncio.run(loaded(history)) == ["from b", "from a"]


def test_file_index_handles_non_utf8_git_filenames(tmp_path):
    import os

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    with open(os.fsencode(tmp_path) + b"/bad\xffname.txt", "wb") as f:
        f.write(b"x")
    files = inputs.FileIndex(tmp_path).list()
    assert any("bad" in name and name.endswith("name.txt") for name in files)
