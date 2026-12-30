"""Focused coverage for connection profile validation, mutation and discovery errors."""

import io
import json
import urllib.error
from types import SimpleNamespace
from typing import Any, ClassVar, cast

import pytest

from fhl import connections
from fhl.runtime import agent as runtime_agent
from fhl.runtime import auth, providers


class FakeStore:
    keys: ClassVar[dict] = {}
    active_account: ClassVar[dict] = {}

    def active(self):
        return self.active_account

    def has_login(self):
        return bool(self.active_account.get("refresh_token"))

    def api_keys(self):
        return dict(self.keys)

    def set_api_key(self, env, value):
        if value is None:
            self.keys.pop(env, None)
        else:
            self.keys[env] = value


@pytest.fixture
def store(monkeypatch):
    FakeStore.keys = {}
    FakeStore.active_account = {}
    monkeypatch.setattr(connections.auth, "Store", FakeStore)
    return FakeStore


def test_label_credential_and_validate_defaults(tmp_path, monkeypatch, store):
    assert connections.label({"gateway": {"api_base": "https://gw.example"}}) == "Gateway"
    assert (
        connections.label({"api_format": providers.CHAT, "api_base": "https://other.example"}) == "Current connection"
    )
    assert connections.validate({})["api_format"]
    none = connections.credential({"auth": "none"})
    assert none["source"] == "none" and none["ready"] and not none["saved"]

    monkeypatch.setattr(runtime_agent, "plan_signs", lambda cfg: True)
    store.active_account = {"refresh_token": "r"}
    assert connections.credential({"api_format": providers.RESPONSES, "auth": "chatgpt"})["source"] == "sign-in"
    store.active_account = {}
    assert connections.credential({"api_format": providers.RESPONSES, "auth": "chatgpt"})["source"] == ""

    monkeypatch.setattr(runtime_agent, "plan_signs", lambda cfg: False)
    env = records_env()
    monkeypatch.setenv(env, "key")
    assert connections.credential({"api_format": providers.CHAT, "api_key_env": env})["source"] == "environment"
    monkeypatch.delenv(env)
    store.keys = {env: "saved"}
    assert connections.credential({"api_format": providers.CHAT, "api_key_env": env})["source"] == "saved"

    monkeypatch.setattr(connections.fhl_config, "service_of", lambda name, base: "openai")
    monkeypatch.setattr(connections.providers, "api_key_env", lambda cfg, prov: "OPENAI_API_KEY")
    monkeypatch.setattr(
        connections.fhl_config, "SERVICES", {"openai": {"label": "OpenAI", "api_key_env": "OPENAI_API_KEY"}}
    )
    monkeypatch.setattr(connections.fhl_config, "default_route", lambda: {"api_format": providers.RESPONSES})
    monkeypatch.setattr(connections.providers, "RESPONSES", providers.RESPONSES)
    assert connections.label({"api_format": providers.RESPONSES}) == "OpenAI"


def records_env():
    return next(iter(connections.KEYS.values()))[2]


def test_validate_chatgpt_and_clean_models_errors():
    with pytest.raises(connections.ConnectionRequestError):
        connections.validate({"auth": "chatgpt", "api_format": providers.CHAT})
    with pytest.raises(connections.ConnectionRequestError):
        connections.validate({"auth": "none", "api_format": providers.ANTHROPIC})

    assert connections.clean_models([" a ", "a", "", "b"]) == ["a", "b"]
    for value in (None, {}, ["ok", 1], ["x" * 1001], ["bad\nname"]):
        with pytest.raises(connections.ConnectionRequestError):
            connections.clean_models(value)
    with pytest.raises(connections.ConnectionRequestError):
        connections.clean_models([str(n) for n in range(1001)])
    with pytest.raises(connections.ConnectionRequestError):
        connections.clean_models([f"{n:05d}" + "x" * 995 for n in range(100)])


def test_saved_models_guards(monkeypatch):
    monkeypatch.setattr(connections.fhl_config, "load_settings", lambda: {"connections": {}})
    assert connections.saved_models({"connection_id": "c"}) is None

    monkeypatch.setattr(connections.fhl_config, "load_settings", lambda: {"connections": "bad"})
    assert connections.saved_models({"connection_id": "c"}) is None

    profile = {"models": ["m"], "config": {"api_format": providers.RESPONSES, "api_base": "https://a"}}
    monkeypatch.setattr(connections.fhl_config, "load_settings", lambda: {"connections": {"c": profile}})
    for bad in ({"models": "no", "config": {}}, {"models": [], "config": {}}, {"models": ["m"], "config": []}):
        monkeypatch.setattr(connections.fhl_config, "load_settings", lambda bad=bad: {"connections": {"c": bad}})
        assert connections.saved_models({"connection_id": "c"}) is None

    monkeypatch.setattr(connections.fhl_config, "load_settings", lambda: {"connections": {"c": profile}})
    assert connections.saved_models({"connection_id": "c", "gateway": {"a": 1}}) is None
    monkeypatch.setattr(connections, "identity", lambda cfg: ("a",))
    assert connections.saved_models({"connection_id": "c"}) == ["m"]
    monkeypatch.setattr(connections, "identity", lambda cfg: ("cfg",) if cfg.get("connection_id") else ("profile",))
    assert connections.saved_models({"connection_id": "c"}) is None
    gated = {**profile, "config": {**profile["config"], "gateway": {"a": 1}}}
    monkeypatch.setattr(connections.fhl_config, "load_settings", lambda: {"connections": {"c": gated}})
    assert connections.saved_models({"connection_id": "c", "gateway": {"a": 1}}) == ["m"]


def test_mutate_validation_errors(tmp_path, monkeypatch, store):
    settings = tmp_path / "settings.json"
    monkeypatch.setattr(
        connections.fhl_config, "read_settings", lambda: json.loads(settings.read_text()) if settings.exists() else {}
    )
    monkeypatch.setattr(connections.fhl_config, "write_settings", lambda data: settings.write_text(json.dumps(data)))

    for request in (
        {"operation": "bogus"},
        {"default": "yes"},
        {"id": "bad id"},
        {"operation": "save"},
        {"operation": "save", "name": ""},
        {"operation": "save", "name": "n", "key": " "},
        {"operation": "save", "name": "n", "key": "k", "remove_key": True},
        {"operation": "models", "models": ["m"]},
        {"operation": "save", "id": "missing", "name": "n", "config": {"api_format": providers.CHAT, "model": "m"}},
    ):
        with pytest.raises(connections.ConnectionRequestError):
            connections.mutate(request)

    monkeypatch.setattr(connections.fhl_config, "DEFAULT_MODELS", {})
    monkeypatch.setattr(connections.fhl_config, "default_route", lambda: {"api_format": providers.CHAT})
    with pytest.raises(connections.ConnectionRequestError) as exc:
        connections.mutate(
            {"operation": "save", "name": "n", "default": True, "config": {"api_format": providers.CHAT}}
        )
    assert "default model" in str(exc.value)


def test_mutate_save_activate_models_delete_and_copy(tmp_path, monkeypatch, store):
    settings = tmp_path / "settings.json"
    monkeypatch.setattr(
        connections.fhl_config, "read_settings", lambda: json.loads(settings.read_text()) if settings.exists() else {}
    )
    monkeypatch.setattr(connections.fhl_config, "write_settings", lambda data: settings.write_text(json.dumps(data)))

    saved = connections.mutate(
        {
            "operation": "save",
            "name": "  Work  ",
            "config": {"api_format": providers.CHAT, "model": "m", "api_base": "https://example.com"},
            "key": " secret ",
        }
    )
    work = saved["id"]
    assert saved["check_required"]
    data = json.loads(settings.read_text())
    assert data["connections"][work]["config"]["api_key_env"] == connections.isolated_key_env(work)
    assert data["connections"][work]["name"] == "Work"
    assert FakeStore.keys == {connections.isolated_key_env(work): "secret"}

    env_name = connections.isolated_key_env(work)
    saved2 = connections.mutate(
        {
            "operation": "save",
            "id": work,
            "name": "Renamed",
            "config": {
                "api_format": providers.CHAT,
                "model": "m",
                "api_base": "https://example.com",
                "api_key_env": env_name,
            },
        }
    )
    assert not saved2["check_required"]
    connections.mutate(
        {
            "operation": "save",
            "id": work,
            "name": "Renamed",
            "config": {"api_format": providers.CHAT, "model": "m", "api_base": "https://example.com"},
            "remove_key": True,
        }
    )
    assert env_name not in FakeStore.keys

    connections.mutate({"operation": "models", "id": work, "models": [" m ", "n"]})
    assert json.loads(settings.read_text())["connections"][work]["models"] == ["m", "n"]
    connections.mutate({"operation": "models", "id": work, "models": []})
    assert "models" not in json.loads(settings.read_text())["connections"][work]

    connections.mutate({"operation": "activate", "id": work, "model": "picked"})
    data = json.loads(settings.read_text())
    assert data["active_connection"] == work and data["connections"][work]["config"]["model"] == "picked"
    with pytest.raises(connections.ConnectionRequestError):
        connections.mutate({"operation": "activate", "id": work, "model": ""})

    with pytest.raises(connections.ConnectionRequestError) as exc:
        connections.mutate({"operation": "delete", "id": work, "confirm": True})
    assert exc.value.status == 409
    other = connections.mutate(
        {"operation": "save", "name": "Other", "config": {"api_format": providers.CHAT, "model": "m"}}
    )["id"]
    with pytest.raises(connections.ConnectionRequestError):
        connections.mutate({"operation": "delete", "id": other})
    connections.mutate({"operation": "delete", "id": other, "confirm": True})
    assert other not in json.loads(settings.read_text())["connections"]

    # Saving the active connection updates the flat settings and keeps a saved model list.
    connections.mutate({"operation": "models", "id": work, "models": ["saved"]})
    connections.mutate(
        {
            "operation": "save",
            "id": work,
            "name": "Active",
            "config": {"api_format": providers.CHAT, "model": "m", "api_base": "https://example.com"},
        }
    )
    data = json.loads(settings.read_text())
    assert data["model"] == "m" and data["connections"][work]["models"] == ["saved"]

    # An OSError from write_settings is reported.
    monkeypatch.setattr(
        connections.fhl_config, "write_settings", lambda data: (_ for _ in ()).throw(OSError("read-only"))
    )
    with pytest.raises(connections.ConnectionRequestError) as exc:
        connections.mutate({"operation": "models", "id": work, "models": ["x"]})
    assert exc.value.status == 500


def test_picker_models_and_discovery_errors(tmp_path, monkeypatch, store):
    monkeypatch.setattr(connections.fhl_config, "read_settings", dict)
    with pytest.raises(connections.ConnectionRequestError):
        connections.picker_config("missing", tmp_path)

    monkeypatch.setattr(
        connections.fhl_config,
        "read_settings",
        lambda: {
            "active_connection": "active",
            "connections": {
                "active": {"name": "A", "config": {"api_format": providers.CHAT, "model": "a"}},
                "gw": {
                    "name": "GW",
                    "config": {
                        "api_format": providers.CHAT,
                        "model": "g",
                        "gateway": {"api_base": "https://gw.example"},
                    },
                },
            },
        },
    )
    monkeypatch.setattr(
        connections.fhl_config, "gateway_route", lambda model, gw: {"api_base": "https://routed.example"}
    )
    cfg = connections.picker_config("gw", tmp_path)
    assert cfg["api_base"] == "https://routed.example" and cfg["connection_id"] == "gw"

    from fhl import ui

    monkeypatch.setattr(ui, "list_models", lambda cfg: ["one", "two"])
    monkeypatch.setattr(connections.fhl_config, "models_cache", dict)
    monkeypatch.setattr(connections.fhl_config, "model_metadata", lambda name, api_base, cache: {"id": name})
    result = connections.models({"id": "gw"}, tmp_path)
    assert result["models"] == ["one", "two"] and result["metadata"]["one"] == {"id": "one"}

    def fail(cfg):
        raise connections.DiscoveryGuidance("sign in first")

    monkeypatch.setattr(ui, "list_models", fail)
    with pytest.raises(connections.ConnectionRequestError) as exc:
        connections.models({"id": "gw"}, tmp_path)
    assert exc.value.code == "discovery_credentials" and exc.value.status == 502


def test_discovery_error_categories(monkeypatch):
    def http(code):
        return urllib.error.HTTPError("https://x", code, "err", cast(Any, {}), io.BytesIO())

    for exc, expected in (
        (connections.DiscoveryGuidance("advice"), "credentials"),
        (http(401), "unauthorized"),
        (http(403), "forbidden"),
        (http(404), "unsupported"),
        (http(405), "unsupported"),
        (http(408), "timeout"),
        (http(504), "timeout"),
        (http(500), "http"),
        (SimpleNamespace(status_code=403), "forbidden"),
        (urllib.error.URLError(TimeoutError()), "timeout"),
        (TimeoutError(), "timeout"),
        (auth.NeedLogin("login"), "credentials"),
        (LookupError("missing"), "credentials"),
        (auth.AuthError("expired"), "signin"),
        (urllib.error.URLError(OSError("down")), "network"),
        (ConnectionError("down"), "network"),
        (OSError("down"), "network"),
        (RuntimeError("??? [token=secret]"), "unknown"),
    ):
        assert connections.discovery_error(cast(Any, exc))[0] == expected

    class APITimeoutError(Exception):
        pass

    class APIConnectionError(Exception):
        pass

    assert connections.discovery_error(APITimeoutError())[0] == "timeout"
    assert connections.discovery_error(APIConnectionError())[0] == "network"


def test_preset_and_credentials_rows(monkeypatch, store):
    assert connections.preset("chatgpt") == {"auth": "auto"}
    assert connections.preset("openai") == {"auth": "api_key"}
    monkeypatch.setattr(connections.fhl_config, "service_settings", lambda service: {"auth": "custom"})
    assert connections.preset("service") == {"auth": "custom"}

    name, (_label, _prov, env) = next(iter(connections.KEYS.items()))
    monkeypatch.setenv(env, "env-key")
    store.active_account = {"refresh_token": "r", "plan_usage": True, "email": "a@b"}
    store.keys = {env: "saved-key"}
    rows = connections.credentials()
    assert rows[0]["present"] and rows[0]["detail"] == "a@b" and rows[0]["name"] == "ChatGPT"
    row = next(r for r in rows if r["id"] == name)
    assert row["source"] == "environment" and row["present"] and row["detail"] == env
    monkeypatch.delenv(env)
    row = next(r for r in connections.credentials() if r["id"] == name)
    assert row["source"] == "saved"
    store.keys = {}
    row = next(r for r in connections.credentials() if r["id"] == name)
    assert row["source"] == "" and not row["present"]
    store.active_account = {"refresh_token": "r", "plan_usage": True, "plan": "plus"}
    assert connections.credentials()[0]["detail"] == "plus"


def test_chatgpt_sign_in_connection_gets_no_key_variable(tmp_path, monkeypatch):
    settings = tmp_path / "settings.json"
    monkeypatch.setattr(
        connections.fhl_config, "read_settings", lambda: json.loads(settings.read_text()) if settings.exists() else {}
    )
    monkeypatch.setattr(connections.fhl_config, "write_settings", lambda data: settings.write_text(json.dumps(data)))
    saved = connections.mutate(
        {
            "operation": "save",
            "name": "ChatGPT sign-in",
            "config": {"api_format": providers.RESPONSES, "auth": "chatgpt"},
        }
    )
    assert saved["ok"]
    data = json.loads(settings.read_text())
    assert data["connections"][saved["id"]]["config"] == {"api_format": providers.RESPONSES, "auth": "chatgpt"}


@pytest.mark.parametrize("mode", ["chatgpt", "none"])
@pytest.mark.parametrize("change", [{"key": "new"}, {"remove_key": True}])
def test_keyless_connections_cannot_change_saved_keys(mode, change, store):
    store.keys = {"OPENAI_API_KEY": "keep", "OPENCODE_API_KEY": "source"}
    config = {"api_format": providers.RESPONSES, "auth": mode}
    with pytest.raises(connections.ConnectionRequestError, match="does not use an API key"):
        connections.mutate({"name": "Keyless", "config": config, **change})
    assert store.keys == {"OPENAI_API_KEY": "keep", "OPENCODE_API_KEY": "source"}
    assert not connections.fhl_config.read_settings()


def test_switching_a_connection_to_a_keyless_auth_removes_its_isolated_key(store):
    store.keys = {"OPENAI_API_KEY": "shared"}
    config = {"api_format": providers.CHAT, "api_base": "https://example.test/v1"}
    saved = connections.mutate({"name": "Custom", "key": "own-key", "config": config})
    env = connections.fhl_config.read_settings()["connections"][saved["id"]]["config"]["api_key_env"]
    assert env == connections.isolated_key_env(saved["id"]) and store.keys[env] == "own-key"
    connections.mutate({"id": saved["id"], "name": "Custom", "config": {**config, "auth": "none"}})
    assert env not in store.keys
    assert store.keys["OPENAI_API_KEY"] == "shared"


def test_switching_a_connection_to_a_sign_in_keeps_a_key_another_profile_uses(store):
    store.keys = {}
    first = connections.mutate(
        {"name": "First", "config": {"api_format": providers.CHAT, "api_base": "https://example.test/v1"}}
    )
    env = connections.fhl_config.read_settings()["connections"][first["id"]]["config"]["api_key_env"]
    connections.mutate(
        {"name": "Second", "key": "shared-key", "config": {"api_format": providers.CHAT, "api_key_env": env}}
    )
    connections.mutate(
        {
            "id": first["id"],
            "name": "First",
            "config": {"api_format": providers.CHAT, "api_base": "https://example.test/v1", "auth": "none"},
        }
    )
    assert store.keys[env] == "shared-key"


def test_gateway_identity_and_key_storage(store):
    gateway = {"api_base": "https://gw.example/v1", "api_key_env": "CUSTOM_KEY"}
    config = {"gateway": gateway, "model": "demo"}
    assert connections.identity(config) == (None, gateway["api_base"], "CUSTOM_KEY", "api_key", gateway)
    connections.mutate({"operation": "save", "name": "Gateway", "config": config, "key": "present"})
    assert set(store.keys) == {"CUSTOM_KEY"}


def test_custom_key_at_provider_address_keeps_current_name():
    config = {"api_format": providers.RESPONSES, "api_key_env": "TEAM_KEY"}
    settings = {
        **config,
        "active_connection": "current",
        "connections": {"current": {"name": "current", "config": config}},
    }
    updated, dropped = connections.switch_api_format(settings, providers.RESPONSES, {"api_key_env": "TEAM_KEY"})
    assert updated["active_connection"] == "current" and not dropped
    assert list(updated["connections"]) == ["current"]


def test_switch_to_inactive_legacy_profile_assigns_service_id():
    settings = {
        "api_format": providers.CHAT,
        "active_connection": "other",
        "connections": {
            "other": {"name": "Other", "config": {}},
            "current": {"name": "Personal", "config": {"api_format": providers.RESPONSES, "auth": "chatgpt"}},
        },
    }
    updated, _ = connections.switch_api_format(settings, providers.RESPONSES, {"auth": "chatgpt"})
    assert updated["active_connection"] == "chatgpt"
    assert updated["connections"]["chatgpt"]["name"] == "Personal"
    assert "current" not in updated["connections"]


def test_remove_missing_connection_before_or_after_lock(monkeypatch):
    assert not connections.remove("missing")
    reads = iter([{"connections": {"gone": {"name": "Gone", "config": {}}}}, {}])
    monkeypatch.setattr(connections.fhl_config, "read_settings", lambda: next(reads))
    assert not connections.remove("gone")


def test_isolated_key_names_are_unique_for_distinct_connection_ids():
    ids = ["a-b", "a_b", "Work", "work", "work.1"]
    envs = [connections.isolated_key_env(cid) for cid in ids]
    assert len(set(envs)) == len(ids) and all(env.startswith("FHL_CONNECTION_") for env in envs)


def test_switching_a_legacy_isolated_connection_to_keyless_removes_its_key(store):
    store.keys = {"FHL_CONNECTION_LEGACY_API_KEY": "legacy-key"}
    config = {
        "api_format": providers.CHAT,
        "api_base": "https://example.test/v1",
        "api_key_env": "FHL_CONNECTION_LEGACY_API_KEY",
    }
    saved = connections.mutate({"name": "Legacy", "config": config})
    assert saved["id"] == "Legacy"
    connections.mutate({"id": "Legacy", "name": "Legacy", "config": {**config, "auth": "none"}})
    assert "FHL_CONNECTION_LEGACY_API_KEY" not in store.keys


def test_malformed_profiles_are_skipped_by_matches_login_checks_and_overview(monkeypatch):
    profiles = {
        "broken": {},
        "string": "x",
        "noconfig": {"name": "No Config", "config": []},
        "noname": {"config": {"api_format": providers.CHAT}},
    }
    monkeypatch.setattr(connections.fhl_config, "read_settings", lambda: {"connections": profiles})
    assert connections.matches(profiles, "broken") == []
    assert connections.matches(profiles, "No Config") == []
    assert connections.matches(profiles, "noname") == []
    assert connections.sign_in_referenced() is False
    assert connections.overview()["items"] == []


def test_saving_a_connection_at_a_new_identity_drops_its_models(tmp_path, monkeypatch, store):
    settings = tmp_path / "settings.json"
    monkeypatch.setattr(
        connections.fhl_config, "read_settings", lambda: json.loads(settings.read_text()) if settings.exists() else {}
    )
    monkeypatch.setattr(connections.fhl_config, "write_settings", lambda data: settings.write_text(json.dumps(data)))
    config = {"api_format": providers.CHAT, "api_base": "https://one.example/v1", "model": "m"}
    saved = connections.mutate({"name": "Work", "config": config})
    work = saved["id"]
    connections.mutate({"operation": "models", "id": work, "models": ["old-model"]})
    connections.mutate(
        {"operation": "save", "id": work, "name": "Work", "config": {**config, "api_base": "https://two.example/v1"}}
    )
    assert "models" not in json.loads(settings.read_text())["connections"][work]


def test_deleting_or_repointing_a_connection_removes_its_orphaned_isolated_key(tmp_path, monkeypatch, store):
    settings = tmp_path / "settings.json"
    monkeypatch.setattr(
        connections.fhl_config, "read_settings", lambda: json.loads(settings.read_text()) if settings.exists() else {}
    )
    monkeypatch.setattr(connections.fhl_config, "write_settings", lambda data: settings.write_text(json.dumps(data)))
    first = connections.mutate(
        {"name": "Keep", "config": {"api_format": providers.CHAT, "api_base": "https://keep.example/v1"}}
    )
    config = {"api_format": providers.CHAT, "api_base": "https://one.example/v1", "model": "m"}
    saved = connections.mutate({"name": "Temp", "key": "temp-key", "config": config})
    env = connections.isolated_key_env(saved["id"])
    assert store.keys[env] == "temp-key"
    connections.mutate({"operation": "delete", "id": saved["id"], "confirm": True})
    assert env not in store.keys

    saved = connections.mutate({"name": "Temp2", "key": "temp-key-2", "config": config})
    env = connections.isolated_key_env(saved["id"])
    assert store.keys[env] == "temp-key-2"
    connections.mutate(
        {
            "operation": "save",
            "id": saved["id"],
            "name": "Temp2",
            "config": {**config, "api_key_env": "EXPLICIT_KEY"},
        }
    )
    assert env not in store.keys and "EXPLICIT_KEY" not in store.keys
    assert first["id"] in json.loads(settings.read_text())["connections"]


def test_credentials_requires_plan_scope_and_keyless_gateways_are_ready(store):
    store.active_account = {"refresh_token": "r", "plan": "plus"}
    assert connections.credentials()[0]["present"] is False
    store.active_account = {"refresh_token": "r", "plan_usage": True, "plan": "plus"}
    row = connections.credentials()[0]
    assert row["present"] is True and row["source"] == "sign-in" and row["detail"] == "plus"
    status = connections.credential({"gateway": {"api_base": "https://gw.example/v1"}, "model": "m"})
    assert status["source"] == "none" and status["ready"] is True and status["variable"] == ""
