"""The integrated PTY wrapper: start a shell, read output, accept input, resize and close."""

import time
from types import SimpleNamespace

import pytest

from fhl import terminal_child, terminals


def wait_for(predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("timed out waiting for terminal output")


def test_terminal_runs_commands_and_tracks_output_offsets(tmp_path, monkeypatch):
    monkeypatch.setenv("SHELL", "/bin/sh")
    term = terminals.Terminal(tmp_path, "session")
    try:
        term.name = "shell"
        term.write("echo TERMINAL''OK\n")
        wait_for(lambda: "TERMINALOK" in term.read()["output"])
        first = term.read()
        assert first["id"] == term.id and first["owner"] == "session" and first["name"] == "shell"
        assert first["cwd"] == str(tmp_path) and first["exit"] is None
        assert first["cursor"] == term.offset + len(term.output)
        after = first["cursor"]
        assert term.read(after)["output"] == "" and not term.read(after)["reset"]
        term.write("echo SEC''OND\n")
        wait_for(lambda: "SECOND" in term.read()["output"])
        assert "TERMINALOK" not in term.read(after)["output"]
        term.resize(50, 120)
        term.write("exit\n")
        wait_for(lambda: term.read()["exit"] is not None)
        with pytest.raises(ValueError, match="exited"):
            term.write("echo late\n")
    finally:
        term.close()
    assert term.read()["exit"] is not None


def test_terminal_rejects_large_or_blocked_input(monkeypatch):
    term = terminals.Terminal.__new__(terminals.Terminal)
    term.process = SimpleNamespace(poll=lambda: None)
    term.fd = 99
    with pytest.raises(ValueError, match="64 KB"):
        term.write("x" * 65537)
    monkeypatch.setattr(terminals.os, "write", lambda fd, data: (_ for _ in ()).throw(BlockingIOError()))
    times = iter([100.0, 103.0])
    monkeypatch.setattr(terminals.time, "monotonic", lambda: next(times))
    with pytest.raises(ValueError, match="blocked"):
        term.write("hello")
    times = iter([200.0, 201.0])
    monkeypatch.setattr(terminals.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(terminals.os, "write", lambda fd, data: (_ for _ in ()).throw(OSError("closed")))
    with pytest.raises(ValueError, match="closed"):
        term.write("hello")


def test_terminal_close_handles_exited_and_already_gone_children(tmp_path, monkeypatch):
    term = terminals.Terminal.__new__(terminals.Terminal)
    term.process = type("P", (), {"poll": lambda self: 0})()
    term.close()  # already exited: no-op

    term.process = SimpleNamespace(poll=lambda: None, pid=1)
    monkeypatch.setattr(terminals.os, "killpg", lambda pid, sig: (_ for _ in ()).throw(ProcessLookupError()))
    term.close()

    killed = []
    class Running:
        pid = 123
        waits = 0
        def poll(self):
            return None
        def wait(self, timeout=None):
            self.waits += 1
            if self.waits == 1:
                raise terminals.subprocess.TimeoutExpired("x", timeout)
            return 0

    term.process = Running()
    monkeypatch.setattr(terminals.os, "killpg", lambda pid, sig: killed.append(sig))
    term.close()
    assert len(killed) == 2 and term.process.waits == 2


def test_terminal_child_acquires_tty_and_execs_shell(monkeypatch):
    calls = []
    monkeypatch.setattr("sys.argv", ["terminal_child", "/bin/bash"])
    monkeypatch.setattr("fcntl.ioctl", lambda *args: calls.append(("ioctl", args)))
    monkeypatch.setattr("os.execv", lambda shell, argv: calls.append(("execv", shell, argv)))
    terminal_child.main()
    assert calls[0][0] == "ioctl" and calls[0][1][0] == 0
    assert calls[1] == ("execv", "/bin/bash", ["/bin/bash", "-i"])
