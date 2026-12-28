"""OpenCode Go: an OpenAI-compatible chat preset with an OpenCode session header."""

import io
import json
import sys
import uuid
from types import SimpleNamespace

import pytest

from fhl import cli, connections, session
from fhl import config as fhl_config
from fhl.runtime import auth, providers

KEY = "opencode-go-key-never-shown"
BASE = "https://opencode.ai/inference/go/openai/v1"
SESSION_ID = "00000000000040008000000000000001"


@pytest.fixture(autouse=True)
def no_opencode_key(monkeypatch):
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)


def login(monkeypatch, *args):
    monkeypatch.setattr(sys, "stdin", io.StringIO(KEY + "\n"))
    return cli.main(["login", *args])


def new_config(tmp_path):
    return json.loads((session.create(tmp_path, interactive=True) / "session_config.json").read_text())


def test_default_sessions_use_opencode_go_when_its_key_is_available(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    auth.Store().set_api_key("OPENCODE_API_KEY", KEY)
    cfg = fhl_config.new_config(tmp_path, interactive=True)
    assert cfg["api_format"] == providers.CHAT
    assert cfg["api_base"] == BASE and cfg["api_key_env"] == "OPENCODE_API_KEY"
    assert cfg["model"] == "deepseek-v4.1-flash"
    assert fhl_config.default_service() == "opencode-go"
    assert fhl_config.credentials_problem(cfg) is None


def test_login_opencode_go_saves_key_and_uses_chat_preset(tmp_path, monkeypatch, capsys):
    assert login(monkeypatch, "opencode-go") == 0
    out = capsys.readouterr().out
    assert "New sessions use OpenCode Go" in out and KEY not in out
    assert auth.Store().api_keys()["OPENCODE_API_KEY"] == KEY
    cfg = new_config(tmp_path)
    assert cfg["api_format"] == providers.CHAT and cfg["api_key_env"] == "OPENCODE_API_KEY"
    assert cfg["api_base"] == BASE and cfg["model"] == "deepseek-v4.1-flash"
    assert fhl_config.credentials_problem(cfg) is None


def test_login_opencode_go_creates_and_updates_its_connection(monkeypatch, capsys):
    auth.Store().set_api_key("OPENAI_API_KEY", "sk-openai-existing")
    fhl_config.set_default_api_format(providers.RESPONSES)
    assert login(monkeypatch, "opencode-go") == 0
    out = capsys.readouterr().out
    assert "New sessions use OpenCode Go" in out
    assert fhl_config.load_settings()["api_format"] == providers.CHAT
    assert fhl_config.load_settings()["api_base"] == BASE
    assert fhl_config.load_settings()["api_key_env"] == "OPENCODE_API_KEY"
    assert fhl_config.load_settings()["model"] == "deepseek-v4.1-flash"
    assert login(monkeypatch, "opencode-go", "--default") == 0
    profiles = [p for p in fhl_config.load_settings()["connections"].values() if p["name"] == "OpenCode Go"]
    assert len(profiles) == 1


def test_opencode_go_is_listed_as_a_branded_service_preset():
    presets = {p["id"]: p for p in connections.overview()["presets"]}
    preset = presets["opencode-go"]
    assert preset["name"] == "OpenCode Go"
    assert preset["config"] == {
        "api_format": providers.CHAT,
        "api_key_env": "OPENCODE_API_KEY",
        "api_base": BASE,
        "model": "deepseek-v4.1-flash",
        "auth": "api_key",
    }
    assert connections.label(preset["config"]) == "OpenCode Go"
    saved = connections.mutate({"name": "OpenCode Go", "key": KEY, "default": True, "config": preset["config"]})
    assert saved["ok"] and auth.Store().api_keys()["OPENCODE_API_KEY"] == KEY
    settings = fhl_config.load_settings()
    assert settings["api_format"] == providers.CHAT and settings["api_base"] == BASE
    assert settings["api_key_env"] == "OPENCODE_API_KEY" and settings["model"] == "deepseek-v4.1-flash"


def send_twice(monkeypatch, api_base, session_id=SESSION_ID):
    calls = []

    def fake_post(agent, url, headers, body, read_stream):
        calls.append((url, dict(headers)))
        return {
            "model": body["model"],
            "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
            "usage": {},
        }

    monkeypatch.setattr(providers, "_post", fake_post)
    agent = SimpleNamespace(
        cfg={"model": "kimi-k3.1-pro", "api_base": api_base, "reasoning_effort": "high", "stream": False},
        meta={"session_id": session_id},
        items=[],
        tools=[],
        prompt="You are a test agent.",
        sending=lambda body, key: None,
    )
    for _ in range(2):
        providers.Chat().send(agent, KEY, "chat")
    return calls


@pytest.mark.parametrize(
    "api_base, expected, unexpected",
    [
        (BASE, "x-opencode-session", ["x-session-id"]),
        ("https://opencode.ai/zen/v1", "x-opencode-session", ["x-session-id"]),
        ("https://go.opencode.ai/v1", "x-opencode-session", ["x-session-id"]),
        ("https://opencode.ai.example.com/v1", None, ["x-opencode-session", "x-session-id"]),
        ("https://api.example/v1", None, ["x-opencode-session", "x-session-id"]),
        ("https://openrouter.ai/api/v1", "x-session-id", ["x-opencode-session"]),
    ],
)
def test_session_header_is_sent_only_to_the_matching_service(monkeypatch, api_base, expected, unexpected):
    calls = send_twice(monkeypatch, api_base)
    assert len(calls) == 2
    for _, headers in calls:
        if expected:
            assert headers[expected] == str(uuid.UUID(SESSION_ID))
        for name in unexpected:
            assert name not in headers


def test_a_different_session_gets_a_different_opencode_session_header(monkeypatch):
    first = send_twice(monkeypatch, BASE)[0][1]["x-opencode-session"]
    second = send_twice(monkeypatch, BASE, "00000000000040008000000000000002")[0][1]["x-opencode-session"]
    assert first != second


def test_opencode_go_models_exclude_decision_and_embedding_entries(monkeypatch):
    monkeypatch.setattr(
        auth,
        "get_json",
        lambda *a, **kw: {
            "data": [
                {"id": "kimi-k3.1-pro", "type": "chat"},
                {"id": "jev-1.14", "type": "decision"},
                {"id": "text-embedding-3-small", "type": "embedding"},
                {"id": "untyped"},
                {"id": "gpt-6-luna", "type": "model"},
            ]
        },
    )
    assert auth.list_models(KEY, BASE) == [
        {"slug": "kimi-k3.1-pro", "name": "kimi-k3.1-pro"},
        {"slug": "untyped", "name": "untyped"},
        {"slug": "gpt-6-luna", "name": "gpt-6-luna"},
    ]
