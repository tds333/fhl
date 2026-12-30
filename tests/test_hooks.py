"""User-configured lifecycle hooks: parsing, blocking reasons, timeouts and agent wiring."""

import os
import signal
import subprocess
import time
from types import SimpleNamespace

import pytest

from fhl import config as fhl_config
from fhl import hooks


def test_configured_parses_strings_dicts_lists_and_clamps_timeouts():
    fhl_config.save_setting(
        "hooks",
        {
            "pre_bash": [" echo hi ", {"command": "check", "timeout_s": 1000}, {"command": "x", "timeout_s": "bad"}],
            "post_bash": "notify",
            "post_turn": {"command": "single", "timeout_s": 0},
            "ignored": [5, {"command": " "}, ""],
        },
    )
    assert hooks.configured("pre_bash") == [
        {"command": "echo hi", "timeout_s": 15.0},
        {"command": "check", "timeout_s": 120.0},
        {"command": "x", "timeout_s": 15.0},
    ]
    assert hooks.configured("post_bash") == [{"command": "notify", "timeout_s": 15.0}]
    assert hooks.configured("post_turn") == [{"command": "single", "timeout_s": 1.0}]
    assert hooks.configured("ignored") == []
    fhl_config.save_setting("hooks", [])
    assert hooks.configured("pre_bash") == []
    fhl_config.save_setting("hooks", {"pre_bash": 5})
    assert hooks.configured("pre_bash") == []


def _fake_popen(monkeypatch, calls, *, returncode=0, on_start=None, wait_error=None):
    class Proc:
        pid = 4242

        def __init__(self, command, kwargs):
            self.command, self.kwargs = command, kwargs
            self.timeout = None
            self.killed = False
            self.raised = False
            calls.append((command, kwargs, self))
            if on_start is not None:
                on_start(kwargs)

        def wait(self, timeout=None):
            self.timeout = timeout
            if wait_error is not None and not self.raised:
                self.raised = True
                raise wait_error
            return returncode

        def kill(self):
            self.killed = True

    monkeypatch.setattr(hooks.subprocess, "Popen", lambda command, **kwargs: Proc(command, kwargs))


def test_run_event_handles_blocking_success_failure_and_streams(monkeypatch):
    calls = []

    def start(kwargs):
        kwargs["stdin"].seek(0)
        calls[-1][2].stdin_data = kwargs["stdin"].read()
        kwargs["stderr"].write(b"refused because policy")
        kwargs["stderr"].flush()

    _fake_popen(monkeypatch, calls, returncode=2, on_start=start)
    fhl_config.save_setting("hooks", {"pre_bash": [{"command": "check", "timeout_s": 4}]})
    assert hooks.run_event("pre_bash", {"command": "rm"}, cwd=None) is None
    assert len(calls) == 1 and calls[0][2].timeout == 4
    assert b'"event": "pre_bash"' in calls[0][2].stdin_data and b'"command": "rm"' in calls[0][2].stdin_data
    assert hooks.run_event("pre_bash", {"command": "rm"}, cwd=None, blocking=True) == "refused because policy"

    calls.clear()
    _fake_popen(monkeypatch, calls, returncode=3)
    assert hooks.run_event("pre_bash", {}, blocking=True) == "hook exited with status 3"


def test_blocking_hook_reason_prefers_stderr_and_is_truncated(monkeypatch):
    specs = [{"command": "check", "timeout_s": 1.0}]

    def both(kwargs):
        kwargs["stdout"].write(b"from stdout")
        kwargs["stderr"].write(b"  from stderr  ")
        kwargs["stdout"].flush()
        kwargs["stderr"].flush()

    _fake_popen(monkeypatch, [], returncode=1, on_start=both)
    assert hooks.run_event("pre_bash", {}, blocking=True, specs=specs) == "from stderr"

    def long_err(kwargs):
        kwargs["stderr"].write(b"x" * 2000)
        kwargs["stderr"].flush()

    _fake_popen(monkeypatch, [], returncode=1, on_start=long_err)
    assert hooks.run_event("pre_bash", {}, blocking=True, specs=specs) == "x" * 1000


def test_read_stream_turns_os_errors_into_empty_text():
    class Broken:
        def seek(self, _):
            raise OSError("gone")

    assert hooks._read_stream(Broken()) == ""


def test_run_event_timeouts_and_os_errors(monkeypatch):
    fhl_config.save_setting("hooks", {"pre_bash": [{"command": "bad", "timeout_s": 1}]})
    calls = []
    killed = []
    monkeypatch.setattr(hooks.os, "killpg", lambda pid, sig: killed.append((pid, sig)))
    _fake_popen(monkeypatch, calls, wait_error=subprocess.TimeoutExpired("bad", 1))
    assert hooks.run_event("pre_bash", {}, blocking=False) is None
    assert hooks.run_event("pre_bash", {}, blocking=True) == "hook timed out after 1s"
    assert killed == [(4242, signal.SIGKILL), (4242, signal.SIGKILL)]

    def missing(command, **kwargs):
        raise OSError("not found")

    monkeypatch.setattr(hooks.subprocess, "Popen", missing)
    assert hooks.run_event("pre_bash", {}, blocking=False) is None
    assert hooks.run_event("pre_bash", {}, blocking=True) == "hook could not run (not found)"
    assert hooks.run_event("post_turn", {}) is None


def test_attach_wires_pre_post_and_start_hooks(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(hooks, "run_event", lambda *a, **k: events.append((a, k)) or "blocked")
    agent = SimpleNamespace()
    hooks.attach(agent, tmp_path / "session-id", tmp_path)
    assert agent.pre_bash_hook("ls") == "blocked"
    assert agent.post_bash_hook("ls", 2, 1.23456) is None
    assert events[0][0][0] == "on_session_start"
    assert events[0][0][1] == {"session": "session-id", "cwd": str(tmp_path)}
    assert events[1][0][0] == "pre_bash" and events[1][1]["blocking"] is True
    assert events[1][0][1] == {"session": "session-id", "cwd": str(tmp_path), "command": "ls"}
    assert events[2][0][0] == "post_bash" and events[2][1]["blocking"] is False
    assert events[2][0][1]["exit_code"] == 2 and events[2][0][1]["duration_s"] == 1.235


def test_attach_reads_hook_config_once_for_all_commands(tmp_path, monkeypatch):
    fhl_config.save_setting(
        "hooks",
        {
            "pre_bash": [{"command": "check", "timeout_s": 4}],
            "post_bash": [{"command": "log"}],
        },
    )
    reads = 0
    original = fhl_config.load_settings

    def load_settings():
        nonlocal reads
        reads += 1
        return original()

    monkeypatch.setattr(fhl_config, "load_settings", load_settings)
    calls = []

    def fake_popen(command, **kwargs):
        calls.append(command)
        kwargs["stdin"].seek(0)
        return SimpleNamespace(wait=lambda timeout=None: 0)

    monkeypatch.setattr(hooks.subprocess, "Popen", fake_popen)
    agent = SimpleNamespace()
    hooks.attach(agent, tmp_path / "session-id", tmp_path)
    for i in range(3):
        assert agent.pre_bash_hook(f"echo {i}") is None
        agent.post_bash_hook(f"echo {i}", 0, 0.1)
    assert reads == 1
    assert calls == ["check", "log", "check", "log", "check", "log"]


def test_hook_timeout_kills_child_processes(tmp_path):
    pidfile = tmp_path / "child.pid"
    command = f"sleep 30 & echo $! > {pidfile}; wait"
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            hooks._run_shell_json(command, {}, 0.3)
        child = int(pidfile.read_text(encoding="utf-8").strip())
        deadline = time.time() + 1.5
        while time.time() < deadline:
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                break
            time.sleep(0.02)
        else:
            pytest.fail("the hook's child process survived the timeout")
    finally:
        if pidfile.exists():
            try:
                os.kill(int(pidfile.read_text(encoding="utf-8").strip()), signal.SIGKILL)
            except ProcessLookupError, ValueError, OSError:
                pass


def test_hook_timeout_handles_a_missing_group_and_unresponsive_wait(monkeypatch):
    class Proc:
        pid = 4242

        def __init__(self):
            self.killed = False

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired("x", 1)

        def kill(self):
            self.killed = True

    proc = Proc()
    monkeypatch.setattr(hooks.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(hooks.os, "killpg", lambda pid, sig: (_ for _ in ()).throw(ProcessLookupError()))
    with pytest.raises(subprocess.TimeoutExpired):
        hooks._run_shell_json("x", {}, 1)
    assert proc.killed


def test_attach_captures_specs_for_later_lifecycle_events(tmp_path, monkeypatch):
    fhl_config.save_setting(
        "hooks",
        {
            "post_turn": [{"command": "after"}],
            "on_session_end": [{"command": "bye"}],
        },
    )
    agent = SimpleNamespace()
    hooks.attach(agent, tmp_path / "session-id", tmp_path)
    assert agent.hook_specs["post_turn"] == [{"command": "after", "timeout_s": 15.0}]
    assert agent.hook_specs["on_session_end"] == [{"command": "bye", "timeout_s": 15.0}]
