"""AI/ML API: an OpenAI-compatible chat preset listed next to OpenRouter in More services."""

import io
import json
import sys

import pytest
from fake_providers import FakeChat
from fakes import load_runtime, make_session, meta

from fhl import cli, connections, session
from fhl import config as fhl_config
from fhl.runtime import auth, providers

KEY = "aimlapi-key-never-shown"


@pytest.fixture(autouse=True)
def no_aimlapi_key(monkeypatch):
    monkeypatch.delenv("AIMLAPI_API_KEY", raising=False)


def login(monkeypatch, *args):
    monkeypatch.setattr(sys, "stdin", io.StringIO(KEY + "\n"))
    return cli.main(["login", *args])


def new_config(tmp_path):
    return json.loads((session.create(tmp_path, interactive=True) / "session_config.json").read_text())


def test_login_aimlapi_saves_key_and_uses_chat_endpoint_without_changing_default_login(tmp_path, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(
        auth, "login", lambda *a, **kw: seen.append(True) or ({"email": "u@example.com", "plan_usage": True}, True)
    )
    assert cli.main(["login", "chatgpt"]) == 0 and seen == [True]
    capsys.readouterr()
    assert login(monkeypatch, "aimlapi") == 0
    out = capsys.readouterr().out
    assert "New sessions use AI/ML API" in out and KEY not in out
    assert auth.Store().api_keys()["AIMLAPI_API_KEY"] == KEY
    cfg = new_config(tmp_path)
    assert cfg["api_format"] == providers.CHAT and cfg["api_key_env"] == "AIMLAPI_API_KEY"
    assert cfg["api_base"] == "https://api.aimlapi.com/v1"
    assert cfg["model"] == "anthropic/claude-opus-5.5"
    assert fhl_config.credentials_problem(cfg) is None


def test_login_aimlapi_creates_and_updates_its_connection(monkeypatch, capsys):
    auth.Store().set_api_key("OPENAI_API_KEY", "sk-openai-existing")
    fhl_config.set_default_api_format(providers.RESPONSES)
    assert login(monkeypatch, "aimlapi") == 0
    out = capsys.readouterr().out
    assert "New sessions use AI/ML API" in out
    assert fhl_config.load_settings()["api_format"] == providers.CHAT
    assert fhl_config.load_settings()["api_base"] == "https://api.aimlapi.com/v1"
    assert login(monkeypatch, "aimlapi", "--default") == 0
    profiles = [p for p in fhl_config.load_settings()["connections"].values() if p["name"] == "AI/ML API"]
    assert len(profiles) == 1


def test_aimlapi_is_listed_next_to_openrouter_in_presets():
    presets = connections.overview()["presets"]
    ids = [p["id"] for p in presets]
    assert ids.index("aimlapi") == ids.index("openrouter") + 1
    aiml = next(p for p in presets if p["id"] == "aimlapi")
    assert aiml["name"] == "AI/ML API"
    assert aiml["config"] == {
        "api_format": providers.CHAT,
        "api_key_env": "AIMLAPI_API_KEY",
        "api_base": "https://api.aimlapi.com/v1",
        "model": "anthropic/claude-opus-5.5",
        "auth": "api_key",
    }
    assert connections.label(aiml["config"]) == "AI/ML API"
    saved = connections.mutate({"name": "AI/ML API", "key": KEY, "default": True, "config": aiml["config"]})
    assert saved["ok"] and auth.Store().api_keys()["AIMLAPI_API_KEY"] == KEY
    settings = fhl_config.load_settings()
    assert settings["api_format"] == providers.CHAT and settings["api_base"] == "https://api.aimlapi.com/v1"
    assert settings["api_key_env"] == "AIMLAPI_API_KEY" and settings["model"] == "anthropic/claude-opus-5.5"


def test_aimlapi_sends_bearer_key_to_chat_completions(tmp_path, monkeypatch):
    monkeypatch.setenv("AIMLAPI_API_KEY", KEY)
    srv = FakeChat([{"content": "aimlapi ok"}])
    try:
        h = make_session(
            tmp_path,
            srv.url + "/v1",
            api_format=providers.CHAT,
            api_key_env="AIMLAPI_API_KEY",
            model="anthropic/claude-opus-5.5",
            pricing_per_token=None,
        )
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "aimlapi ok"
    assert srv.paths[0] == "/v1/chat/completions" and srv.headers[0]["authorization"] == f"Bearer {KEY}"
    assert srv.requests[0]["model"] == "anthropic/claude-opus-5.5"
