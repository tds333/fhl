"""A provider's own API key (OPENAI_API_KEY, ANTHROPIC_API_KEY) is only sent to that provider's own address.

An address set for another service gets a key only when the config names the variable that holds it.
"""

import argparse
import json
from types import SimpleNamespace
from typing import Any

import pytest
from fake_providers import FakeChat
from fakes import FakeResponses, say

from fhl import cli, connections, session, ui
from fhl import config as fhl_config
from fhl.runtime import auth, providers
from fhl.runtime.agent import Agent

OPENAI, ANTHROPIC, OTHER = "sk-openai-made-up", "sk-ant-made-up", "sk-other-made-up"


@pytest.fixture()
def keys(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI)
    monkeypatch.setenv("ANTHROPIC_API_KEY", ANTHROPIC)
    monkeypatch.setenv("OTHER_API_KEY", OTHER)


def turn(tmp_path, **overrides):
    d = session.create(tmp_path, interactive=True, overrides=overrides)
    agent = Agent(d)
    agent.start()
    return d, agent.submit("hi")


@pytest.mark.parametrize("where", ["environment", "saved"])
def test_a_chat_address_set_by_hand_is_not_sent_the_openai_key(tmp_path, monkeypatch, where):
    if where == "environment":
        monkeypatch.setenv("OPENAI_API_KEY", OPENAI)
    else:
        auth.Store().set_api_key("OPENAI_API_KEY", OPENAI)
    srv = FakeChat([{"content": "ok"}])
    try:
        d, result = turn(tmp_path, api_format="openai-chat", api_base=srv.url, model="some-model")
    finally:
        srv.close()
    assert result == ("replied", "ok")  # a local server that needs no key still answers
    assert "authorization" not in srv.headers[0] and OPENAI not in json.dumps(srv.headers)
    assert json.loads((d / "session_config.json").read_text())["api_key_env"] is None


def test_the_key_named_for_an_address_is_the_one_it_is_sent(tmp_path, keys):
    srv = FakeChat([{"content": "ok"}])
    try:
        turn(tmp_path, api_format="openai-chat", api_base=srv.url, model="some-model", api_key_env="OTHER_API_KEY")
    finally:
        srv.close()
    assert srv.headers[0]["authorization"] == f"Bearer {OTHER}"


def test_openai_key_named_on_purpose_for_another_address_is_sent(tmp_path, keys):
    # e.g. a proxy in front of OpenAI: the person said which key, so it is theirs to send
    srv = FakeChat([{"content": "ok"}])
    try:
        turn(tmp_path, api_format="openai-chat", api_base=srv.url, model="some-model", api_key_env="OPENAI_API_KEY")
    finally:
        srv.close()
    assert srv.headers[0]["authorization"] == f"Bearer {OPENAI}"


def test_a_responses_address_set_by_hand_is_not_sent_the_openai_key(tmp_path, keys):
    srv = FakeResponses([[say("ok")]])
    try:
        d, result = turn(tmp_path, api_format="openai-responses", api_base=srv.url)
    finally:
        srv.close()
    assert result == ("replied", "ok")
    assert not [h for h in srv.headers if "Authorization" in h]
    assert json.loads((d / "session_config.json").read_text())["api_key_env"] is None


def test_a_session_saved_by_an_older_version_without_a_key_name_does_not_fall_back_to_the_openai_key(tmp_path, keys):
    srv = FakeChat([{"content": "ok"}])
    try:
        d = session.create(
            tmp_path,
            interactive=True,
            overrides={"api_format": "openai-chat", "api_base": srv.url, "model": "some-model"},
        )
        cfg = json.loads((d / "session_config.json").read_text())
        del cfg["api_key_env"]  # the runtime's default used to stand in for it
        (d / "session_config.json").write_text(json.dumps(cfg))
        agent = Agent(d)
        agent.start()
        agent.submit("hi")
    finally:
        srv.close()
    assert "authorization" not in srv.headers[0]


@pytest.mark.parametrize(
    "name, api_key_env", [("openai-responses", "OPENAI_API_KEY"), ("anthropic", "ANTHROPIC_API_KEY")]
)
def test_the_providers_own_address_keeps_its_own_key(tmp_path, name, api_key_env):
    prov = providers.get(name)
    for cfg in ({}, {"api_base": prov.api_base}, {"api_base": prov.api_base + "/"}):
        assert providers.api_key_env(cfg, prov) == api_key_env
    assert providers.api_key_env({"api_base": "https://gateway.example/v1"}, prov) is None
    assert (
        providers.api_key_env({"api_base": "https://gateway.example/v1", "api_key_env": "GATEWAY_KEY"}, prov)
        == "GATEWAY_KEY"
    )
    assert (
        fhl_config.new_config(tmp_path, interactive=True, overrides={"api_format": name})["api_key_env"] == api_key_env
    )
    assert (
        fhl_config.new_config(
            tmp_path, interactive=True, overrides={"api_format": name, "api_base": "https://gateway.example/v1"}
        )["api_key_env"]
        is None
    )


def test_chat_completions_has_no_address_of_its_own_so_no_key_of_its_own():
    chat = providers.get(providers.CHAT)
    assert providers.api_key_env({"api_base": "https://api.openai.com/v1"}, chat) is None
    assert providers.api_key_env({}, chat) is None


def test_a_rejected_request_that_carried_no_key_says_how_to_name_one(tmp_path, keys):
    srv = FakeChat([("error", 401, {"error": {"message": "missing bearer token"}})])
    try:
        _d, (status, said) = turn(tmp_path, api_format="openai-chat", api_base=srv.url, model="some-model")
    finally:
        srv.close()
    assert status == "error" and "none was sent" in said and "--api-key-env" in said
    assert "OPENAI_API_KEY" not in said and "did not accept" not in said


def test_listing_models_at_another_address_does_not_send_the_openai_key(keys, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(auth, "list_models", lambda token, base, **kw: asked.append((token, base)) or [])
    fhl_config.save_setting("api_format", "openai-chat")
    fhl_config.save_setting("api_base", "https://models.example/v1")
    cli.cmd_models(argparse.Namespace(api_format=None, sync=False))
    assert asked and asked[0] == (None, "https://models.example/v1")
    fhl_config.save_setting("api_key_env", "OTHER_API_KEY")
    cli.cmd_models(argparse.Namespace(api_format=None, sync=False))
    assert asked[-1] == (OTHER, "https://models.example/v1")
    capsys.readouterr()


def test_a_saved_connection_to_another_address_does_not_borrow_the_openai_key(tmp_path, keys):
    fhl_config.save_setting(
        "connections",
        {
            "local": {
                "name": "Local",
                "config": {"api_format": "openai-chat", "api_base": "http://127.0.0.1:9/v1", "model": "some-model"},
            }
        },
    )
    cfg = connections.picker_config("local", tmp_path)
    assert cfg["api_key_env"] is None
    status = connections.credential(cfg)
    assert status["variable"] == "" and not status["ready"]


@pytest.mark.parametrize(
    "overrides, shown",
    [
        (
            {"api_format": "openai-responses", "api_base": "http://127.0.0.1:4000/v1"},
            "No API key via 127.0.0.1:4000: --api-key-env names one",
        ),
        (
            {"api_format": "anthropic", "api_base": "http://127.0.0.1:4000"},
            "Anthropic API · no API key via 127.0.0.1:4000: --api-key-env names one",
        ),
        (
            {"api_format": "openai-responses", "api_base": "http://127.0.0.1:4000/v1", "api_key_env": "OPENAI_API_KEY"},
            "Using OPENAI_API_KEY in the environment via 127.0.0.1:4000",
        ),
        ({"api_format": "openai-responses"}, "Using OPENAI_API_KEY in the environment"),
    ],
)
def test_the_banner_does_not_name_a_key_that_is_not_sent(tmp_path, keys, overrides, shown):
    agent = Agent(session.create(tmp_path, interactive=True, overrides=overrides))
    agent.start()
    assert ui.plan_text(agent) == shown


def test_a_key_typed_for_another_address_is_not_saved_over_the_openai_key(keys):
    auth.Store().set_api_key("OPENAI_API_KEY", OPENAI)
    custom = {"api_format": "openai-chat", "api_base": "https://models.example/v1", "model": "some-model"}
    saved = connections.mutate({"operation": "save", "name": "Example", "key": OTHER, "config": custom})
    kept = auth.Store().api_keys()
    assert kept["OPENAI_API_KEY"] == OPENAI  # a connection of its own keeps a key of its own
    assert kept[connections.isolated_key_env(saved["id"])] == OTHER
    # the settings in use have no name of their own to save it under: asked for, not borrowed from OpenAI
    with pytest.raises(connections.ConnectionRequestError, match="Name the environment variable"):
        connections.mutate({"operation": "save", "id": "current", "name": "Current", "key": OTHER, "config": custom})
    assert auth.Store().api_keys()["OPENAI_API_KEY"] == OPENAI


@pytest.mark.parametrize("source", ["saved", "environment"])
def test_key_whitespace_is_trimmed_for_requests(tmp_path, monkeypatch, source):
    value = "  " + OTHER + "\r\n"
    monkeypatch.delenv("OTHER_API_KEY", raising=False)
    if source == "saved":
        monkeypatch.setattr(auth.Store, "api_keys", lambda self: {"OTHER_API_KEY": value})
    else:
        monkeypatch.setenv("OTHER_API_KEY", value)
    srv = FakeChat([{"content": "ok"}])
    try:
        _, result = turn(
            tmp_path, api_format="openai-chat", api_base=srv.url, model="fake", api_key_env="OTHER_API_KEY"
        )
        assert result == ("replied", "ok")
        assert srv.headers[0]["authorization"] == f"Bearer {OTHER}"
    finally:
        srv.close()


def test_invalid_selected_key_is_not_echoed(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OTHER_API_KEY", OTHER + "\ninvalid")
    srv = FakeChat([])
    try:
        result = cli.main(
            [
                "--api-format",
                "openai-chat",
                "--model",
                "fake",
                "--api-base",
                srv.url,
                "--api-key-env",
                "OTHER_API_KEY",
                "run",
                "hi",
            ]
        )
        output = capsys.readouterr()
        assert result != 0 and not srv.requests
        assert "OTHER_API_KEY" in output.err
        assert OTHER not in output.out + output.err and "Traceback" not in output.err
    finally:
        srv.close()


def test_invalid_unused_key_does_not_block_plan_login(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", OPENAI + "\ninvalid")
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    assert fhl_config.credentials_problem({"api_format": providers.RESPONSES, "auth": "auto"}) is None


def test_model_discovery_rejects_an_invalid_selected_key(monkeypatch):
    monkeypatch.setenv("OTHER_API_KEY", OTHER + "\ninvalid")
    monkeypatch.setattr(auth, "list_models", lambda *args: pytest.fail("unexpected model list request"))
    with pytest.raises(auth.NeedLogin, match="OTHER_API_KEY") as error:
        ui._fetch_models({"api_format": providers.CHAT, "api_key_env": "OTHER_API_KEY"})
    assert OTHER not in str(error.value)


@pytest.mark.parametrize(
    "settings, token, base",
    [
        (
            {
                "api_format": "openai-responses",
                "api_base": "https://custom.example/v1",
                "api_key_env": "OTHER_API_KEY",
            },
            OTHER,
            "https://custom.example/v1",
        ),
        ({"api_format": "openai-responses", "auth": "api_key"}, OPENAI, providers.Responses.api_base),
        ({"api_format": "openai-responses", "auth": "none"}, None, providers.Responses.api_base),
    ],
)
def test_cmd_models_uses_the_credential_a_session_would(keys, monkeypatch, capsys, settings, token, base):
    asked = []
    monkeypatch.setattr(auth, "list_models", lambda tok, where, **kw: asked.append((tok, where)) or [])
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    monkeypatch.setattr(
        auth.Store, "access_token", lambda self, *a, **k: (_ for _ in ()).throw(AssertionError("chatgpt token used"))
    )
    if "api_base" not in settings:
        fhl_config.save_setting("api_base", base)
    for key, value in settings.items():
        fhl_config.save_setting(key, value)
    assert cli.cmd_models(argparse.Namespace(api_format=None, sync=False)) == 0
    assert asked == [(token, base)]


def test_new_config_does_not_inherit_a_preset_key_for_a_custom_address(tmp_path):
    inherited = fhl_config.new_config(tmp_path, interactive=True, settings={"api_base": "https://custom.example/v1"})
    assert inherited["api_key_env"] is None
    explicit = fhl_config.new_config(
        tmp_path,
        interactive=True,
        settings={"api_base": "https://custom.example/v1", "api_key_env": "OTHER_API_KEY"},
    )
    assert explicit["api_key_env"] == "OTHER_API_KEY"


def test_validate_does_not_inherit_the_default_key_for_a_custom_address():
    inherited = connections.validate({"api_base": "https://custom.example/v1"})
    assert inherited["api_base"] == "https://custom.example/v1" and not inherited.get("api_key_env")
    explicit = connections.validate({"api_base": "https://custom.example/v1", "api_key_env": "OTHER_API_KEY"})
    assert explicit["api_key_env"] == "OTHER_API_KEY"


def test_new_config_keeps_custom_settings_when_the_explicit_format_is_the_real_default(tmp_path):
    settings = {"api_base": "https://custom.example/v1", "api_key_env": "OTHER_API_KEY", "model": "some-model"}
    same = fhl_config.new_config(
        tmp_path, interactive=False, overrides={"api_format": "openai-chat"}, settings=settings
    )
    assert same["api_base"] == "https://custom.example/v1"
    assert same["api_key_env"] == "OTHER_API_KEY" and same["model"] == "some-model"
    other = fhl_config.new_config(
        tmp_path, interactive=False, overrides={"api_format": "openai-responses"}, settings=settings
    )
    assert other["api_base"] == providers.Responses.api_base
    assert other["api_key_env"] == "OPENAI_API_KEY" and other["model"] != "some-model"


def test_interactive_model_refresh_never_spends_a_chatgpt_login_off_openai(monkeypatch):
    calls = []
    obj: Any = object.__new__(ui.Interactive)
    obj.agent = SimpleNamespace(
        cfg={
            "api_format": "openai-responses",
            "api_base": "https://custom.example/v1",
            "model": "m",
            "api_key_env": "OTHER_API_KEY",
            "auth": "auto",
        }
    )

    class InlineThread:
        def __init__(self, target, name, daemon):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(ui.threading, "Thread", InlineThread)
    monkeypatch.setattr(ui.fhl_config, "models_stale", lambda: True)
    monkeypatch.setattr(ui.auth.Store, "has_login", lambda self: True)
    monkeypatch.setattr(ui.auth.Store, "access_token", lambda self, *a, **k: "chatgpt-token")
    monkeypatch.setattr(ui.fhl_config, "refresh_models", lambda *a, **k: calls.append(a) or [])
    obj.refresh_models_later()
    assert calls == []


def test_preset_keys_stay_with_any_built_in_address_and_trailing_slashes(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCODE_API_KEY", "opencode-key")
    go = fhl_config.SERVICES["opencode-go"]["api_base"]
    zen = fhl_config.SERVICES["opencode-zen"]["api_base"]
    for base in (zen, go + "/"):
        cfg = fhl_config.new_config(tmp_path, interactive=True, settings={"api_base": base})
        assert cfg["api_key_env"] == "OPENCODE_API_KEY"
        validated = connections.validate({"api_base": base})
        assert validated["api_base"] == base.rstrip("/") and validated["api_key_env"] == "OPENCODE_API_KEY"
    assert not fhl_config.preset_owns_key("openai-chat", zen, None)
    assert not fhl_config.preset_owns_key("openai-chat", zen, "OTHER_API_KEY")


@pytest.mark.parametrize(
    "explicit, token, base",
    [
        ("openai-chat", OTHER, "https://custom.example/v1"),
        ("openai-responses", "chatgpt-token", providers.Responses.api_base),
    ],
)
def test_cmd_models_explicit_format_uses_the_route_a_session_would(keys, monkeypatch, capsys, explicit, token, base):
    asked = []
    monkeypatch.setattr(auth, "list_models", lambda tok, where, **kw: asked.append((tok, where)) or [])
    monkeypatch.setattr(fhl_config, "refresh_models", lambda *a, **k: [])
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    monkeypatch.setattr(auth.Store, "access_token", lambda self, *a, **k: "chatgpt-token")
    fhl_config.save_setting("api_base", "https://custom.example/v1")
    fhl_config.save_setting("api_key_env", "OTHER_API_KEY")
    assert cli.cmd_models(argparse.Namespace(api_format=explicit, sync=False)) == 0
    assert asked == [(token, base)]


def test_cmd_models_uses_configured_address_and_key_without_api_format(keys, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(auth, "list_models", lambda tok, where, **kw: asked.append((tok, where)) or [])
    monkeypatch.setattr(auth.Store, "has_login", lambda self: False)
    fhl_config.save_setting("api_base", "https://custom.example/v1")
    fhl_config.save_setting("api_key_env", "OTHER_API_KEY")
    assert cli.cmd_models(argparse.Namespace(api_format=None, sync=False)) == 0
    assert asked == [(OTHER, "https://custom.example/v1")]


def test_cmd_models_does_not_inherit_the_default_preset_key_for_a_custom_address(monkeypatch, capsys):
    asked = []
    monkeypatch.setenv("OPENCODE_API_KEY", "opencode-key")
    monkeypatch.setattr(auth, "list_models", lambda tok, where, **kw: asked.append((tok, where)) or [])
    monkeypatch.setattr(auth.Store, "has_login", lambda self: False)
    fhl_config.save_setting("api_base", "https://custom.example/v1")
    assert cli.cmd_models(argparse.Namespace(api_format=None, sync=False)) == 0
    assert asked == [(None, "https://custom.example/v1")]


def test_cmd_models_keeps_the_list_when_the_cache_refresh_fails(keys, monkeypatch, capsys):
    monkeypatch.setattr(auth, "list_models", lambda tok, where, **kw: [{"slug": "gpt-x", "name": "gpt-x"}])
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    monkeypatch.setattr(auth.Store, "access_token", lambda self, *a, **k: "tok")
    monkeypatch.setattr(fhl_config, "refresh_models", lambda *a, **k: (_ for _ in ()).throw(OSError("cache down")))
    fhl_config.save_setting("api_format", "openai-responses")
    fhl_config.save_setting("api_base", providers.Responses.api_base)
    assert cli.cmd_models(argparse.Namespace(api_format=None, sync=False)) == 0
    assert "gpt-x" in capsys.readouterr().out
