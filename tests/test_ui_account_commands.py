"""Interactive provider switching, sign-in and credential removal commands."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from fhl import cli, connections, ui
from fhl import config as fhl_config
from fhl.runtime import auth, providers


def make_ui(tmp_path, monkeypatch):
    obj: Any = object.__new__(ui.Interactive)
    calls = []
    obj.cwd = tmp_path
    obj.dir = tmp_path / "session"
    obj.dir.mkdir()
    (obj.dir / "session_config.json").write_text(json.dumps({}), encoding="utf-8")
    obj.overrides = {}
    obj.renderer = SimpleNamespace(server="", info=lambda *a, **k: None)
    obj.c = SimpleNamespace(print=lambda *a, **k: None, width=80)
    obj.prompt = None
    obj.busy = False
    obj.agent = SimpleNamespace(
        cfg={"api_format": providers.RESPONSES, "model": "old", "api_base": "https://old"},
        meta={},
        items=[],
        provider=SimpleNamespace(name=providers.RESPONSES),
    )
    obj.agent.switch_api = lambda *a, **k: calls.append(("switch", a, k))
    obj.say = lambda text, style_="": calls.append(("say", text, style_))
    obj.select = lambda *a, **k: 0
    obj.ask = lambda *a, **k: "answer"
    obj.secret = lambda *a, **k: "secret-key"
    obj.wait = lambda label, work: (True, work())
    obj._wait_snapshot = lambda: None
    obj.open = lambda d: calls.append(("open", d))
    obj.permissions = lambda: {"project_instructions": True}
    obj.login_key = lambda service, default=False: calls.append(("login-key", service, default))
    obj.login_chatgpt = lambda: calls.append(("login-chatgpt",))
    obj.adopt_credentials = lambda: calls.append(("adopt",)) or True
    obj.snaps = SimpleNamespace(disabled=None, entries=list)
    obj.snap_lock = __import__("threading").RLock()
    obj.credentials = list
    return obj, calls


def test_set_session_config_migrates_a_legacy_session(tmp_path, monkeypatch):
    obj, _ = make_ui(tmp_path, monkeypatch)
    (obj.dir / "session_config.json").unlink()
    (obj.dir / "config.json").write_text(json.dumps({"model": "old", "keep": 1}), encoding="utf-8")

    ui.Interactive.set_session_config(obj, "model", "new")

    saved = json.loads((obj.dir / "session_config.json").read_text())
    assert saved == {"model": "new", "keep": 1}
    assert obj.agent.cfg["model"] == "new"


def test_ui_choose_provider_paths(tmp_path, monkeypatch):
    obj, calls = make_ui(tmp_path, monkeypatch)
    items = [
        {
            "id": "one",
            "name": "One",
            "config": {"api_format": providers.RESPONSES, "model": "m", "api_base": "https://a"},
        },
        {"id": "two", "name": "Two", "config": {"api_format": providers.CHAT, "model": "n", "api_base": "https://b"}},
    ]
    monkeypatch.setattr(
        connections,
        "overview",
        lambda: {"active": "one", "items": items},
    )
    monkeypatch.setattr(fhl_config, "DEFAULT_MODELS", {providers.CHAT: "default"})
    monkeypatch.setattr(providers, "get", lambda name: SimpleNamespace(api_base="https://default"))

    monkeypatch.setattr(connections, "overview", lambda: {"active": "one", "items": []})
    obj.choose_provider("missing")
    assert any("No saved connections" in c[1] for c in calls if c[0] == "say")

    monkeypatch.setattr(connections, "overview", lambda: {"active": "one", "items": items})
    obj.choose_provider("missing")
    assert any("No connection named" in c[1] for c in calls if c[0] == "say")
    duplicate = items + [{"id": "two-b", "name": "Two", "config": {"api_format": providers.CHAT}}]
    monkeypatch.setattr(connections, "overview", lambda: {"active": "one", "items": duplicate})
    obj.choose_provider("Two")
    assert any("More than one connection" in c[1] for c in calls if c[0] == "say")

    # Picker cancel.
    obj.select = lambda *a, **k: None
    obj.choose_provider("")
    # Mutation failure.
    monkeypatch.setattr(connections, "overview", lambda: {"active": "one", "items": items})
    monkeypatch.setattr(
        connections,
        "mutate",
        lambda request: (_ for _ in ()).throw(connections.ConnectionRequestError("cannot activate")),
    )
    obj.choose_provider("one")
    assert any("cannot activate" in c[1] for c in calls if c[0] == "say")

    # Successful switch to another provider, including transcript conversion.
    monkeypatch.setattr(connections, "mutate", lambda request: calls.append(("mutate", request)) or {"ok": True})
    monkeypatch.setattr(
        fhl_config,
        "new_config",
        lambda cwd, interactive=True: {
            "api_format": providers.CHAT,
            "model": "new",
            "api_base": "https://new",
            "connection_id": "two",
        },
    )
    monkeypatch.setattr(fhl_config, "CONNECTION_SETTINGS", ["api_format", "api_base", "model"])
    obj.agent.items = [{"role": "user"}]
    monkeypatch.setattr(connections, "credential", lambda cfg: {"ready": False})
    obj.choose_provider("two")
    assert any(c[0] == "switch" for c in calls)
    assert any("No credentials" in c[1] for c in calls if c[0] == "say")
    saved = json.loads((obj.dir / "session_config.json").read_text())
    assert saved["connection_id"] == "two" and saved["api_format"] == providers.CHAT
    assert obj.agent.cfg["api_format"] == providers.CHAT

    # switch_api rejection is reported and does not rewrite credentials.
    calls.clear()
    monkeypatch.setattr(
        fhl_config, "new_config", lambda cwd, interactive=True: {"api_format": providers.CHAT, "model": "new"}
    )
    obj.agent.switch_api = lambda *a, **k: (_ for _ in ()).throw(ValueError("cannot convert"))
    obj.choose_provider("two")
    assert any("cannot convert" in c[1] for c in calls if c[0] == "say")


def test_ui_login_flow_and_chatgpt(tmp_path, monkeypatch):
    obj, calls = make_ui(tmp_path, monkeypatch)
    monkeypatch.setattr(fhl_config, "credentials_problem", lambda cfg: "need credentials")
    monkeypatch.setattr(
        cli,
        "KEY_SERVICES",
        {
            "opencode-go": ("OpenCode Go", providers.CHAT, "OPENCODE_API_KEY"),
            "opencode-zen": ("OpenCode Zen", providers.CHAT, "OPENCODE_ZEN_API_KEY"),
            "openai": ("OpenAI", providers.RESPONSES, "OPENAI_API_KEY"),
        },
    )
    monkeypatch.setattr(fhl_config, "SERVICES", {"openai": {"model": "m", "api_format": providers.RESPONSES}})
    monkeypatch.setattr(fhl_config, "DEFAULT_MODELS", {providers.RESPONSES: "default"})

    obj.select = lambda *a, **k: None
    assert obj.login() is False
    obj.select = lambda *a, **k: 2
    assert obj.login() is True
    assert any(c[0] == "login-key" and c[1] == "openai" for c in calls)

    obj.select = lambda *a, **k: 3
    monkeypatch.setattr(auth, "Store", lambda: SimpleNamespace(has_login=lambda: True))
    monkeypatch.setattr(fhl_config, "set_default_api_format", lambda p: calls.append(("default", p)))
    assert obj.login() is True
    assert any(c[0] == "login-chatgpt" for c in calls)

    obj.select = lambda *a, **k: 4
    assert obj.login() is False
    assert any("A gateway" in c[1] for c in calls if c[0] == "say")

    # login_chatgpt: notify, success, plan warning, first sign-in and failure/stop.
    obj.login_chatgpt = ui.Interactive.login_chatgpt.__get__(obj, type(obj))
    copied = []
    obj.prompt = SimpleNamespace(app=SimpleNamespace(output=object()))
    monkeypatch.setattr(ui.tui, "copy_to_clipboard", lambda url, output: copied.append(url))
    monkeypatch.setattr(cli, "remote_sign_in", lambda: "remote hint")

    def fake_login(store, notify, open_browser):
        notify("Open the link:\nhttps://example.com/login")
        return {"subject": "u", "email": "a@b", "plan_usage": True}, True

    monkeypatch.setattr(auth, "login", fake_login)
    obj.login_chatgpt()
    assert copied == ["https://example.com/login"]
    assert any("remote hint" in c[1] for c in calls if c[0] == "say")
    assert any("Signed in with ChatGPT" in c[1] for c in calls if c[0] == "say")

    monkeypatch.setattr(auth, "login", lambda *a, **k: (_ for _ in ()).throw(auth.AuthError("bad")))
    obj.login_chatgpt()
    assert any("Sign-in failed" in c[1] for c in calls if c[0] == "say")

    obj.wait = lambda label, work: (False, None)
    monkeypatch.setattr(auth, "login", fake_login)
    obj.login_chatgpt()
    assert any("Stopped waiting" in c[1] for c in calls if c[0] == "say")

    obj.wait = lambda label, work: (True, work())
    monkeypatch.setattr(auth, "login", lambda *a, **k: ({"subject": "u", "plan_usage": False}, False))
    obj.login_chatgpt()
    assert any("Plan usage was not granted" in c[1] for c in calls if c[0] == "say")


def test_ui_ask_places_login_key_and_logout(tmp_path, monkeypatch):
    obj, calls = make_ui(tmp_path, monkeypatch)
    obj.login_key = ui.Interactive.login_key.__get__(obj, type(obj))
    monkeypatch.setattr(
        cli,
        "KEY_SERVICES",
        {"openai": ("OpenAI", providers.RESPONSES, "OPENAI_API_KEY")},
    )
    monkeypatch.setattr(fhl_config, "service_places", lambda service: {"region": "us-east-1"})
    monkeypatch.setattr(fhl_config, "place_problem", lambda place, value: "bad region" if value == "bad" else None)
    obj.ask = lambda *a, **k: "good"
    assert obj.ask_places("openai", "OpenAI") == {"region": "good"}
    obj.ask = lambda *a, **k: None
    assert obj.ask_places("openai", "OpenAI") is None
    obj.ask = lambda *a, **k: "bad"
    assert obj.ask_places("openai", "OpenAI") is None

    obj.ask = lambda *a, **k: "good"
    obj.ask_places = lambda service, label: None
    obj.login_key("openai")
    assert not any(c[0] == "save-key" for c in calls)

    obj.ask_places = lambda service, label: {"region": "good"}
    monkeypatch.setattr(fhl_config, "SERVICES", {"openai": {}})
    monkeypatch.setattr(fhl_config, "shared_key", lambda service: ("Anthropic", "ANTHROPIC_API_KEY", "shared"))
    obj.select = lambda *a, **k: None
    obj.login_key("openai")
    obj.select = lambda *a, **k: 0
    saved = []
    monkeypatch.setattr(cli, "save_key", lambda *a, **k: (saved.append((a, k)) or ["saved"], False))
    monkeypatch.setattr(auth, "Store", lambda: SimpleNamespace(path=Path("/tmp/auth.json")))
    monkeypatch.setenv("OPENAI_API_KEY", "env")
    obj.login_key("openai")
    assert saved and any("comes first" in c[1] for c in calls if c[0] == "say")

    # Deployment name and cancelled deployment.
    monkeypatch.setattr(fhl_config, "SERVICES", {"openai": {"deployment": True, "model": "m"}})
    monkeypatch.setattr(fhl_config, "shared_key", lambda service: None)
    obj.ask = lambda *a, **k: "  "
    obj.login_key("openai")
    obj.ask = lambda *a, **k: "dep"
    obj.secret = lambda *a, **k: None
    obj.login_key("openai")
    assert any("No key given" in c[1] for c in calls if c[0] == "say")

    # other_default prompt and setting the new default.
    obj.secret = lambda *a, **k: "key"
    obj.select = lambda *a, **k: 0
    monkeypatch.setattr(cli, "save_key", lambda *a, **k: (["saved"], True))
    monkeypatch.setattr(fhl_config, "service_settings", lambda *a: {})
    monkeypatch.setattr(fhl_config, "set_default_api_format", lambda provider, settings: ["model"])
    monkeypatch.setattr(fhl_config, "settings_path", lambda: Path("/tmp/config.json"))
    obj.login_key("openai")
    assert any("removed the previous connection" in c[1] for c in calls if c[0] == "say")

    # logout: nothing to remove, selection, revocation outcomes and key removal.
    class Store:
        active_value = None
        keys: ClassVar[dict] = {}
        removed: ClassVar[list] = []

        def active(self):
            return self.active_value

        def api_keys(self):
            return dict(self.keys)

        def set_api_key(self, name, value):
            self.removed.append((name, value))

    monkeypatch.setattr(auth, "Store", Store)
    monkeypatch.setattr(fhl_config, "credentials_problem", lambda cfg: None)
    obj.credentials = list
    obj.logout()
    assert any("Nothing to remove" in c[1] for c in calls if c[0] == "say")
    obj.credentials = lambda: ["OPENAI_API_KEY"]
    obj.logout()

    Store.active_value = {"refresh_token": "r", "email": "a@b"}
    Store.keys = {"OPENAI_API_KEY": "x"}
    obj.select = lambda *a, **k: None
    obj.logout()
    obj.select = lambda *a, **k: 2  # all of them
    monkeypatch.setattr(auth, "logout", lambda store: True)
    obj.wait = lambda label, work: (True, work())
    obj.logout()
    assert Store.removed and any("Signed out of ChatGPT" in c[1] for c in calls if c[0] == "say")

    Store.active_value = {"refresh_token": "r"}
    Store.keys = {}
    obj.select = lambda *a, **k: 0
    monkeypatch.setattr(auth, "logout", lambda store: False)
    obj.logout()
    assert any("revocation was not confirmed" in c[1] for c in calls if c[0] == "say")


def test_ui_mcp_and_diff_commands(tmp_path, monkeypatch):
    obj, calls = make_ui(tmp_path, monkeypatch)
    from fhl import mcp

    monkeypatch.setattr(mcp, "servers", lambda settings: {})
    monkeypatch.setattr(fhl_config, "load_settings", dict)
    obj.mcp()
    assert any("No MCP servers" in c[1] for c in calls if c[0] == "say")

    known = {"one": {"command": "x"}}
    monkeypatch.setattr(mcp, "servers", lambda settings: known)
    monkeypatch.setattr(mcp, "describe", lambda spec: "desc")
    obj.mcp("missing")
    assert any("No MCP server" in c[1] for c in calls if c[0] == "say")
    obj.select = lambda *a, **k: None
    obj.mcp()
    obj.select = lambda *a, **k: 0
    obj.wait = lambda label, work: (False, None)
    obj.mcp()
    assert not any(c[0] == "tools" for c in calls)

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def tools(self):
            return [{"name": "t", "description": "line1\nline2"}]

    monkeypatch.setattr(mcp, "open_client", lambda *a, **k: Client())
    obj.wait = lambda label, work: (True, work())
    obj.mcp("one")
    assert any("renderer" not in str(c) for c in calls)

    monkeypatch.setattr(mcp, "open_client", lambda *a, **k: (_ for _ in ()).throw(mcp.McpError("offline")))
    obj.mcp("one")
    assert any("offline" in c[1] for c in calls if c[0] == "say")

    # /diff early exits.
    obj.snaps = SimpleNamespace(disabled="undo is off here", entries=list)
    obj.diff()
    assert any("no file checkpoints" in c[1] for c in calls if c[0] == "say")
    obj.snaps = SimpleNamespace(disabled=None, entries=list)
    obj.diff()
    assert any("Nothing to compare" in c[1] for c in calls if c[0] == "say")


def test_ui_diff_error_and_empty_branches(tmp_path, monkeypatch):
    from fhl.snapshots import SnapshotError

    obj, calls = make_ui(tmp_path, monkeypatch)
    obj.snaps = SimpleNamespace(disabled=None, entries=lambda: [{"commit": "c", "label": "one", "time": 1}])
    monkeypatch.setattr(ui, "file_changes", lambda snaps, commit, path: ([], ""))
    obj.diff()
    assert any("No file changes" in c[1] for c in calls if c[0] == "say")
    monkeypatch.setattr(
        ui, "file_changes", lambda snaps, commit, path: (_ for _ in ()).throw(SnapshotError("cannot read"))
    )
    obj.diff()
    assert any("Could not compare" in c[1] for c in calls if c[0] == "say")


def test_ui_choose_provider_adds_a_built_in_preset(tmp_path, monkeypatch):
    obj, calls = make_ui(tmp_path, monkeypatch)
    saved = [
        {
            "id": "one",
            "name": "OpenCode Go",
            "config": {
                "api_format": providers.CHAT,
                "api_base": "https://opencode.ai/inference/go/openai/v1",
                "api_key_env": "OPENCODE_API_KEY",
                "model": "deepseek-v4.1-flash",
                "auth": "api_key",
            },
        }
    ]
    presets = [
        {
            "id": "opencode-go",
            "name": "OpenCode Go",
            "config": {
                "api_format": providers.CHAT,
                "api_base": "https://opencode.ai/inference/go/openai/v1",
                "api_key_env": "OPENCODE_API_KEY",
                "model": "deepseek-v4.1-flash",
                "auth": "api_key",
            },
        },
        {"id": "chatgpt", "name": "ChatGPT sign-in", "config": {"api_format": providers.RESPONSES, "auth": "chatgpt"}},
    ]
    monkeypatch.setattr(connections, "overview", lambda: {"active": "one", "items": saved, "presets": presets})
    requests = []
    monkeypatch.setattr(connections, "mutate", lambda request: requests.append(request) or {"id": "new", "ok": True})
    monkeypatch.setattr(connections, "credential", lambda cfg: {"ready": True, "source": "saved"})
    monkeypatch.setattr(fhl_config, "CONNECTION_SETTINGS", ["api_format", "model", "auth", "api_key_env"])
    monkeypatch.setattr(
        fhl_config,
        "new_config",
        lambda cwd, interactive=True: {
            "api_format": providers.RESPONSES,
            "model": fhl_config.DEFAULT_MODELS[providers.RESPONSES],
            "auth": "chatgpt",
            "connection_id": "new",
        },
    )
    obj.choose_provider("chatgpt")
    assert requests == [
        {
            "operation": "save",
            "name": "ChatGPT sign-in",
            "config": {"api_format": providers.RESPONSES, "auth": "chatgpt"},
            "default": True,
        }
    ]
    assert obj.agent.cfg["api_format"] == providers.RESPONSES and obj.agent.cfg["auth"] == "chatgpt"
    assert obj.agent.cfg["connection_id"] == "new"
    assert any("Connection: ChatGPT sign-in" in c[1] for c in calls if c[0] == "say")


def test_ui_choose_provider_skips_presets_without_credentials(tmp_path, monkeypatch):
    obj, calls = make_ui(tmp_path, monkeypatch)
    presets = [
        {"id": "chatgpt", "name": "ChatGPT sign-in", "config": {"api_format": providers.RESPONSES, "auth": "chatgpt"}},
        {
            "id": "openai",
            "name": "OpenAI",
            "config": {
                "api_format": providers.RESPONSES,
                "api_key_env": "OPENAI_API_KEY",
                "auth": "api_key",
            },
        },
        {
            "id": "ollama",
            "name": "Ollama (local)",
            "config": {"api_format": providers.CHAT, "api_base": "http://localhost:11434/v1", "auth": "none"},
        },
    ]
    monkeypatch.setattr(connections, "overview", lambda: {"active": "one", "items": [], "presets": presets})
    monkeypatch.setattr(
        connections,
        "credential",
        lambda cfg: {
            "ready": cfg.get("auth") == "chatgpt",
            "source": "sign-in" if cfg.get("auth") == "chatgpt" else "none" if cfg.get("auth") == "none" else "",
        },
    )
    obj.select = lambda *a, **k: (calls.append(("rows", a[1])), None)[1]
    obj.choose_provider("")
    rows = [row for c in calls if c[0] == "rows" for row in c[1]]
    assert [name for name, _ in rows] == ["ChatGPT sign-in"]
    obj.choose_provider("OpenAI")
    assert any("No connection named 'OpenAI'" in c[1] for c in calls if c[0] == "say")


def test_ui_provider_switches_from_a_gateway_to_a_ready_preset(tmp_path, monkeypatch):
    obj, _ = make_ui(tmp_path, monkeypatch)
    gateway = {"api_base": "https://gateway.example/v1", "accounts": {"gpt-": "team"}}
    saved = connections.mutate({"name": "Gateway", "config": {"gateway": gateway}, "default": True})
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")

    obj.choose_provider("openai")

    assert obj.agent.cfg["api_base"] == "https://api.openai.com/v1"
    assert obj.agent.cfg["auth"] == "api_key"
    settings = fhl_config.read_settings()
    assert settings["active_connection"] != saved["id"]
    assert settings["connections"][saved["id"]]["config"]["gateway"] == gateway


@pytest.mark.parametrize("signed_in", [False, True])
def test_ui_provider_preserves_the_openai_login_profile(tmp_path, monkeypatch, signed_in):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setattr(auth.Store, "has_login", lambda self: signed_in)
    fhl_config.set_default_api_format(providers.RESPONSES)
    original_id = fhl_config.read_settings()["active_connection"]
    obj, calls = make_ui(tmp_path, monkeypatch)
    obj.select = lambda title, rows, **kwargs: calls.extend(("row", name, detail) for name, detail in rows)

    obj.choose_provider()
    names = [name for kind, name, *_ in calls if kind == "row"]
    assert names.count("OpenAI") == 1
    assert ("OpenAI (API key)" in names) == signed_in

    obj.choose_provider("OpenAI")
    assert obj.agent.cfg["connection_id"] == original_id
    assert obj.agent.cfg["auth"] == "auto"
    if signed_in:
        obj.choose_provider("OpenAI (API key)")
        assert obj.agent.cfg["connection_id"] != original_id
        assert obj.agent.cfg["auth"] == "api_key"
        obj.choose_provider("OpenAI")
        assert obj.agent.cfg["connection_id"] == original_id


def test_ui_provider_leaves_incomplete_azure_presets_to_login(tmp_path, monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "fixture-key")
    monkeypatch.setenv("ANTHROPIC_FOUNDRY_API_KEY", "fixture-key")
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "fixture-key")
    obj, calls = make_ui(tmp_path, monkeypatch)
    obj.select = lambda title, rows, **kwargs: calls.extend(("row", name) for name, _ in rows)

    obj.choose_provider()

    names = [name for kind, name in calls if kind == "row"]
    assert "Azure OpenAI" not in names and "Azure Foundry Claude" not in names
    assert "Bedrock (OpenAI API)" in names  # its region is already filled in
    obj.choose_provider("azure")
    assert any("/login" in text for kind, text, *_ in calls if kind == "say")


def test_ui_provider_refreshes_gateway_accounts_in_the_session(tmp_path, monkeypatch):
    obj, _ = make_ui(tmp_path, monkeypatch)
    accounts = {"gpt-": "team"}
    gateway = {"api_base": "https://gateway.example/v1", "accounts": accounts}
    connections.mutate({"name": "Gateway", "config": {"gateway": gateway}, "default": True})
    connections.mutate({"name": "Direct", "config": {"api_format": providers.RESPONSES, "auth": "none"}})
    cfg = fhl_config.new_config(tmp_path, interactive=True)
    assert cfg["accounts"] == accounts
    obj.agent.cfg = cfg
    path = obj.dir / "session_config.json"
    path.write_text(json.dumps(cfg))

    obj.choose_provider("Direct")
    assert not obj.agent.cfg.get("accounts")
    assert not json.loads(path.read_text()).get("accounts")
    assert not fhl_config.new_config(tmp_path, interactive=True).get("accounts")

    obj.choose_provider("Gateway")
    assert obj.agent.cfg["accounts"] == accounts
    assert json.loads(path.read_text())["accounts"] == accounts


def test_ui_provider_saves_a_preset_without_a_numbered_name(tmp_path, monkeypatch):
    obj, _ = make_ui(tmp_path, monkeypatch)
    saved = [
        {"id": "one", "name": "OpenAI", "config": {"api_format": providers.RESPONSES, "auth": "auto"}},
        {"id": "two", "name": "OpenAI (API key)", "config": {"api_format": providers.CHAT, "api_base": "https://x"}},
    ]
    presets = [
        {
            "id": "preset-openai",
            "name": "OpenAI",
            "config": {"api_format": providers.RESPONSES, "api_key_env": "OPENAI_API_KEY", "auth": "api_key"},
        }
    ]
    monkeypatch.setattr(connections, "overview", lambda: {"active": "one", "items": saved, "presets": presets})
    monkeypatch.setattr(connections, "credential", lambda cfg: {"ready": True, "source": "environment"})
    requests = []
    monkeypatch.setattr(connections, "mutate", lambda request: requests.append(request) or {"id": "new", "ok": True})
    monkeypatch.setattr(fhl_config, "CONNECTION_SETTINGS", ["api_format", "model", "auth", "api_key_env"])
    monkeypatch.setattr(
        fhl_config,
        "new_config",
        lambda cwd, interactive=True: {
            "api_format": providers.RESPONSES,
            "model": fhl_config.DEFAULT_MODELS[providers.RESPONSES],
            "auth": "api_key",
            "connection_id": "new",
        },
    )
    obj.choose_provider("preset-openai")
    assert requests[0]["name"] == "OpenAI (API key)"


def test_ui_provider_does_not_offer_the_sign_in_preset_beside_its_connection(tmp_path, monkeypatch):
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    fhl_config.set_default_api_format(providers.RESPONSES)
    obj, calls = make_ui(tmp_path, monkeypatch)
    obj.select = lambda title, rows, **kwargs: calls.extend(("row", name) for name, _ in rows)

    obj.choose_provider()

    names = [name for kind, name in calls if kind == "row"]
    assert "OpenAI" in names and "ChatGPT sign-in" not in names
