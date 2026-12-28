"""The terminal's /provider command switches the saved connection for this conversation and new sessions."""

import json

from repl_driver import wait_until
from test_terminal import Session

from fhl import config as fhl_config
from fhl import connections, session
from fhl.runtime import auth, providers


def add(name, config, default=False):
    result = connections.mutate({"name": name, "config": config, "default": default})
    assert result["ok"]
    return result["id"]


def test_provider_switches_the_session_and_new_sessions_to_a_saved_connection(tmp_path):
    first = add(
        "First",
        {"api_format": providers.CHAT, "api_base": "https://first.example/v1", "model": "first-model", "auth": "none"},
    )
    add(
        "Second",
        {
            "api_format": providers.CHAT,
            "api_base": "https://second.example/v1",
            "model": "second-model",
            "auth": "none",
        },
        default=True,
    )
    work = tmp_path / "work"
    work.mkdir()
    drv = Session(session.create(work, interactive=True), work)
    drv.back()
    drv.send("/provider First\r")
    wait_until(
        lambda: drv.app.agent.cfg.get("api_base") == "https://first.example/v1" and "Connection: First" in drv.out,
        what="the provider switch",
    )
    drv.back()
    cfg = drv.app.agent.cfg
    assert cfg["api_base"] == "https://first.example/v1" and cfg["model"] == "first-model"
    assert cfg["connection_id"] == first
    assert fhl_config.load_settings()["api_base"] == "https://first.example/v1"
    assert json.loads((drv.app.dir / "session_config.json").read_text())["api_base"] == "https://first.example/v1"
    assert "Connection: First" in drv.out
    drv.quit()


def test_provider_picker_switches_to_the_picked_connection(tmp_path):
    add(
        "First",
        {"api_format": providers.CHAT, "api_base": "https://first.example/v1", "model": "first-model", "auth": "none"},
    )
    add(
        "Second",
        {
            "api_format": providers.CHAT,
            "api_base": "https://second.example/v1",
            "model": "second-model",
            "auth": "none",
        },
        default=True,
    )
    work = tmp_path / "work"
    work.mkdir()
    drv = Session(session.create(work, interactive=True), work)
    drv.back()
    drv.send("/provider\r")
    drv.asked("Connection")
    drv.send("First\r")
    wait_until(lambda: drv.app.agent.cfg.get("api_base") == "https://first.example/v1", what="the picked provider")
    drv.back()
    assert drv.app.agent.cfg["api_base"] == "https://first.example/v1"
    assert drv.app.agent.cfg["model"] == "first-model"
    assert "Connection: First" in drv.out
    drv.quit()


def test_provider_moves_the_session_to_another_api_format(tmp_path):
    auth.Store().set_api_key("ANTHROPIC_API_KEY", "fixture-account-only")
    add(
        "Fast",
        {"api_format": providers.CHAT, "api_base": "https://fast.example/v1", "model": "fast-model", "auth": "none"},
        default=True,
    )
    add(
        "Claude",
        {
            "api_format": providers.ANTHROPIC,
            "api_base": "https://api.anthropic.com",
            "model": "claude-sonnet-5-5",
            "auth": "api_key",
            "api_key_env": "ANTHROPIC_API_KEY",
        },
    )
    work = tmp_path / "work"
    work.mkdir()
    drv = Session(session.create(work, interactive=True), work)
    drv.back()
    drv.send("/provider Claude\r")
    wait_until(lambda: drv.app.agent.cfg.get("api_format") == providers.ANTHROPIC, what="the API switch")
    drv.back()
    assert drv.app.agent.provider.name == providers.ANTHROPIC
    assert drv.app.agent.cfg["api_format"] == providers.ANTHROPIC
    assert drv.app.agent.cfg["model"] == "claude-sonnet-5-5"
    assert drv.app.agent.cfg["api_key_env"] == "ANTHROPIC_API_KEY"
    assert "Connection: Claude" in drv.out
    drv.quit()


def test_provider_picker_offers_built_in_presets_and_saves_the_pick(tmp_path, monkeypatch):
    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    auth.Store().set_api_key("OPENCODE_API_KEY", "fixture-key")
    add(
        "OpenCode Go",
        {
            "api_format": providers.CHAT,
            "api_base": "https://opencode.ai/inference/go/openai/v1",
            "api_key_env": "OPENCODE_API_KEY",
            "model": "deepseek-v4.1-flash",
        },
        default=True,
    )
    work = tmp_path / "work"
    work.mkdir()
    drv = Session(session.create(work, interactive=True), work)
    drv.back()
    drv.send("/provider\r")
    drv.asked("Connection")
    drv.send("ChatGPT sign-in\r")
    wait_until(
        lambda: drv.app.agent.cfg.get("api_format") == providers.RESPONSES and "Connection: ChatGPT sign-in" in drv.out,
        what="the preset switch",
    )
    drv.back()
    cfg = drv.app.agent.cfg
    assert cfg["api_format"] == providers.RESPONSES and cfg["auth"] == "chatgpt"
    assert cfg["model"] == fhl_config.DEFAULT_MODELS[providers.RESPONSES]
    assert not str(cfg.get("api_key_env") or "").startswith("FHL_CONNECTION_")
    settings = fhl_config.load_settings()
    active = settings["connections"][settings["active_connection"]]
    assert active["name"] == "ChatGPT sign-in"
    assert active["config"]["api_format"] == providers.RESPONSES and active["config"]["auth"] == "chatgpt"
    assert "api_key_env" not in active["config"]
    assert any(p["name"] == "OpenCode Go" for p in settings["connections"].values())
    drv.quit()
