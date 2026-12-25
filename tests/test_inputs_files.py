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
