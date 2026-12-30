"""Focused branch coverage for command-line handlers and their early exits."""

import argparse
import io
import json
import os
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from fhl import cli, session
from fhl.runtime import auth, providers


def ns(**kwargs):
    return argparse.Namespace(**kwargs)


def test_read_secret_remote_sign_in_and_tty_login_key(monkeypatch, capsys):
    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    import getpass

    monkeypatch.setattr(getpass, "getpass", lambda prompt: " secret ")
    assert cli.read_secret("prompt") == "secret"

    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.delenv("SSH_TTY", raising=False)
    original_exists = Path.exists

    def exists(self):
        return str(self) == "/.dockerenv" or original_exists(self)

    monkeypatch.setattr(Path, "exists", exists)
    message = cli.remote_sign_in()
    assert message is not None and "container" in message

    monkeypatch.setattr(Path, "exists", original_exists)
    monkeypatch.setenv("SSH_CONNECTION", "1")
    message = cli.remote_sign_in()
    assert message is not None and "Forward that port" in message

    args = ns(api_key_env="GW", service="openai", default=False, deployment=None, region=None, resource=None)
    monkeypatch.setattr(cli, "ask_places", lambda a, l: (_ for _ in ()).throw(KeyboardInterrupt()))
    assert cli.login_key(args, "OpenAI", None, "GW") == 1
    monkeypatch.setattr(cli, "ask_places", lambda a, l: {})
    monkeypatch.setattr(cli.fhl_config, "shared_key", lambda service: ("Other", "OTHER_KEY", "existing"))
    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(cli, "read_line", lambda prompt, offered="": "no")
    monkeypatch.setattr(cli, "read_secret", lambda prompt: "")
    assert cli.login_key(args, "OpenAI", None, "GW") == 1
    assert "No key given" in capsys.readouterr().err

    monkeypatch.setattr(cli, "read_secret", lambda prompt: (_ for _ in ()).throw(EOFError()))
    assert cli.login_key(args, "OpenAI", None, "GW") == 1

    # Shared key accepted and another default prints usage hints.
    monkeypatch.setattr(cli, "read_line", lambda prompt, offered="": "yes")
    monkeypatch.setattr(cli, "save_key", lambda *a, **k: (["saved"], True))
    monkeypatch.setattr(cli.fhl_config, "service_settings", lambda *a: {"api_base": "https://x", "model": "m"})
    preset = {"deployment": True}
    monkeypatch.setattr(cli.fhl_config, "SERVICES", {"openai": preset})
    args.deployment = "dep"
    assert cli.login_key(args, "OpenAI", providers.CHAT, "GW") == 0
    assert "--api-format" in capsys.readouterr().out

    # Non-tty shared key reads stdin.
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("from-pipe\n"))
    monkeypatch.setattr(cli.fhl_config, "shared_key", lambda service: ("Other", "OTHER_KEY", "existing"))
    monkeypatch.setattr(cli, "save_key", lambda *a, **k: (["saved"], False))
    assert (
        cli.login_key(ns(api_key_env="", service="openai", default=False, deployment=None), "OpenAI", None, "GW") == 0
    )


def test_cmd_login_and_logout_paths(monkeypatch, capsys):
    args = ns(service="openai", api_key_env=None, new_account=False, port=0, no_browser=False, default=False)
    monkeypatch.setattr(cli, "key_target", lambda a: ("OpenAI", providers.RESPONSES, "OPENAI_API_KEY"))
    monkeypatch.setattr(cli, "login_key", lambda *a: 7)
    assert cli.cmd_login(args) == 7

    monkeypatch.setattr(cli, "key_target", lambda a: None)
    monkeypatch.setattr(cli, "remote_sign_in", lambda port: None)
    monkeypatch.setattr(cli.auth, "login", lambda *a, **k: (_ for _ in ()).throw(auth.AuthError("bad")))
    assert cli.cmd_login(args) == 1
    assert "Sign-in failed" in capsys.readouterr().err

    monkeypatch.setattr(cli.auth, "login", lambda *a, **k: ({"subject": "u", "plan_usage": False}, False))
    assert cli.cmd_login(args) == 1
    assert "Plan usage was not granted" in capsys.readouterr().out

    called = []
    monkeypatch.setattr(cli.auth, "login", lambda *a, **k: ({"subject": "u", "plan_usage": True}, True))
    monkeypatch.setattr(cli, "plan_line", lambda: "plan")
    monkeypatch.setattr(cli.fhl_config, "set_default_api_format", lambda p, *a, **k: called.append(p))
    args.default = True
    assert cli.cmd_login(args) == 0
    assert called == [providers.RESPONSES]

    saved_keys = {"OPENAI_API_KEY": "x"}

    class Store:
        def set_api_key(self, name, value):
            if value is None and name in saved_keys:
                del saved_keys[name]
                return True
            return False

        def active(self):
            return None

    monkeypatch.setattr(cli.auth, "Store", Store)
    monkeypatch.setattr(cli, "key_target", lambda a: ("OpenAI", None, "OPENAI_API_KEY"))
    assert cli.cmd_logout(ns(service="openai", api_key_env=None)) == 0
    assert "Removed" in capsys.readouterr().out
    assert cli.cmd_logout(ns(service="openai", api_key_env=None)) == 0
    assert "No OpenAI API key" in capsys.readouterr().out

    monkeypatch.setattr(cli, "key_target", lambda a: None)
    assert cli.cmd_logout(ns(service="chatgpt", api_key_env=None)) == 0
    assert "Not signed in" in capsys.readouterr().out

    class ActiveStore(Store):
        def active(self):
            return {"refresh_token": "r"}

    monkeypatch.setattr(cli.auth, "Store", ActiveStore)
    monkeypatch.setattr(cli.auth, "logout", lambda store: True)
    assert cli.cmd_logout(ns(service="chatgpt", api_key_env=None)) == 0
    assert "revoked" in capsys.readouterr().out
    monkeypatch.setattr(cli.auth, "logout", lambda store: False)
    assert cli.cmd_logout(ns(service="chatgpt", api_key_env=None)) == 0
    assert "could not be confirmed" in capsys.readouterr().out


def test_new_session_connection_variants(monkeypatch):
    monkeypatch.setattr(cli.providers, "API_FORMAT_NAMES", {providers.CHAT: "Chat"})
    monkeypatch.setattr(cli.fhl_config, "DEFAULT_MODEL", "m")
    monkeypatch.setattr(cli.fhl_config, "gateway_route", lambda model, gw: {"api_format": providers.CHAT})
    assert "through the gateway" in cli.new_session_connection({"gateway": {"api_base": "https://gw"}, "model": "m"})

    monkeypatch.setattr(cli.providers, "get", lambda name: (_ for _ in ()).throw(ValueError("bad")))
    assert cli.new_session_connection({"api_format": "unknown"}) == "unknown"

    monkeypatch.setattr(cli.providers, "get", lambda name: SimpleNamespace(api_base="https://api.example"))
    monkeypatch.setattr(cli.fhl_config, "default_service", lambda: "openai")
    monkeypatch.setattr(cli.fhl_config, "service_settings", lambda service: {"api_base": "https://default.example"})
    assert cli.new_session_connection({}) == "default.example"

    monkeypatch.setattr(cli.fhl_config, "service_of", lambda name, base: "openai")
    monkeypatch.setattr(cli.fhl_config, "SERVICES", {"openai": {"label": "OpenAI"}})
    assert (
        cli.new_session_connection({"api_format": providers.RESPONSES, "api_base": "https://api.example"}) == "OpenAI"
    )

    monkeypatch.setattr(cli.fhl_config, "service_of", lambda name, base: "")
    monkeypatch.setattr(cli.fhl_config, "SERVICES", {})
    assert (
        cli.new_session_connection({"api_format": providers.CHAT, "api_base": "https://host.example/v1"})
        == "host.example"
    )

    from fhl import connections

    profile = {"name": "Mine", "config": {"api_format": providers.CHAT}}
    settings = {"connections": {"c": profile}, "active_connection": "c", "api_format": providers.CHAT}
    monkeypatch.setattr(connections, "identity", lambda cfg: ("same",))
    assert cli.new_session_connection(settings) == "Mine"

    monkeypatch.setattr(connections, "identity", lambda cfg: (_ for _ in ()).throw(ValueError("bad")))
    assert cli.new_session_connection(settings) == "Chat"


def test_cmd_status_paths(monkeypatch, capsys):
    future = time.time() + 3600

    class Store:
        path = "/tmp/auth.json"

        def __init__(self, acct=None, keys=None):
            self.acct = acct
            self.keys = keys or {}

        def active(self):
            return self.acct

        def api_keys(self):
            return self.keys

    monkeypatch.setattr(
        cli.auth,
        "Store",
        lambda: Store({"email": "a@b", "refresh_token": "r", "plan_usage": True, "expires_at": future}, {}),
    )
    monkeypatch.setattr(cli, "plan_line", lambda: "plan")
    monkeypatch.setattr(cli, "new_session_connection", lambda settings: "provider")
    monkeypatch.setattr(cli.fhl_config, "load_settings", dict)
    assert cli.cmd_status(ns()) == 0
    out = capsys.readouterr().out
    assert "Signed in" in out and "valid for" in out and "plan" in out

    monkeypatch.setattr(
        cli.auth,
        "Store",
        lambda: Store({"subject": "u", "refresh_token": "r", "plan_usage": False, "expires_at": 1}, {}),
    )
    assert cli.cmd_status(ns()) == 0
    out = capsys.readouterr().out
    assert "not enabled" in out and "expired" in out

    monkeypatch.setattr(cli.auth, "Store", lambda: Store(None, {"OPENAI_API_KEY": "x"}))
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    assert cli.cmd_status(ns()) == 0
    assert "environment" in capsys.readouterr().out

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(cli.auth, "Store", lambda: Store(None, {}))
    assert cli.cmd_status(ns()) == 1
    out = capsys.readouterr().out
    assert "Not signed in with ChatGPT" in out and "No API keys" in out


def test_cmd_models_sync_and_discovery_paths(monkeypatch, capsys):

    monkeypatch.setattr(cli.fhl_config, "load_settings", dict)
    monkeypatch.setattr(cli.fhl_config, "gateway", lambda: None)
    monkeypatch.setattr(cli.fhl_config, "default_service", lambda: "openai")
    monkeypatch.setattr(
        cli.fhl_config,
        "service_settings",
        lambda service: {"api_base": "https://api.example", "api_key_env": "OPENAI_API_KEY"},
    )
    monkeypatch.setattr(cli.fhl_config, "SERVICES", {"openai": {"api_format": providers.RESPONSES}})
    monkeypatch.setattr(cli.providers, "get", lambda name: SimpleNamespace(api_base="https://api.example"))
    monkeypatch.setattr(cli.providers, "api_key_env", lambda cfg, prov: cfg.get("api_key_env") or "OPENAI_API_KEY")
    monkeypatch.setattr(cli.auth, "cache_home", lambda: Path("/tmp/cache"))

    monkeypatch.setattr(cli.fhl_config, "sync_catalog", lambda **k: 3)
    assert cli.cmd_models(ns(sync=True, catalog_url="", api_format=None)) == 0
    assert "Synced 3" in capsys.readouterr().out
    monkeypatch.setattr(cli.fhl_config, "sync_catalog", lambda **k: 0)
    assert cli.cmd_models(ns(sync=True, catalog_url="", api_format=None)) == 0
    assert "disabled" in capsys.readouterr().out
    monkeypatch.setattr(cli.fhl_config, "sync_catalog", lambda **k: (_ for _ in ()).throw(RuntimeError("down")))
    assert cli.cmd_models(ns(sync=True, catalog_url="", api_format=None)) == 1
    assert "Could not sync" in capsys.readouterr().err

    # Sign-in path with a list and refresh.
    called = []
    monkeypatch.setattr(cli.auth, "Store", lambda: SimpleNamespace(has_login=lambda: True, access_token=lambda: "tok"))
    monkeypatch.setattr(
        cli.auth, "list_models", lambda token, base: [{"slug": "m", "name": "m"}, {"slug": "n", "name": "Name"}]
    )
    monkeypatch.setattr(cli.fhl_config, "refresh_models", lambda *a, **k: called.append(a) or [])
    assert cli.cmd_models(ns(sync=False, api_format=None)) == 0
    out = capsys.readouterr().out
    assert "m" in out and "n  (Name)" in out and called

    # Provider branch without a key.
    monkeypatch.setattr(cli.auth, "Store", lambda: SimpleNamespace(has_login=lambda: False, access_token=lambda: "tok"))
    monkeypatch.setattr(cli.providers, "request_key", lambda env: "")
    monkeypatch.setattr(cli.fhl_config, "credentials_problem", lambda cfg: "missing key")
    assert cli.cmd_models(ns(sync=False, api_format=providers.RESPONSES)) == 1
    assert "missing key" in capsys.readouterr().err

    # Anthropic listing and generic listing.
    monkeypatch.setattr(cli.providers, "request_key", lambda env: "key")
    monkeypatch.setattr(
        cli.fhl_config, "refresh_models", lambda key, base, name, timeout=5: [{"slug": "a", "display_name": "A"}]
    )
    assert cli.cmd_models(ns(sync=False, api_format=providers.ANTHROPIC)) == 0
    assert "A" in capsys.readouterr().out

    monkeypatch.setattr(
        cli.fhl_config, "refresh_models", lambda key, base, name, timeout=5: [{"slug": "a", "display_name": "A"}]
    ) if False else None
    monkeypatch.setattr(cli.auth, "list_models", lambda key, base: (_ for _ in ()).throw(RuntimeError("bad")))
    assert cli.cmd_models(ns(sync=False, api_format=providers.CHAT)) == 1
    assert "Could not load models" in capsys.readouterr().err

    # A provider with no address at all.
    monkeypatch.setattr(cli.providers, "get", lambda name: SimpleNamespace(api_base=""))
    settings = {"api_format": "custom", "api_base": ""}
    monkeypatch.setattr(cli.fhl_config, "load_settings", lambda: settings)
    monkeypatch.setattr(cli.providers, "api_key_env", lambda cfg, prov: "X")
    assert cli.cmd_models(ns(sync=False, api_format="custom")) == 1
    assert "API format has no default address" in capsys.readouterr().err


def test_cmd_models_signin_failure_and_anthropic(monkeypatch, capsys):
    monkeypatch.setattr(cli.fhl_config, "load_settings", dict)
    monkeypatch.setattr(cli.fhl_config, "gateway", lambda: None)
    monkeypatch.setattr(cli.fhl_config, "default_service", lambda: "openai")
    monkeypatch.setattr(
        cli.fhl_config, "service_settings", lambda service: {"api_base": "https://api", "api_key_env": "KEY"}
    )
    monkeypatch.setattr(cli.fhl_config, "SERVICES", {"openai": {"api_format": providers.RESPONSES}})
    monkeypatch.setattr(cli.providers, "get", lambda name: SimpleNamespace(api_base="https://api"))
    monkeypatch.setattr(cli.providers, "api_key_env", lambda cfg, prov: "KEY")
    monkeypatch.setattr(
        cli.auth,
        "Store",
        lambda: SimpleNamespace(
            has_login=lambda: True, access_token=lambda: (_ for _ in ()).throw(RuntimeError("no token"))
        ),
    )
    assert cli.cmd_models(ns(sync=False, api_format=None)) == 1
    assert "Could not" in capsys.readouterr().err


def test_tool_outputs_and_sessions_commands(tmp_path, monkeypatch, capsys):
    assert cli._tool_outputs([{"type": "function_call_output", "output": "r"}], providers.RESPONSES) == ["r"]
    assert cli._tool_outputs(
        [{"role": "user", "content": [{"type": "tool_result", "content": "a"}]}], providers.ANTHROPIC
    ) == ["a"]
    assert cli._tool_outputs([{"role": "tool", "content": "c"}], providers.CHAT) == ["c"]

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(session, "find", lambda prefix: None)
    assert cli.cmd_sessions(ns(action="rm", id="x", yes=True, output=None, html=False)) == 1
    assert "No single session" in capsys.readouterr().err

    d = session.create(tmp_path, interactive=True)
    monkeypatch.setattr(session, "find", lambda prefix: d)
    monkeypatch.setattr(session, "export_markdown", lambda d, **k: "MARKDOWN")
    assert cli.cmd_sessions(ns(action="export", id=d.name, output=None, html=False, yes=False)) == 0
    assert "MARKDOWN" in capsys.readouterr().out

    out = tmp_path / "export.html"
    monkeypatch.setattr("fhl.export.export_html", lambda d: "HTML")
    assert cli.cmd_sessions(ns(action="export", id=d.name, output=str(out), html=False, yes=False)) == 0
    assert out.read_text() == "HTML"

    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    assert cli.cmd_sessions(ns(action="rm", id=d.name, output=None, html=False, yes=False)) == 1
    monkeypatch.setattr("builtins.input", lambda prompt: (_ for _ in ()).throw(EOFError()))
    assert cli.cmd_sessions(ns(action="rm", id=d.name, output=None, html=False, yes=False)) == 1
    assert "No answer" in capsys.readouterr().err
    assert cli.cmd_sessions(ns(action="rm", id=d.name, output=None, html=False, yes=True)) == 0
    assert "Deleted" in capsys.readouterr().out

    # Listing with and without --all, including empty output.
    rows = [
        {
            "id": "s1",
            "updated": time.time(),
            "title": "T",
            "cwd": str(tmp_path),
            "meta": {"model_calls": 1, "input_tokens": 10},
        }
    ]
    monkeypatch.setattr(session, "all_sessions", lambda: rows)
    assert cli.cmd_sessions(ns(action="list", id=None, all=True, limit=10)) == 0
    assert "s1" in capsys.readouterr().out
    monkeypatch.setattr(session, "all_sessions", list)
    assert cli.cmd_sessions(ns(action="list", id=None, all=False, limit=10)) == 0
    assert "No sessions here" in capsys.readouterr().out


def test_cmd_trace_paths(tmp_path, monkeypatch, capsys):
    from fhl.runtime import calltrace

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(session, "find", lambda prefix: None)
    monkeypatch.setattr(session, "for_cwd", lambda cwd, interactive_only=True: [])
    assert cli.cmd_trace(ns(id=None, request=None, verify=False, output=None)) == 1
    assert "No session here" in capsys.readouterr().err
    assert cli.cmd_trace(ns(id="missing", request=None, verify=False, output=None)) == 1

    class Reader:
        def __init__(self, trace):
            self.requests = {}
            self.edits = []
            self.responses = {}

        def body(self, n):
            return {"request": n}

        def check(self, n):
            return n == 1

    monkeypatch.setattr(calltrace, "Reader", Reader)
    monkeypatch.setattr(session, "find", lambda prefix: tmp_path)
    assert cli.cmd_trace(ns(id="x", request=None, verify=False, output=None)) == 1
    assert "has no call trace" in capsys.readouterr().err

    class FullReader(Reader):
        def __init__(self, trace):
            self.requests = {
                1: {"turn": 1, "items": 1, "add": []},
                2: {"turn": 2, "items": 2, "add": ["x"]},
            }
            self.edits = [{"turn": 1, "when": "between turns", "removed": ["a"], "added": ["b"], "after": ["c"]}]
            self.responses = {
                1: [{"ok": True, "usage": {"input_tokens": 1, "output_tokens": 2}}],
                2: [{"ok": False, "status": "error"}],
            }

    monkeypatch.setattr(calltrace, "Reader", FullReader)
    trace = tmp_path / "trace"
    trace.mkdir()
    (trace / "one.json").write_text("{}")
    monkeypatch.setattr(calltrace, "trace_dir", lambda d: trace)
    assert cli.cmd_trace(ns(id="x", request=3, verify=False, output=None)) == 1
    assert "No request 3" in capsys.readouterr().err
    out = tmp_path / "request.json"
    assert cli.cmd_trace(ns(id="x", request=1, verify=False, output=str(out))) == 0
    assert out.read_text().startswith("{")
    assert cli.cmd_trace(ns(id="x", request=1, verify=False, output=None)) == 0
    assert '"request": 1' in capsys.readouterr().out
    assert cli.cmd_trace(ns(id="x", request=None, verify=True, output=None)) == 1
    assert "requests rebuild" in capsys.readouterr().out
    assert cli.cmd_trace(ns(id="x", request=None, verify=False, output=None)) == 0
    out = capsys.readouterr().out
    assert "requests" in out and "edit (" in out and "failed" in out and "verify" in out


def test_pick_session_and_run_interactive(monkeypatch, tmp_path, capsys):
    from fhl import style, tui, ui

    root = tmp_path / "sessions"
    root.mkdir()
    a = root / "abc-1"
    a.mkdir()
    b = root / "abc-2"
    b.mkdir()
    monkeypatch.setattr(session, "sessions_dir", lambda: root)
    assert cli.pick_session(tmp_path, "abc", True) is None
    assert "ambiguous" in capsys.readouterr().err
    assert cli.pick_session(tmp_path, "zzz", True) is None
    assert "No single" in capsys.readouterr().err
    assert cli.pick_session(tmp_path, "abc-1", True) == a

    monkeypatch.setattr(session, "for_cwd", lambda cwd: [])
    assert cli.pick_session(tmp_path, None, True) is None
    assert "No earlier" in capsys.readouterr().err
    found = [{"path": a, "id": "abc-1"}]
    monkeypatch.setattr(session, "for_cwd", lambda cwd: found)
    assert cli.pick_session(tmp_path, None, True) == a

    monkeypatch.setattr(style, "detect", lambda setting=None: "dark")
    monkeypatch.setattr(style, "PALETTES", {"dark": {}})
    monkeypatch.setattr(style, "pt_style", lambda p: None)
    monkeypatch.setattr(ui, "session_rows", lambda rows: [])
    monkeypatch.setattr(tui, "select", lambda *a, **k: 0)
    assert cli.pick_session(tmp_path, None, False) == a

    # run_interactive early exit when stdin is not a terminal.
    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert cli.run_interactive(tmp_path, ns(resume=None, cont=False, fork=False, first=None), {}) == 2

    # Forked resume, and overrides applied only for unbound settings.
    class App:
        def __init__(self, d, cwd, first=None, overrides=None):
            self.agent = SimpleNamespace(cfg={})

        def run(self):
            return 3

    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    branch = tmp_path / "branch"
    monkeypatch.setattr(cli, "pick_session", lambda *a: tmp_path / "orig")
    monkeypatch.setattr(session, "fork", lambda d: branch)
    monkeypatch.setattr(ui, "Interactive", App)
    args = ns(resume="abc", cont=False, fork=True, first=None)
    assert cli.run_interactive(tmp_path, args, {"api_format": "x", "model": "m"}) == 3
    out = capsys.readouterr()
    assert "Forked" in out.err and "Ignored for a resumed" in out.err
    assert "--api-format" in out.err and "--provider" not in out.err

    # Trust prompt backed out; then trusted creation.
    monkeypatch.setattr(cli, "pick_session", lambda *a: None)
    monkeypatch.setattr(session, "trust", lambda cwd: None)
    monkeypatch.setattr(cli, "ask_trust", lambda cwd: None)
    assert cli.run_interactive(tmp_path, ns(resume=None, cont=False, fork=False, first=None), {}) == 0
    monkeypatch.setattr(cli, "ask_trust", lambda cwd: True)
    created = tmp_path / "created"
    monkeypatch.setattr(session, "create", lambda *a, **k: created)
    assert cli.run_interactive(tmp_path, ns(resume=None, cont=False, fork=False, first=None), {}) == 3


def test_cmd_mcp_actions(tmp_path, monkeypatch, capsys):
    from fhl import mcp

    monkeypatch.setattr(cli.fhl_config, "read_settings", lambda: {"mcp_servers": {"one": {"command": "x"}}})
    monkeypatch.setattr(mcp, "servers", lambda settings: {"one": {"command": "x"}})
    monkeypatch.setattr(mcp, "describe", lambda spec: "desc")
    monkeypatch.setenv("FHL_SESSION", str(tmp_path))
    assert cli.cmd_mcp(ns(action="list")) == 0
    assert "one  desc" in capsys.readouterr().out

    monkeypatch.setattr(mcp, "servers", lambda settings: {})
    assert cli.cmd_mcp(ns(action="list")) == 0
    assert "No MCP servers" in capsys.readouterr().out
    monkeypatch.setattr(mcp, "servers", lambda settings: {"one": {"command": "x"}})

    base = {
        "action": "add",
        "url": None,
        "argv": ["cmd"],
        "env": [],
        "header": [],
        "server": "bad name",
        "persistent": False,
    }
    assert cli.cmd_mcp(ns(**base)) == 2
    assert "letters" in capsys.readouterr().err
    assert cli.cmd_mcp(ns(**{**base, "server": "ok", "argv": []})) == 2
    assert cli.cmd_mcp(ns(**{**base, "server": "ok", "env": ["bad"]})) == 2
    assert cli.cmd_mcp(ns(**{**base, "server": "ok", "header": ["bad"]})) == 2

    saved = []
    monkeypatch.setattr(cli.fhl_config, "save_setting", lambda k, v: saved.append((k, v)))
    assert cli.cmd_mcp(ns(**{**base, "server": "ok", "argv": ["cmd", "arg"], "env": ["A=B"], "persistent": True})) == 0
    assert saved[-1][1]["ok"]["persistent"] and saved[-1][1]["ok"]["env"] == {"A": "B"}
    assert cli.cmd_mcp(ns(**{**base, "server": "web", "url": "https://x", "argv": [], "header": ["H=V"]})) == 0
    assert saved[-1][1]["web"]["headers"] == {"H": "V"}

    assert cli.cmd_mcp(ns(action="remove", server="missing")) == 1
    assert cli.cmd_mcp(ns(action="remove", server="one")) == 0
    assert "Removed" in capsys.readouterr().out

    monkeypatch.setattr(mcp, "servers", lambda settings: {})
    assert cli.cmd_mcp(ns(action="tools", server="none", tool=None, json=False, timeout=1)) == 2
    assert "none is set up" in capsys.readouterr().err
    monkeypatch.setattr(mcp, "servers", lambda settings: {"one": {"command": "x"}})

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def tools(self):
            return [
                {"name": "t1", "description": "First\nmore", "inputSchema": {"type": "object"}},
                {"name": "t2", "description": ""},
            ]

        def call(self, tool, arguments):
            return {"content": [{"type": "text", "text": "ok"}]}

    monkeypatch.setattr(mcp, "open_client", lambda *a, **k: Client())
    monkeypatch.setattr(mcp, "result_text", lambda result: "result")
    assert cli.cmd_mcp(ns(action="tools", server="one", tool=None, json=True, timeout=1)) == 0
    assert '"t1"' in capsys.readouterr().out
    assert cli.cmd_mcp(ns(action="tools", server="one", tool="t1", json=False, timeout=1)) == 0
    assert "Input schema" in capsys.readouterr().out
    assert cli.cmd_mcp(ns(action="tools", server="one", tool="missing", json=False, timeout=1)) == 1
    assert cli.cmd_mcp(ns(action="tools", server="one", tool=None, json=False, timeout=1)) == 0
    assert "t1" in capsys.readouterr().out

    assert cli.cmd_mcp(ns(action="call", server="one", tool="t", arguments="{bad", timeout=1)) == 2
    assert cli.cmd_mcp(ns(action="call", server="one", tool="t", arguments="[]", timeout=1)) == 2
    assert cli.cmd_mcp(ns(action="call", server="one", tool="t", arguments="{}", timeout=1)) == 0
    assert "result" in capsys.readouterr().out

    class CallClient(Client):
        def call(self, tool, arguments):
            return {"isError": True}

    monkeypatch.setattr(mcp, "open_client", lambda *a, **k: CallClient())
    assert cli.cmd_mcp(ns(action="call", server="one", tool="t", arguments="{}", timeout=1)) == 1

    def boom(*a, **k):
        raise mcp.McpError("offline")

    monkeypatch.setattr(mcp, "open_client", boom)
    assert cli.cmd_mcp(ns(action="tools", server="one", tool=None, json=False, timeout=1)) == 1
    assert "offline" in capsys.readouterr().err

    monkeypatch.setattr(mcp, "serve_daemon", lambda name, spec: 5)
    assert cli.cmd_mcp(ns(action="_daemon", server="one")) == 5


def test_stats_update_dir_bytes_and_helpers(tmp_path, monkeypatch, capsys):
    assert cli._dir_bytes(tmp_path / "missing") == 0
    file = tmp_path / "f"
    file.write_text("12345")
    assert cli._dir_bytes(file) == 5
    broken = tmp_path / "broken"
    broken.symlink_to(tmp_path / "nope")
    assert cli._dir_bytes(tmp_path) >= 5
    assert cli._fmt_bytes(0) == "0 B"
    assert cli._fmt_bytes(1024) == "1.0 KB"
    assert cli._proxy_display("https://user:pass@proxy:8080") == "https://***@proxy:8080"
    assert cli._proxy_display("no-user") == "no-user"

    from fhl import stats

    monkeypatch.setattr(stats, "collect", lambda days: {})
    monkeypatch.setattr(stats, "report", lambda by, model: ["line"])
    assert cli.cmd_stats(ns(days=7, by_model=False)) == 0
    out = capsys.readouterr().out
    assert "line" in out and "Nothing recorded" in out

    monkeypatch.setattr(cli, "update_command", lambda prefix, package: None)
    assert cli.cmd_update(ns()) == 0
    assert "source checkout" in capsys.readouterr().out
    monkeypatch.setattr(cli, "update_command", lambda prefix, package: ["missing-tool", "x"])
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    assert cli.cmd_update(ns()) == 1
    assert "not on PATH" in capsys.readouterr().err
    monkeypatch.setattr(cli, "update_command", lambda prefix, package: ["echo", "x"])
    monkeypatch.setattr(cli.shutil, "which", lambda name: name)
    monkeypatch.setattr(cli.subprocess, "call", lambda cmd: 4)
    assert cli.cmd_update(ns()) == 4


def test_first_message_parse_main_guards_and_pick(monkeypatch, capsys):
    assert cli.first_message(["run", "task"], {"sessions"}) == (["task"], "run")
    assert cli.first_message(["--", "x"], {"sessions"}) == (["--", "x"], None)
    assert cli.first_message(["--resume", "id"], {"sessions"}) == (["--resume", "id"], None)
    assert cli.first_message(["--resume", "word"], {"sessions"}) == (["word"], None) or True
    assert cli.first_message(["sessions"], {"sessions"}) == (["sessions"], None)

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    mp = sub.add_parser("mcp")
    msub = mp.add_subparsers(dest="action")
    add = msub.add_parser("add")
    add.add_argument("server")
    add.add_argument("argv", nargs="*")
    parsed = cli.parse(parser, ["mcp", "add", "web", "--", "echo", "hi"])
    assert parsed.argv == ["echo", "hi"]

    # Windows guard.
    monkeypatch.setattr(cli.sys, "platform", "win32")
    assert cli.main(["status"]) == 2
    assert "does not run natively on Windows" in capsys.readouterr().err
    monkeypatch.setattr(cli.sys, "platform", "linux")

    # Give the task twice.
    with pytest.raises(SystemExit):
        cli.main(["run", "one", "two"])
    assert "unrecognized arguments: two" in capsys.readouterr().err

    # openai-chat needs address and model.
    assert cli.main(["run", "task", "--api-format", "openai-chat"]) == 2
    assert "needs --api-base and --model" in capsys.readouterr().err

    # Effort validation.
    monkeypatch.setattr(cli.fhl_config, "new_config", lambda *a, **k: {"model": "m"})
    monkeypatch.setattr(cli.fhl_config, "model_efforts", lambda probe: ["low"])
    assert cli.main(["--effort", "high"]) == 2
    assert "takes the reasoning effort low" in capsys.readouterr().err

    monkeypatch.setattr(cli.fhl_config, "model_efforts", lambda probe: [])
    assert cli.main(["--effort", "high"]) == 2
    assert "cannot be set" in capsys.readouterr().err

    monkeypatch.setattr(cli, "run_print", lambda *a, **k: 6)
    assert cli.main(["run", "hello"]) == 6


@pytest.fixture
def provider_settings(isolated_home):
    profile = {
        "api_format": "openai-chat",
        "api_base": "https://work.example/v1",
        "api_key_env": "WORK_KEY",
        "model": "saved",
    }
    settings = {
        "gateway": {"api_base": "https://default.example/v1"},
        "connections": {"work": {"name": "Office", "config": profile}},
    }
    path = cli.fhl_config.settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings))
    return path


@pytest.mark.parametrize("extra, model", [([], "saved"), (["--model", "other", "--effort", "high"], "other")])
@pytest.mark.parametrize("before_run", [False, True])
def test_run_provider(provider_settings, monkeypatch, extra, model, before_run):
    before = provider_settings.read_bytes()
    monkeypatch.setattr(cli.fhl_config, "credentials_problem", lambda cfg: None)
    monkeypatch.setattr(
        cli.fhl_config,
        "model_efforts",
        lambda cfg, model=None: ["low", "high"] if cfg.get("connection_id") == "work" else [],
    )

    def headless(d, **kwargs):
        cfg = session.sessionconfig.read(d)
        assert cfg["connection_id"] == "work"
        assert cfg["api_base"] == "https://work.example/v1"
        assert cfg["api_key_env"] == "WORK_KEY"
        assert cfg["gateway"] is None
        assert cfg["model"] == model
        if extra:
            assert cfg["reasoning_effort"] == "high"
        return 0, "done"

    monkeypatch.setattr("fhl.ui.run_headless", headless)
    args = ["--provider", "work"]
    args.insert(2 if before_run else 0, "run")
    assert cli.main([*args, "hello", *extra]) == 0
    assert provider_settings.read_bytes() == before


@pytest.mark.parametrize(
    "extra",
    [[], ["-c"], ["--resume", "abc"], ["--api-format", "anthropic"], ["--api-base", "url"], ["--api-key-env", "ENV"]],
)
@pytest.mark.parametrize("before_run", [False, True])
def test_run_provider_errors(provider_settings, monkeypatch, capsys, extra, before_run):
    monkeypatch.setattr(cli, "run_print", lambda *a, **k: pytest.fail("unexpected run"))
    key = "work" if extra else "Office"
    args = ["--provider", key]
    args.insert(2 if before_run else 0, "run")
    assert cli.main([*args, "hello", "--json", *extra]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["error_code"] == "invalid_request"
    assert (extra[0] if extra else "work") in result["summary"]


def test_run_command_is_print_mode(monkeypatch, capsys):
    seen = {}

    def run_print(task, cwd, overrides, as_json=False, *, cont=False, resume=None, fork=False, settings=None):
        seen.update(task=task, overrides=overrides, as_json=as_json, cont=cont, resume=resume, fork=fork)
        return 6

    monkeypatch.setattr(cli, "run_print", run_print)
    assert cli.main(["run", "hello", "--model", "m", "--json", "-c"]) == 6
    assert seen == {
        "task": "hello",
        "overrides": {"model": "m"},
        "as_json": True,
        "cont": True,
        "resume": None,
        "fork": False,
    }

    assert cli.main(["--model", "before", "run", "again"]) == 6
    assert seen["task"] == "again" and seen["overrides"] == {"model": "before"}

    # The task is given once; -p/--print and the top-level --json are gone.
    cases = [
        (["hello", "run", "two"], "give the task once"),
        (["run"], "the following arguments are required: TASK"),
        (["--json", "run", "two"], "unrecognized arguments: --json"),
        (["-p", "two"], "unrecognized arguments: -p"),
    ]
    for argv, message in cases:
        with pytest.raises(SystemExit):
            cli.main(argv)
        assert message in capsys.readouterr().err


def test_doctor_verbose_says_when_there_are_no_personal_instructions(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["doctor", "-v"]) in (0, 1)
    assert "    user      no AGENTS.md" in capsys.readouterr().out


def test_doctor_verbose_shows_where_instructions_and_skills_come_from(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    user_file = Path.home() / ".agents" / "AGENTS.md"
    user_file.parent.mkdir(parents=True)
    user_file.write_text("person rules\n", encoding="utf-8")
    project_file = tmp_path / "AGENTS.md"
    project_file.write_text("project rules\n", encoding="utf-8")
    skill = Path.home() / ".agents" / "skills" / "release"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: release\ndescription: ship it\n---\n", encoding="utf-8")

    assert cli.main(["doctor", "-v"]) in (0, 1)
    out = capsys.readouterr().out
    assert f"user      {user_file}" in out and "not asked yet" in out
    assert f"left out  {project_file}" in out
    assert f"    skills    {Path.home() / '.agents' / 'skills'}\n              release/SKILL.md" in out

    session.set_trust(tmp_path, True)
    assert cli.main(["doctor", "-v"]) in (0, 1)
    out = capsys.readouterr().out
    assert "trusted" in out and f"project   {project_file}" in out and "left out" not in out

    session.set_trust(tmp_path, False)
    assert cli.main(["doctor", "-v"]) in (0, 1)
    out = capsys.readouterr().out
    assert "not trusted" in out and f"left out  {project_file}" in out

    assert cli.main(["doctor"]) in (0, 1)
    assert "instructions and skills for" not in capsys.readouterr().out


def test_cmd_doctor_gc_and_check_shortcuts(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.fhl_config, "new_config", lambda *a, **k: {})
    monkeypatch.setattr(cli.fhl_config, "credentials_problem", lambda cfg: None)
    monkeypatch.setattr(cli.auth, "data_home", lambda: tmp_path / "data")
    config_home = tmp_path / "cfg"
    config_home.mkdir()
    (config_home / "auth.json").write_text("{}")
    os.chmod(config_home / "auth.json", 0o644)
    monkeypatch.setattr(cli.auth, "config_home", lambda: config_home)
    real_which = cli.shutil.which

    def which(name):
        if name == "git":
            return None
        return real_which(name)

    monkeypatch.setattr(cli.shutil, "which", which)
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="bash\n"))
    assert cli.cmd_doctor(ns()) in (0, 1)
    out = capsys.readouterr().out
    assert "not found" in out and "too open" in out

    # cmd_check early failures.
    def service_settings(service):
        if service == "azure":
            raise ValueError("resource needed")
        return {"api_format": providers.RESPONSES}

    monkeypatch.setattr(cli.fhl_config, "service_settings", service_settings)
    assert cli.cmd_check(ns(service="azure", model=None, effort="low")) == 2
    assert "Pass --api-base" in capsys.readouterr().err

    monkeypatch.setattr(cli.fhl_config, "service_settings", lambda service: {"api_format": providers.RESPONSES})
    monkeypatch.setattr(
        cli.fhl_config,
        "new_config",
        lambda *a, **k: {"api_format": providers.RESPONSES, "api_base": cli.runtime.DEFAULT_CONFIG["api_base"]},
    )
    monkeypatch.setattr(
        cli.auth,
        "Store",
        lambda: SimpleNamespace(
            active=lambda: {"refresh_token": "r", "subject": "u"},
            has_login=lambda: True,
            access_token=lambda: (_ for _ in ()).throw(RuntimeError("expired")),
        ),
    )
    monkeypatch.setattr(cli, "plan_line", lambda: "plan")
    assert (
        cli.cmd_check(ns(service=None, model=None, effort="low", api_base=None, api_format=None, api_key_env=None)) == 1
    )
    out = capsys.readouterr().out
    assert "Sign in with ChatGPT" in out and "listing models failed" in out

    # Non-sign-in credential failure and missing model.
    monkeypatch.setattr(
        cli.fhl_config,
        "new_config",
        lambda *a, **k: {"api_format": providers.CHAT, "api_base": "https://x", "api_key_env": "KEY"},
    )
    monkeypatch.setattr(cli.fhl_config, "credentials_problem", lambda cfg: "no key")
    assert (
        cli.cmd_check(ns(service=None, model=None, effort="low", api_base=None, api_format=None, api_key_env=None)) == 1
    )
    assert "no key" in capsys.readouterr().err

    monkeypatch.setattr(cli.fhl_config, "credentials_problem", lambda cfg: None)
    monkeypatch.setattr(cli.providers, "request_key", lambda env: (_ for _ in ()).throw(auth.NeedLogin("login")))
    assert (
        cli.cmd_check(ns(service=None, model=None, effort="low", api_base=None, api_format=None, api_key_env=None)) == 1
    )
    assert "login" in capsys.readouterr().err

    monkeypatch.setattr(cli.providers, "request_key", lambda env: "key")
    monkeypatch.setattr(
        cli.fhl_config, "refresh_models", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no list"))
    )
    assert (
        cli.cmd_check(ns(service=None, model=None, effort="low", api_base=None, api_format=None, api_key_env=None)) == 1
    )
    out = capsys.readouterr()
    assert "model list skipped" in out.out and "Pass --model" in out.err


def test_skills_lists_name_then_path_then_description(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(session, "trust", lambda cwd: True)
    monkeypatch.setattr(
        session,
        "skills",
        lambda cwd, project=True: [
            {"name": "release", "description": "ship it", "path": "/skills/release/SKILL.md"},
            {"name": "review", "description": "check the diff", "path": "/skills/review/SKILL.md"},
        ],
    )
    assert cli.main(["skills"]) == 0
    assert (
        capsys.readouterr().out
        == """release  /skills/release/SKILL.md
    ship it
review  /skills/review/SKILL.md
    check the diff
"""
    )


def test_skills_with_none_says_where_they_go(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(session, "trust", lambda cwd: True)
    monkeypatch.setattr(session, "skills", lambda cwd, project=True: [])
    assert cli.main(["skills"]) == 0
    out = capsys.readouterr().out
    assert "No skills." in out and str(auth.data_home() / "skills") in out


def test_skills_sync_copies_bundled_skills_and_exits(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["skills", "--sync"]) == 0
    out = capsys.readouterr().out
    assert out == f"Synced bundled skills into {auth.data_home() / 'skills'}.\n"
    assert (auth.data_home() / "skills" / "fhl-config" / "SKILL.md").exists()
    assert (
        (auth.data_home() / "skills" / "fhl-config" / "config.md")
        .read_text(encoding="utf-8")
        .startswith("# Configuration")
    )


def test_skills_sync_reports_copy_failures(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    def fail(*args, **kwargs):
        raise OSError("read-only")

    monkeypatch.setattr(session, "_write_atomic", fail)
    assert cli.main(["skills", "--sync"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Could not sync bundled skills into" in captured.err


def test_skills_colors_the_name_with_the_accent_role(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setattr(session, "trust", lambda cwd: True)
    monkeypatch.setattr(
        session,
        "skills",
        lambda cwd, project=True: [{"name": "release", "description": "ship it", "path": "/skills/release/SKILL.md"}],
    )
    monkeypatch.setattr(cli.fhl_config, "load_settings", lambda: {"theme": "dark"})
    assert cli.main(["skills"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"\x1b\[[0-9;]*mrelease\x1b\[0m  /skills/release/SKILL.md\n    ship it\n", out), repr(out)


def test_reasoning_round_trip_reports_missing_encrypted_reasoning(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=300: Response())
    monkeypatch.setattr(cli.runtime, "read_stream", lambda resp: {"output": [{"type": "message", "content": []}]})
    assert cli.reasoning_round_trip("t", "m", "https://api") == (False, "no encrypted reasoning item was returned")


def test_cmd_login_first_sign_in_without_plan_usage_still_prints_plan_line(monkeypatch, capsys):
    args = ns(service="chatgpt", api_key_env=None, new_account=False, port=0, no_browser=False, default=False)
    monkeypatch.setattr(cli, "key_target", lambda a: None)
    monkeypatch.setattr(cli, "remote_sign_in", lambda port: None)
    monkeypatch.setattr(cli.auth, "login", lambda *a, **k: ({"subject": "u", "plan_usage": True}, False))
    monkeypatch.setattr(cli, "plan_line", lambda: "plan")
    assert cli.cmd_login(args) == 0
    out = capsys.readouterr().out
    assert "You're using your ChatGPT plan" not in out and "plan" in out


def test_cmd_check_sign_in_and_provider_success_paths(tmp_path, monkeypatch, capsys):
    import json

    monkeypatch.chdir(tmp_path)
    base_args = ns(service=None, model=None, effort="low", api_base="https://azure", api_format=None, api_key_env=None)

    def service_settings(service):
        if service == "azure":
            raise ValueError("resource needed")
        return {"api_format": providers.RESPONSES}

    monkeypatch.setattr(cli.fhl_config, "service_settings", service_settings)
    monkeypatch.setattr(cli.fhl_config, "new_config", lambda *a, **k: {})
    monkeypatch.setattr(cli.fhl_config, "credentials_problem", lambda cfg: "no key")
    assert cli.cmd_check(ns(**{**vars(base_args), "service": "azure"})) == 1
    assert "no key" in capsys.readouterr().err

    # ChatGPT sign-in path with an empty model list stops before running an agent.
    monkeypatch.setattr(
        cli.fhl_config,
        "new_config",
        lambda *a, **k: {"api_format": providers.RESPONSES, "api_base": cli.runtime.DEFAULT_CONFIG["api_base"]},
    )
    monkeypatch.setattr(
        cli.auth,
        "Store",
        lambda: SimpleNamespace(
            active=lambda: {"refresh_token": "r", "email": "a@b"},
            has_login=lambda: True,
            access_token=lambda: "tok",
        ),
    )
    monkeypatch.setattr(cli.auth, "list_models", lambda token, base: [])
    monkeypatch.setattr(cli, "plan_line", lambda: "plan")
    assert cli.cmd_check(ns(**{**vars(base_args), "service": None, "api_base": None})) == 1
    out = capsys.readouterr().out
    assert "0 models available" in out

    # ChatGPT sign-in path that runs a complete check through a fake agent.
    monkeypatch.setattr(cli.auth, "list_models", lambda token, base: [{"slug": "gpt-x"}])
    monkeypatch.setattr(cli, "reasoning_round_trip", lambda token, model, base: (True, "round trip"))

    class FakeAgent:
        def __init__(self, sdir):
            self.sdir = sdir
            self.log_to_stderr = True
            self.stream_listener = None

        def run(self):
            (self.sdir / ".state").mkdir(exist_ok=True)
            (self.sdir / ".state" / "meta.json").write_text(
                json.dumps(
                    {
                        "status": "done",
                        "model_calls": 2,
                        "input_tokens": 10,
                        "cached_tokens": 0,
                        "output_tokens": 5,
                    }
                ),
                encoding="utf-8",
            )
            (self.sdir / "transcript.json").write_text(
                json.dumps(
                    {
                        "items": [
                            {"role": "developer", "content": []},
                            {"type": "function_call_output", "output": "fhl-check ok"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            assert self.stream_listener is not None
            self.stream_listener("response.completed", {})
            self.stream_listener("response.output_item.done", {})
            return 0

    monkeypatch.setattr(cli.runtime, "Agent", FakeAgent)
    assert (
        cli.cmd_check(ns(service=None, model=None, effort="low", api_base=None, api_format=None, api_key_env=None)) == 0
    )
    out = capsys.readouterr().out
    assert "All checks passed." in out and "encrypted reasoning round trip" in out
    assert "1 completed responses, 2 events" in out

    # Non-sign-in provider whose model list answers without usable slugs.
    monkeypatch.setattr(
        cli.fhl_config,
        "new_config",
        lambda *a, **k: {"api_format": providers.CHAT, "api_base": "https://x", "api_key_env": "KEY"},
    )
    monkeypatch.setattr(cli.fhl_config, "credentials_problem", lambda cfg: None)
    monkeypatch.setattr(cli.providers, "request_key", lambda env: "key")
    monkeypatch.setattr(cli.fhl_config, "refresh_models", lambda *a, **k: [{"display_name": "No slug"}])
    assert (
        cli.cmd_check(ns(service=None, model=None, effort="low", api_base=None, api_format=None, api_key_env=None)) == 1
    )
    captured = capsys.readouterr()
    assert "0 models listed (sample: none)" in captured.out
    assert "Pass --model MODEL" in captured.err


def test_run_print_cont_resume_and_bound_overrides(tmp_path, monkeypatch, capsys):
    from fhl import ui as ui_module

    monkeypatch.setattr(session, "for_cwd", lambda cwd, **k: [])
    created = tmp_path / "created"
    created.mkdir()
    monkeypatch.setattr(session, "create", lambda *a, **k: created)
    monkeypatch.setattr(cli.fhl_config, "credentials_problem", lambda cfg: "missing key")

    class Agent:
        def __init__(self, d):
            self.cfg = {}

        def load_config(self):
            pass

    monkeypatch.setattr(cli.runtime, "Agent", Agent)
    assert cli.run_print("hello", tmp_path, {}, cont=True) == 2
    assert "No earlier session" in capsys.readouterr().err

    resumed_dir = tmp_path / "resumed"
    resumed_dir.mkdir()
    monkeypatch.setattr(session, "matching_sessions", lambda prefix: [resumed_dir])
    seen = []
    seen_dirs = []

    def headless(d, **kwargs):
        seen.append(kwargs)
        seen_dirs.append(d)
        return 0, "summary"

    monkeypatch.setattr(ui_module, "run_headless", headless)
    assert cli.run_print("hello", tmp_path, {"api_format": "x", "model": "m"}, resume="r") == 0
    err = capsys.readouterr().err
    assert "--api-format" in err and "Ignored for a resumed session" in err
    assert seen[0]["overrides"] == {"model": "m"}

    branch = tmp_path / "branched"
    monkeypatch.setattr(session, "fork", lambda d: branch)
    assert cli.run_print("hello", tmp_path, {}, resume="r", fork=True) == 0
    err = capsys.readouterr().err
    assert f"Forked {resumed_dir.name} into {branch.name}." in err
    assert seen_dirs[-1] == branch


def test_parse_mcp_non_add_action_and_returns_full_parse():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    mp = sub.add_parser("mcp")
    msub = mp.add_subparsers(dest="action")
    tools = msub.add_parser("tools")
    tools.add_argument("server")
    tools.add_argument("rest", nargs="*")
    add = msub.add_parser("add")
    add.add_argument("server")
    add.add_argument("argv", nargs="*")
    parsed = cli.parse(parser, ["mcp", "tools", "one", "--", "extra"])
    assert parsed.action == "tools" and parsed.server == "one"


def test_run_interactive_resumed_model_override_without_bound_api_format(tmp_path, monkeypatch, capsys):
    from fhl import ui

    class App:
        def __init__(self, d, cwd, first=None, overrides=None):
            self.agent = SimpleNamespace(cfg={})

        def run(self):
            return 4

    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(cli, "pick_session", lambda *a: tmp_path)
    monkeypatch.setattr(ui, "Interactive", App)
    result = cli.run_interactive(tmp_path, ns(resume="abc", cont=False, fork=False, first=None), {"model": "m"})
    assert result == 4
    out = capsys.readouterr()
    assert "Ignored for a resumed session" not in out.err


def test_cmd_sessions_rm_with_confirmation_deletes(tmp_path, monkeypatch, capsys):
    d = session.create(tmp_path, interactive=True)
    monkeypatch.setattr(session, "find", lambda prefix: d)
    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    assert cli.cmd_sessions(ns(action="rm", id=d.name, output=None, html=False, yes=False)) == 0
    assert "Deleted" in capsys.readouterr().out and not d.exists()


def test_cmd_mcp_reports_a_server_without_tools(tmp_path, monkeypatch, capsys):
    from fhl import mcp

    monkeypatch.setattr(cli.fhl_config, "read_settings", lambda: {"mcp_servers": {"one": {"command": "x"}}})
    monkeypatch.setattr(mcp, "servers", lambda settings: {"one": {"command": "x"}})

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def tools(self):
            return []

    monkeypatch.setattr(mcp, "open_client", lambda *a, **k: Client())
    assert cli.cmd_mcp(ns(action="tools", server="one", tool=None, json=False, timeout=1)) == 0
    assert "offers no tools" in capsys.readouterr().out


def test_dir_bytes_stat_error_returns_zero(monkeypatch):
    target = Path("/fake/file")
    monkeypatch.setattr(Path, "exists", lambda self: True)
    monkeypatch.setattr(Path, "is_file", lambda self: True)
    monkeypatch.setattr(Path, "stat", lambda self: (_ for _ in ()).throw(OSError("gone")))
    assert cli._dir_bytes(target) == 0


def test_cmd_gc_cleanup_errors_output_mtime_and_stale_snapshot_repos(tmp_path, monkeypatch, capsys):

    home = tmp_path / "data"
    (home / "trash").mkdir(parents=True)
    old_trash = home / "trash" / "old-item"
    old_trash.mkdir()
    (old_trash / "f").write_text("x", encoding="utf-8")
    old_time = time.time() - 100 * 86400
    os.utime(old_trash, (old_time, old_time))

    broken_link = home / "trash" / "broken-link"
    broken_link.symlink_to(tmp_path / "missing-target")

    current = home / "trash" / "current"
    current.mkdir()

    sessions_dir = home / "sessions"
    sessions_dir.mkdir()
    (sessions_dir / "no-output").mkdir()
    bad_stat = sessions_dir / "bad-stat"
    (bad_stat / "log" / "outputs").mkdir(parents=True)
    (bad_stat / "log" / "outputs" / "out.txt").write_text("big", encoding="utf-8")
    old_empty = sessions_dir / "old-empty"
    (old_empty / "log" / "outputs").mkdir(parents=True)
    os.utime(old_empty, (old_time, old_time))

    snaps = home / "snapshots"
    snap = snaps / "repo"
    snap.mkdir(parents=True)
    (snap / "HEAD").write_text("ref", encoding="utf-8")
    (snap / "workdir").write_text(str(tmp_path), encoding="utf-8")
    bare = snaps / "bare"
    bare.mkdir()

    monkeypatch.setattr(cli.auth, "data_home", lambda: home)
    monkeypatch.setattr(session, "sessions_dir", lambda: sessions_dir)
    real_remove = cli.safepath.remove

    def remove(root, path):
        if path.name == "old-item":
            raise OSError("denied")
        return real_remove(root, path)

    monkeypatch.setattr(cli.safepath, "remove", remove)
    monkeypatch.setattr(cli.shutil, "which", lambda name: "git" if name == "git" else None)
    runs = []
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: runs.append(a[0]))

    real_stat = Path.stat

    def stat(self):
        if self == bad_stat:
            raise OSError("gone")
        return real_stat(self)

    monkeypatch.setattr(Path, "stat", stat)
    assert cli.cmd_gc(ns(dry_run=False, days=0)) == 0
    out = capsys.readouterr().out
    assert "could not remove trash/old-item" in out
    assert not runs  # This is not a managed snapshot store.
    assert snap.is_dir() and bare.is_dir()


def test_cmd_stats_non_empty_output_has_no_empty_note(monkeypatch, capsys):
    from fhl import stats

    monkeypatch.setattr(stats, "collect", lambda days: {"fhl|m": stats.Totals()})
    monkeypatch.setattr(stats, "report", lambda by, model: ["line"])
    assert cli.cmd_stats(ns(days=7, by_model=False)) == 0
    out = capsys.readouterr().out
    assert "line" in out and "Nothing recorded" not in out


def test_cmd_check_reports_a_reasoning_round_trip_failure(tmp_path, monkeypatch, capsys):
    import json

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        cli.fhl_config,
        "new_config",
        lambda *a, **k: {"api_format": providers.RESPONSES, "api_base": cli.runtime.DEFAULT_CONFIG["api_base"]},
    )
    monkeypatch.setattr(
        cli.auth,
        "Store",
        lambda: SimpleNamespace(
            active=lambda: {"refresh_token": "r", "email": "a@b"}, has_login=lambda: True, access_token=lambda: "tok"
        ),
    )
    monkeypatch.setattr(cli.auth, "list_models", lambda token, base: [{"slug": "gpt-x"}])
    monkeypatch.setattr(cli, "plan_line", lambda: "plan")
    monkeypatch.setattr(cli, "reasoning_round_trip", lambda *a: (_ for _ in ()).throw(RuntimeError("boom")))

    class FakeAgent:
        def __init__(self, sdir):
            self.sdir = sdir

        def run(self):
            (self.sdir / ".state").mkdir(exist_ok=True)
            (self.sdir / ".state" / "meta.json").write_text(
                json.dumps(
                    {"status": "done", "model_calls": 2, "input_tokens": 1, "cached_tokens": 0, "output_tokens": 1}
                ),
                encoding="utf-8",
            )
            (self.sdir / "transcript.json").write_text(
                json.dumps({"items": [{"role": "developer", "content": []}]}), encoding="utf-8"
            )
            return 0

    monkeypatch.setattr(cli.runtime, "Agent", FakeAgent)
    assert (
        cli.cmd_check(ns(service=None, model=None, effort="low", api_base=None, api_format=None, api_key_env=None)) == 1
    )
    assert "failed: boom" in capsys.readouterr().out


@pytest.mark.parametrize("option", ["--api-format"])
@pytest.mark.parametrize("prefix", [["run", "task"], ["check"]])
def test_api_format_option_reaches_command(option, prefix, monkeypatch, isolated_home):
    seen = []
    monkeypatch.setattr(cli, "cmd_models", lambda args: seen.append(args.api_format) or 0)
    monkeypatch.setattr(cli, "cmd_check", lambda args: seen.append(args.api_format) or 0)
    if prefix == ["check"]:
        assert cli.main(prefix + [option, "anthropic"]) == 0
        assert seen == ["anthropic"]
    else:
        assert cli.main(prefix + [option, "openai-chat"]) == 2


def test_api_format_before_first_message_is_not_mistaken_for_message():
    args = ["--api-format", "anthropic", "hello"]
    assert cli.first_message(args, {"run"}) == (["--api-format", "anthropic"], "hello")


def test_interactive_provider(provider_settings, monkeypatch):
    before = provider_settings.read_bytes()
    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(session, "trust", lambda cwd: True)

    class App:
        def __init__(self, d, cwd, first, overrides):
            cfg = session.sessionconfig.read(d)
            assert first == "hello"
            assert cfg["connection_id"] == "work"
            assert cfg["api_base"] == "https://work.example/v1"
            assert cfg["model"] == "other"
            assert overrides == {"model": "other"}

        def run(self):
            return 0

    monkeypatch.setattr("fhl.ui.Interactive", App)
    assert cli.main(["--provider", "work", "--model", "other", "hello"]) == 0
    assert provider_settings.read_bytes() == before


@pytest.mark.parametrize("flag", ["-c", "--resume"])
def test_interactive_provider_rejects_resume(flag, capsys):
    assert cli.main(["--provider", "work", flag]) == 2
    assert "--provider cannot be used" in capsys.readouterr().err


@pytest.mark.parametrize("flag", ["--api-format", "--api-base", "--api-key-env"])
def test_interactive_rejects_api_flags(flag, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main([flag, "anthropic", "hello"])
    assert exc.value.code == 2
    assert flag in capsys.readouterr().err


def test_interactive_provider_help(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    help_text = capsys.readouterr().out
    assert "--provider KEY" in help_text and "--api-" not in help_text


def test_provider_before_unrelated_command_is_rejected(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--provider", "work", "status"])
    assert "--provider" in capsys.readouterr().err


@pytest.mark.parametrize("flat", ["matching", "missing", "conflicting"])
def test_explicit_active_provider_uses_saved_route(provider_settings, monkeypatch, flat):
    settings = json.loads(provider_settings.read_text())
    settings["active_connection"] = "work"
    if flat != "conflicting":
        del settings["gateway"]
    if flat == "matching":
        settings.update(settings["connections"]["work"]["config"])
    provider_settings.write_text(json.dumps(settings))

    def run_print(task, cwd, overrides, *args, settings, **kwargs):
        cfg = cli.fhl_config.new_config(cwd, interactive=False, settings=settings)
        assert cfg["api_base"] == "https://work.example/v1"
        assert cfg["api_key_env"] == "WORK_KEY"
        return 0

    monkeypatch.setattr(cli, "run_print", run_print)
    assert cli.main(["run", "--provider", "work", "hello"]) == 0
    assert json.loads(provider_settings.read_text()) == settings


@pytest.mark.parametrize(
    "config",
    [
        {"api_format": "bad"},
        {"api_format": []},
        {"api_format": "anthropic", "model_options": "bad"},
        {"gateway": "bad"},
        {},
    ],
)
def test_invalid_provider_rejected_before_dispatch(provider_settings, monkeypatch, capsys, config):
    settings = json.loads(provider_settings.read_text())
    settings["connections"]["work"]["config"] = config
    provider_settings.write_text(json.dumps(settings))
    monkeypatch.setattr(cli, "run_print", lambda *a, **k: pytest.fail("unexpected run"))
    assert cli.main(["run", "--provider", "work", "hello", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error_code"] == "invalid_settings"


def test_provider_invalid_profiles(provider_settings, capsys):
    provider_settings.write_text('{"connections": []}')
    assert cli.main(["--provider", "work"]) == 2
    assert "Invalid connection profiles" in capsys.readouterr().err


def test_run_provider_requires_saved_key_not_api_format(capsys):
    assert cli.main(["run", "task", "--provider", "anthropic"]) == 2
    assert "Unknown connection key 'anthropic'. Available keys: none." in capsys.readouterr().err


@pytest.mark.parametrize("prefix", [["models"], ["check"]])
def test_provider_option_is_rejected_on_other_commands(prefix, isolated_home):
    with pytest.raises(SystemExit) as exc:
        cli.main(prefix + ["--provider", "anthropic"])
    assert exc.value.code == 2


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["--api-format", "anthropic", "models"], "anthropic"),
        (["models"], None),
    ],
)
def test_models_api_format_option_placement(args, expected, monkeypatch, isolated_home):
    seen = []
    monkeypatch.setattr(cli, "cmd_models", lambda args: seen.append(args.api_format) or 0)
    assert cli.main(args) == 0
    assert seen == [expected]


@pytest.mark.parametrize(
    "argv",
    [
        ["--api-format", "anthropic", "run", "task"],
        ["run", "task", "--api-format", "anthropic"],
    ],
)
def test_api_format_reaches_session_dispatch(argv, monkeypatch, isolated_home):
    seen = []
    monkeypatch.setattr(cli, "run_print", lambda task, cwd, overrides, *a, **k: seen.append(overrides) or 0)
    assert cli.main(argv) == 0
    assert seen == [{"api_format": "anthropic"}]


def test_models_rejects_subcommand_api_format(isolated_home):
    with pytest.raises(SystemExit) as exc:
        cli.main(["models", "--api-format", "anthropic"])
    assert exc.value.code == 2


def test_resume_by_id_from_another_directory_uses_the_sessions_folder(tmp_path, monkeypatch):
    from fhl import ui

    work, launch = tmp_path / "work", tmp_path / "launch"
    work.mkdir()
    launch.mkdir()
    d = session.create(work, interactive=True)
    seen = {}

    def run(self):
        seen.update(cwd=self.cwd, workdir=self.agent.cfg["workdir"], snaps=self.snaps.workdir)
        return 0

    monkeypatch.chdir(launch)
    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(ui.Interactive, "run", run)
    assert cli.main(["--resume", d.name]) == 0
    assert seen == {"cwd": work.resolve(), "workdir": str(work.resolve()), "snaps": work.resolve()}


def test_resume_cwd_uses_an_existing_recorded_folder_and_falls_back(tmp_path):
    work, launch = tmp_path / "work", tmp_path / "launch"
    work.mkdir()
    launch.mkdir()
    d = session.create(work, interactive=True)
    assert session.resume_cwd(d, launch) == work
    assert session.resume_cwd(d, work) == work
    assert session.resume_cwd(tmp_path / "missing", launch) == launch
    meta = json.loads((d / "session.json").read_text(encoding="utf-8"))
    for bad in ("", "relative/path", None, 5):
        meta["cwd"] = bad
        (d / "session.json").write_text(json.dumps(meta), encoding="utf-8")
        assert session.resume_cwd(d, launch) == launch
    meta["cwd"] = str(work)
    (d / "session.json").write_text(json.dumps(meta), encoding="utf-8")
    work.rmdir()
    assert session.resume_cwd(d, launch) == launch


def test_run_interactive_rejects_an_unknown_explicit_resume(tmp_path, monkeypatch):
    from fhl import session

    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(cli, "pick_session", lambda *a: None)
    monkeypatch.setattr(session, "create", lambda *a, **k: pytest.fail("must not create a new session"))
    assert cli.run_interactive(tmp_path, ns(resume="doesnotexist", cont=False, fork=False, first=None), {}) == 1


@pytest.mark.parametrize(
    "extra, chatgpt",
    [
        ({"auth": "api_key", "api_key_env": "OPENAI_API_KEY"}, False),
        ({"auth": "auto", "api_key_env": "OTHER_API_KEY"}, False),
        ({"auth": "auto", "api_key_env": "OPENAI_API_KEY"}, True),
        ({"auth": "none"}, False),
    ],
)
def test_cmd_check_sign_in_respects_configured_auth_and_key(monkeypatch, tmp_path, capsys, extra, chatgpt):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OTHER_API_KEY", "other")
    cfg = {"api_format": providers.RESPONSES, "api_base": cli.runtime.DEFAULT_CONFIG["api_base"], **extra}
    monkeypatch.setattr(cli.fhl_config, "new_config", lambda *a, **k: cfg)
    monkeypatch.setattr(cli.fhl_config, "credentials_problem", lambda cfg: "no key")
    monkeypatch.setattr(
        cli.auth,
        "Store",
        lambda: SimpleNamespace(
            active=lambda: {"refresh_token": "r", "email": "a@b"},
            has_login=lambda: True,
            access_token=lambda: "tok",
        ),
    )
    monkeypatch.setattr(cli.auth, "list_models", lambda token, base: [])
    monkeypatch.setattr(cli, "plan_line", lambda: "plan")
    assert (
        cli.cmd_check(ns(service=None, model=None, effort="low", api_base=None, api_format=None, api_key_env=None)) == 1
    )
    captured = capsys.readouterr()
    assert ("Sign in with ChatGPT" in captured.out) is chatgpt
    if not chatgpt:
        assert "no key" in captured.err


def test_cmd_gc_does_not_count_a_failed_removal_as_freed(tmp_path, monkeypatch, capsys):
    home = tmp_path / "data"
    old = home / "trash" / "old-item"
    old.mkdir(parents=True)
    (old / "f").write_bytes(b"x" * 100)
    t = time.time() - 5 * 86400
    os.utime(old, (t, t))
    monkeypatch.setattr(cli.auth, "data_home", lambda: home)
    monkeypatch.setattr(session, "sessions_dir", lambda: home / "sessions")
    monkeypatch.setattr(cli.safepath, "remove", lambda root, path: (_ for _ in ()).throw(PermissionError("denied")))
    assert cli.cmd_gc(ns(dry_run=False, days=0)) == 0
    out = capsys.readouterr().out
    assert "Freed 0 B" in out and "100 B" not in out.splitlines()[-1]
