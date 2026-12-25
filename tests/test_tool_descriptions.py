"""Only interactive turns ask for bash descriptions, independently of optional progress updates."""

import io
import json
import sys
from pathlib import Path

import pytest
from fake_providers import FakeAnthropic, FakeChat, text, tool_use
from fakes import FakeResponses, call, say
from prompt_toolkit.output import DummyOutput
from rich.console import Console
from test_progress_updates import agent, fake

from fhl import config as fhl_config
from fhl import session, ui
from fhl.runtime import shellenv
from fhl.runtime.agent import tool_specs
from fhl.runtime.workdir import resolve_workdir


def test_interactive_protocol_requires_description_and_returns_fresh_specs():
    specs = tool_specs("someone")
    description = specs[0]["description"]
    assert f"as someone in {Path.cwd().resolve()}" in description
    params = specs[0]["parameters"]
    assert set(params["properties"]) == {"command", "timeout_s", "description"}
    assert params["required"] == ["command", "description"]
    description = params["properties"]["description"]
    assert description["type"] == "string"
    for guidance in ("active voice", "person's language", "Do not echo", "5–10", "pipes", "Discard all local changes"):
        assert guidance in description["description"]
    params["properties"].pop("description")
    params["required"].remove("description")
    assert tool_specs("someone")[0]["parameters"]["required"] == ["command", "description"]


@pytest.mark.parametrize("provider", ["openai-responses", "openai-chat", "anthropic"])
@pytest.mark.parametrize("enabled", [False, True])
def test_descriptions_survive_all_providers_and_progress_toggle_without_extra_requests(tmp_path, provider, enabled):
    args = {"command": "printf actual-output", "description": "检查回归测试"}
    script = {
        "openai-responses": [[call("bash", 1, **args)], [say("Done")]],
        "openai-chat": [{"tool_calls": [("bash", args)]}, {"content": "Done"}],
        "anthropic": [[tool_use("bash", 1, **args)], [text("Done")]],
    }[provider]
    srv = {"openai-responses": FakeResponses, "openai-chat": FakeChat, "anthropic": FakeAnthropic}[provider](script * 2)
    try:
        a = agent(tmp_path, srv, provider, progress_updates=enabled)
        seen = []
        a.observer = lambda kind, data: seen.append((kind, data))
        assert a.submit("check") == ("replied", "Done")
        assert len(srv.requests) == 2
        a.cfg["progress_updates"] = not enabled
        a.load_prompt()
        assert a.tools == tool_specs(a.user, workdir=a.cfg.get("workdir"))
        assert a.submit("check again") == ("replied", "Done")
        assert len(srv.requests) == 4
        for request in srv.requests:
            tool = request["tools"][0]
            tool = tool.get("function", tool)
            schema = tool.get("parameters", tool.get("input_schema"))
            assert schema["required"] == ["command", "description"]
            assert schema["properties"]["description"]["type"] == "string"
        assert next(d for k, d in seen if k == "tool_start")["args"] == args
        assert "actual-output" in next(d for k, d in seen if k == "tool_end")["result"]
    finally:
        srv.close()


@pytest.mark.parametrize("provider", ["openai-responses", "openai-chat", "anthropic"])
def test_headless_runs_omit_description_even_with_progress_updates(tmp_path, provider):
    srv = fake(provider, [None, "Done."])
    try:
        a = agent(tmp_path, srv, provider, progress_updates=True)
        assert a.run() == 0
        assert len(srv.requests) == 2
        for request in srv.requests:
            tool = request["tools"][0]
            tool = tool.get("function", tool)
            schema = tool.get("parameters", tool.get("input_schema"))
            assert set(schema["properties"]) == {"command", "timeout_s"}
            assert schema["required"] == ["command"]
            assert "bash -c" in tool["description"]
    finally:
        srv.close()


def test_bash_starts_in_configured_workdir_not_a_different_context_cwd(tmp_path):
    work = tmp_path / "configured"
    work.mkdir()
    args = {"command": "pwd", "description": "Print working directory"}
    srv = FakeResponses([[call("bash", 1, **args)], [say("Done")]])
    try:
        a = agent(tmp_path, srv, workdir=str(work))
        (a.h / "task.md").write_text(session.context_block(tmp_path) + "Run pwd\n", encoding="utf-8")
        seen = []
        a.observer = lambda kind, data: seen.append((kind, data))
        assert a.submit("check") == ("replied", "Done")
        result = next(d for k, d in seen if k == "tool_end")["result"]
        assert str(work.resolve()) in result
        assert f"in {work.resolve()}" in a.tools[0]["description"]
    finally:
        srv.close()


def test_missing_workdir_falls_back_to_the_process_cwd(tmp_path, monkeypatch):
    launch = tmp_path / "launch"
    launch.mkdir()
    monkeypatch.chdir(launch)
    args = {"command": "pwd", "description": "Print working directory"}
    srv = FakeResponses([[call("bash", 1, **args)], [say("Done")]])
    try:
        a = agent(tmp_path, srv)
        cfg = json.loads((a.h / "config.json").read_text(encoding="utf-8"))
        cfg.pop("workdir")
        (a.h / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        a.load_config()
        seen = []
        a.observer = lambda kind, data: seen.append((kind, data))
        assert a.submit("check") == ("replied", "Done")
        result = next(d for k, d in seen if k == "tool_end")["result"]
        assert str(launch.resolve()) in result
        assert f"in {Path.cwd().resolve()}" in a.tools[0]["description"]
    finally:
        srv.close()


def test_resolve_workdir_expands_and_resolves_paths(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    assert resolve_workdir({"workdir": "project"}) == project.resolve()
    assert resolve_workdir({"workdir": "~/project"}) == project.resolve()
    assert resolve_workdir({}) == tmp_path.resolve()
    assert resolve_workdir({"workdir": None}, fallback=project) == project.resolve()


def test_unresolvable_workdir_deferred_to_bash_invocation(tmp_path, monkeypatch):
    path = tmp_path / "loop"

    def fail_resolve(self, strict=False):
        raise OSError("symlink loop")

    monkeypatch.setattr(Path, "resolve", fail_resolve)
    assert resolve_workdir({"workdir": str(path)}) == path
    description = tool_specs("root", workdir=path)[0]["description"]
    assert f"in {path}" in description


def test_interactive_session_uses_configured_workdir_for_hooks_renderer_and_snapshots(tmp_path, monkeypatch):
    launch = tmp_path / "launch"
    launch.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(launch)
    seen = tmp_path / "hook-event.json"
    script = tmp_path / "hook.py"
    script.write_text(
        f"import json, sys\nopen({str(seen)!r}, 'w').write(json.dumps(json.load(sys.stdin)))\n",
        encoding="utf-8",
    )
    fhl_config.save_setting("hooks", {"pre_bash": [f"{sys.executable} {script}"]})
    app = ui.Interactive(session.create(work, interactive=True), launch, pt_output=DummyOutput())
    assert app.renderer.workdir == work.resolve()
    assert app.snaps.workdir == work.resolve()
    hook = app.agent.pre_bash_hook
    assert hook is not None and hook("echo hi") is None
    assert json.loads(seen.read_text(encoding="utf-8"))["cwd"] == str(work.resolve())


def test_interactive_missing_workdir_falls_back_to_its_cwd_not_the_process_cwd(tmp_path, monkeypatch):
    launch = tmp_path / "launch"
    launch.mkdir()
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(launch)
    h = session.create(here, interactive=True)
    cfg = json.loads((h / "config.json").read_text(encoding="utf-8"))
    cfg["workdir"] = None
    (h / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    app = ui.Interactive(h, here, pt_output=DummyOutput())
    assert app.renderer.workdir == here.resolve()
    assert app.snaps.workdir == here.resolve()


def test_on_session_start_hook_runs_before_interactive_start_loads_config(tmp_path, monkeypatch):
    launch = tmp_path / "launch"
    launch.mkdir()
    monkeypatch.chdir(launch)
    work = tmp_path / "work"
    work.mkdir()
    changed = tmp_path / "changed"
    changed.mkdir()
    h = session.create(work, interactive=True)
    script = tmp_path / "hook.py"
    script.write_text(
        "import json\n"
        "from pathlib import Path\n"
        f"p = Path({str(h / 'config.json')!r})\n"
        "cfg = json.loads(p.read_text(encoding='utf-8'))\n"
        f"cfg['workdir'] = {str(changed)!r}\n"
        "p.write_text(json.dumps(cfg), encoding='utf-8')\n",
        encoding="utf-8",
    )
    fhl_config.save_setting("hooks", {"on_session_start": [f"{sys.executable} {script}"]})
    app = ui.Interactive(h, launch, pt_output=DummyOutput())
    assert app.agent.cfg["workdir"] == str(changed)
    assert f"in {changed.resolve()}" in app.agent.tools[0]["description"]


def test_resuming_uses_the_current_interface_not_the_original_session(tmp_path):
    srv = FakeResponses([[say("First")], [say("Second")], [say("Third")]])
    try:
        a = agent(tmp_path, srv, progress_updates=False)
        assert a.submit("interactive") == ("replied", "First")
        assert ui.run_headless(a.h, console=Console(file=io.StringIO()), message="script") == (0, "Second")
        assert a.submit("interactive again") == ("replied", "Third")
        params = [r["tools"][0]["parameters"] for r in srv.requests]
        assert ["description" in p["properties"] for p in params] == [True, False, True]
        assert params[1]["required"] == ["command"]
    finally:
        srv.close()


def test_sh_fallback_is_announced_in_tool_and_context(tmp_path, monkeypatch):
    monkeypatch.setattr(shellenv.shutil, "which", lambda name: "/usr/bin/bash" if name == "bash" else None)
    assert "user shell: " in session.environment(tmp_path)
    assert "commands run in bash -c" in session.environment(tmp_path)
    assert "bash -c" in tool_specs("root")[0]["description"]

    monkeypatch.setattr(shellenv.shutil, "which", lambda name: "/bin/sh" if name == "sh" else None)
    assert shellenv.command_shell() == "/bin/sh"
    description = tool_specs("root")[0]["description"]
    assert "POSIX shell command (sh -c; bash is not installed)" in description
    assert f"as root in {Path.cwd().resolve()}" in description
    assert "POSIX sh syntax: no arrays, [[ ]], pipefail or process substitution" in description
    assert "bash -c" not in description
    assert "user shell: " in session.environment(tmp_path)
    assert "commands run in sh -c; bash is not installed" in session.environment(tmp_path)
