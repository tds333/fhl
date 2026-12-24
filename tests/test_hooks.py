"""User-configured lifecycle hooks: parsing, blocking reasons, timeouts and agent wiring."""

import subprocess
from types import SimpleNamespace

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


def test_run_event_handles_blocking_success_failure_and_streams(monkeypatch):
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        kwargs["stdin"].seek(0)
        calls[-1] += (kwargs["stdin"].read(),)
        kwargs["stderr"].write(b"refused because policy")
        kwargs["stderr"].flush()
        return SimpleNamespace(returncode=2)

    monkeypatch.setattr(hooks.subprocess, "run", fake_run)
    fhl_config.save_setting("hooks", {"pre_bash": [{"command": "check", "timeout_s": 4}]})
    assert hooks.run_event("pre_bash", {"command": "rm"}, cwd=None) is None
    assert len(calls) == 1 and calls[0][1]["timeout"] == 4
    assert b'"event": "pre_bash"' in calls[0][2] and b'"command": "rm"' in calls[0][2]
    assert hooks.run_event("pre_bash", {"command": "rm"}, cwd=None, blocking=True) == "refused because policy"

    def silent_run(command, **kwargs):
        return SimpleNamespace(returncode=3)

    monkeypatch.setattr(hooks.subprocess, "run", silent_run)
    assert hooks.run_event("pre_bash", {}, blocking=True) == "hook exited with status 3"


def test_blocking_hook_reason_prefers_stderr_and_is_truncated(monkeypatch):
    specs = [{"command": "check", "timeout_s": 1.0}]

    def both(command, **kwargs):
        kwargs["stdout"].write(b"from stdout")
        kwargs["stderr"].write(b"  from stderr  ")
        kwargs["stdout"].flush()
        kwargs["stderr"].flush()
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(hooks.subprocess, "run", both)
    assert hooks.run_event("pre_bash", {}, blocking=True, specs=specs) == "from stderr"

    def long_err(command, **kwargs):
        kwargs["stderr"].write(b"x" * 2000)
        kwargs["stderr"].flush()
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(hooks.subprocess, "run", long_err)
    assert hooks.run_event("pre_bash", {}, blocking=True, specs=specs) == "x" * 1000


def test_read_stream_turns_os_errors_into_empty_text():
    class Broken:
        def seek(self, _):
            raise OSError("gone")

    assert hooks._read_stream(Broken()) == ""


def test_run_event_timeouts_and_os_errors(monkeypatch):
    fhl_config.save_setting("hooks", {"pre_bash": [{"command": "bad", "timeout_s": 1}]})

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], args[0])

    monkeypatch.setattr(hooks.subprocess, "run", timeout)
    assert hooks.run_event("pre_bash", {}, blocking=False) is None
    assert hooks.run_event("pre_bash", {}, blocking=True) == "hook timed out after 1s"

    def missing(*args, **kwargs):
        raise OSError("not found")

    monkeypatch.setattr(hooks.subprocess, "run", missing)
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

    def fake_run(command, **kwargs):
        calls.append(command)
        kwargs["stdin"].seek(0)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(hooks.subprocess, "run", fake_run)
    agent = SimpleNamespace()
    hooks.attach(agent, tmp_path / "session-id", tmp_path)
    for i in range(3):
        assert agent.pre_bash_hook(f"echo {i}") is None
        agent.post_bash_hook(f"echo {i}", 0, 0.1)
    assert reads == 1
    assert calls == ["check", "log", "check", "log", "check", "log"]
