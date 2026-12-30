"""Slash-command dispatch branches for the interactive UI."""

import io
from types import SimpleNamespace
from typing import Any

from fhl import ui
from fhl.runtime import providers


def make_interactive(tmp_path, monkeypatch):
    obj: Any = object.__new__(ui.Interactive)
    state = SimpleNamespace(
        cfg={
            "model": "m",
            "api_format": providers.RESPONSES,
            "reasoning_effort": "low",
            "context_window": 1000,
            "project_instructions": True,
        },
        meta={
            "model_calls": 2,
            "input_tokens": 100,
            "cached_tokens": 10,
            "output_tokens": 20,
            "tool_calls": 1,
            "transcript_edits": 0,
            "last_context_tokens": 10,
            "auth": "api_key",
            "cost_usd": 0.01,
        },
        items=[],
        provider=SimpleNamespace(name=providers.RESPONSES),
    )
    state.switch_api = lambda *a, **k: None
    obj.agent = state
    obj.dir = tmp_path / "session"
    obj.dir.mkdir()
    obj.cwd = tmp_path
    obj.overrides = {}
    obj.log = None
    obj.prompt = SimpleNamespace(vim=False, set_vim=lambda on: setattr(obj.prompt, "vim", on))
    obj.renderer = SimpleNamespace(
        info=lambda renderable, kind="info": calls.append(("renderer-info", renderable)),
        thinking="titles",
        server="",
        expanded=False,
    )
    obj.theme_setting = "auto"
    obj.terminal_theme = None
    obj.model_cache = {}
    obj.say = lambda text, style_="": calls.append(("say", text, style_))
    obj.select = lambda *a, **k: 0
    obj.models = list
    obj.help = lambda: calls.append(("help",))
    obj.undo = lambda: calls.append(("undo",))
    obj.choose_provider = lambda arg: calls.append(("provider", arg))
    obj.fork = lambda: calls.append(("fork",))
    obj.resume = lambda: calls.append(("resume",))
    obj.login = lambda: calls.append(("login",))
    obj.logout = lambda arg: calls.append(("logout", arg))
    obj.mcp = lambda arg: calls.append(("mcp", arg))
    obj.diff = lambda arg: calls.append(("diff", arg))
    obj.copy = lambda arg: calls.append(("copy", arg))
    obj.apply_theme = lambda name: calls.append(("theme", name))
    obj.refresh = lambda: calls.append(("refresh",))
    obj.forget_inputs = lambda: calls.append(("forget",))
    obj.start_over = lambda: calls.append(("start-over",))
    obj.open = lambda d: calls.append(("open", d.name))
    obj.permissions = lambda: {"project_instructions": True}
    obj.set_config = lambda key, value: (calls.append(("set-config", key, value)), state.cfg.__setitem__(key, value))
    obj.set_session_config = lambda key, value: (
        calls.append(("set-session", key, value)),
        state.cfg.__setitem__(key, value),
    )
    calls = []
    return obj, state, calls


def test_ui_command_quit_help_and_simple_commands(tmp_path, monkeypatch):
    obj, _state, calls = make_interactive(tmp_path, monkeypatch)
    assert obj.command("/quit") == "quit"
    obj.command("/help")
    obj.command("/undo")
    obj.command("/provider work")
    obj.command("/fork")
    obj.command("/status")
    obj.command("/resume")
    obj.command("/login")
    obj.command("/logout")
    obj.command("/mcp files")
    obj.command("/diff --stat")
    obj.command("/copy code")
    assert ("help",) in calls and ("fork",) in calls and ("provider", "work") in calls
    assert ("mcp", "files") in calls and ("diff", "--stat") in calls and ("copy", "code") in calls


def test_ui_command_model_effort_thinking_theme_and_toggles(tmp_path, monkeypatch):
    obj, state, calls = make_interactive(tmp_path, monkeypatch)
    from fhl import config

    monkeypatch.setattr(config, "model_changes", lambda cfg, model: {"context_window": 2000})
    monkeypatch.setattr(config, "model_efforts", lambda cfg: ["low", "high"])
    monkeypatch.setattr(config, "save_setting", lambda key, value: calls.append(("save", key, value)))

    # /model with no cached list
    obj.command("/model")
    assert any(c[0] == "say" and "switches" in c[1] for c in calls)

    # /model picker: integer, typed string, None; and a typed unknown name with suggestions.
    obj.models = lambda: ["m", "new"]
    obj.select = lambda *a, **k: 0
    obj.command("/model")
    obj.select = lambda *a, **k: "typed"
    obj.command("/model")
    assert "typed" in obj.model_cache[(providers.RESPONSES, None)]
    obj.select = lambda *a, **k: None
    obj.command("/model")

    monkeypatch.setattr(ui.difflib, "get_close_matches", lambda *a, **k: ["m"])
    obj.select = lambda *a, **k: 0
    obj.command("/model unknown")
    obj.select = lambda *a, **k: 1
    obj.command("/model unknown")
    assert state.cfg["model"] == "unknown"
    obj.select = lambda *a, **k: None
    obj.command("/model unknown")

    # Gateway route: failure and successful conversion of an existing transcript.
    state.cfg["gateway"] = {"api_base": "https://gw"}
    obj.select = lambda *a, **k: 1
    monkeypatch.setattr(
        config, "gateway_route", lambda model, gw: {"api_format": providers.CHAT, "api_base": "https://x"}
    )
    state.switch_api = lambda *a, **k: (_ for _ in ()).throw(ValueError("cannot switch"))
    obj.command("/model next")
    assert any(c[0] == "say" and "cannot switch" in c[1] for c in calls)
    state.items = [{"role": "user"}]
    state.switch_api = lambda *a, **k: calls.append(("switch-api", a, k))
    obj.command("/model next")
    assert any(c[0] == "switch-api" for c in calls)
    state.cfg.pop("gateway")

    # Reasoning effort changed: mention it.
    state.cfg["reasoning_effort"] = "high"
    monkeypatch.setattr(config, "model_changes", lambda cfg, model: {"reasoning_effort": "low"})
    obj.command("/model m")
    assert any(c[0] == "say" and "Reasoning effort" in c[1] for c in calls)

    # /effort
    monkeypatch.setattr(config, "model_efforts", lambda cfg: [])
    obj.command("/effort")
    monkeypatch.setattr(config, "model_efforts", lambda cfg: ["none", "high"])
    state.cfg["reasoning_effort"] = "high"
    obj.command("/effort off")
    assert state.cfg["reasoning_effort"] == "none"
    obj.command("/effort on")
    assert state.cfg["reasoning_effort"] == "high"
    obj.select = lambda *a, **k: None
    obj.command("/effort")
    obj.command("/effort bogus")
    assert any(c[0] == "say" and "takes the effort" in c[1] for c in calls)

    # /thinking
    obj.select = lambda *a, **k: 0
    obj.command("/thinking")
    obj.command("/thinking full")
    obj.command("/thinking bogus")
    assert obj.renderer.thinking in ("titles", "full")

    # /theme
    obj.command("/theme dark")
    assert obj.theme_setting == "dark"
    terminal = SimpleNamespace(
        set_auto=lambda on: calls.append(("set-auto", on)), refresh=lambda: calls.append(("refresh",))
    )
    obj.terminal_theme = terminal
    obj.command("/theme auto")
    obj.command("/theme bogus")
    obj.select = lambda *a, **k: None
    obj.command("/theme")
    assert any(c[0] == "say" and "/theme takes" in c[1] for c in calls)

    # /vim and /mouse
    obj.command("/vim on")
    assert obj.prompt.vim is True
    obj.command("/vim off")
    assert obj.prompt.vim is False
    obj.command("/vim")
    obj.command("/mouse on")
    obj.command("/mouse off")
    obj.command("/mouse")
    assert ("save", "editor_mode", "emacs") in calls or any(c[0] == "save" for c in calls)


def test_ui_command_context_skills_new_rename_export_usage(tmp_path, monkeypatch):
    obj, state, calls = make_interactive(tmp_path, monkeypatch)
    from fhl import session

    transcript = obj.dir / "transcript.json"
    transcript.write_text('{"items": []}', encoding="utf-8")
    monkeypatch.setattr(ui.subprocess, "call", lambda *a, **k: 0)
    obj.command("/context")
    assert any(c[0] == "say" and "unchanged" in c[1] for c in calls)
    monkeypatch.setattr(
        ui.subprocess, "call", lambda *a, **k: transcript.write_text('{"items": [1]}', encoding="utf-8")
    )
    stdout = io.StringIO()
    monkeypatch.setattr(ui.sys, "stdout", stdout)
    obj.log = object()
    obj.command("/context")
    assert "1049h" in stdout.getvalue()
    assert any(c[0] == "say" and "Your edits" in c[1] for c in calls)
    obj.log = None

    monkeypatch.setattr(session, "skills", lambda cwd, project=True, cfg=None: [{"name": "s", "description": "d"}])
    obj.command("/skills")
    assert any(c[0] == "renderer-info" for c in calls if hasattr(c[0], "__len__"))

    created = tmp_path / "created"
    created.mkdir()
    monkeypatch.setattr(session, "create", lambda *a, **k: created)
    obj.command("/new")
    assert ("start-over",) in calls

    monkeypatch.setattr(session, "set_title", lambda d, title: calls.append(("title", title)))
    obj.command("/rename New name")
    obj.command("/rename")
    assert any(c[0] == "say" and "Usage: /rename" in c[1] for c in calls)

    target = tmp_path / "out.md"
    monkeypatch.setattr(session, "export_markdown", lambda d: "MARKDOWN")
    monkeypatch.setattr("fhl.export.export_html", lambda d: "HTML")
    obj.command(f"/export {target}")
    assert target.read_text() == "MARKDOWN"
    html = tmp_path / "out.html"
    obj.command(f"/export {html}")
    assert html.read_text() == "HTML"

    state.meta["auth"] = "chatgpt"
    obj.command("/usage")
    assert any(c[0] == "say" and "ChatGPT plan" in c[1] for c in calls)
    state.meta["auth"] = "api_key"
    obj.command("/usage")
    assert any(c[0] == "say" and "This session" in c[1] for c in calls)


def test_rename_reports_a_busy_session_instead_of_crashing(tmp_path, monkeypatch):
    from fhl import ui

    obj: Any = object.__new__(ui.Interactive)
    obj.cwd = tmp_path
    obj.dir = tmp_path
    said = []
    obj.say = lambda text, style_="": said.append(text)
    monkeypatch.setattr(
        ui.session,
        "set_title",
        lambda d, title: (_ for _ in ()).throw(RuntimeError("the model is working in that session")),
    )
    obj.command("/rename New")
    assert any("Not renamed" in text and "working" in text for text in said)
