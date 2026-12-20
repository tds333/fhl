"""OpenCode Zen: the pay-as-you-go OpenCode API preset, separate from OpenCode Go."""
from __future__ import annotations

import io
import json
import sys

import pytest

from fhl import cli, connections, modelicons, session
from fhl.runtime import auth, providers
from fhl import config as fhl_config

KEY = "opencode-zen-key-never-shown"
GO_KEY = "opencode-go-key-never-shown"
BASE = "https://opencode.ai/zen/v1"
GO_BASE = "https://opencode.ai/inference/go/openai/v1"
MODEL = "deepseek-v4.1-flash"


class TTY(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture(autouse=True)
def no_opencode_keys(monkeypatch):
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.delenv("OPENCODE_ZEN_API_KEY", raising=False)


def login(monkeypatch, *args, key=KEY, tty=False):
    monkeypatch.setattr(sys, "stdin", (TTY if tty else io.StringIO)(key + "\n"))
    return cli.main(["login", *args])


def new_config(tmp_path):
    return json.loads((session.create(tmp_path, interactive=True) / "config.json").read_text())


def test_default_sessions_fall_back_to_opencode_zen_with_a_free_deepseek_model(tmp_path):
    cfg = fhl_config.new_config(tmp_path, interactive=True)
    assert cfg["provider"] == providers.CHAT
    assert cfg["api_base"] == BASE and cfg["api_key_env"] == "OPENCODE_ZEN_API_KEY"
    assert cfg["model"] == "deepseek-v4.1-flash"
    assert "OpenCode Zen API key" in (fhl_config.credentials_problem(cfg) or "")
    assert "fhl login opencode-zen" in (fhl_config.credentials_problem(cfg) or "")


def test_login_opencode_zen_saves_key_and_uses_chat_preset(tmp_path, monkeypatch, capsys):
    assert login(monkeypatch, "opencode-zen") == 0
    out = capsys.readouterr().out
    assert "New sessions use OpenCode Zen" in out and KEY not in out
    assert auth.Store().api_keys()["OPENCODE_ZEN_API_KEY"] == KEY
    cfg = new_config(tmp_path)
    assert cfg["provider"] == providers.CHAT and cfg["api_key_env"] == "OPENCODE_ZEN_API_KEY"
    assert cfg["api_base"] == BASE and cfg["model"] == MODEL
    assert fhl_config.credentials_problem(cfg) is None


def test_opencode_zen_and_go_are_separate_connections_with_separate_keys(monkeypatch):
    assert login(monkeypatch, "opencode-go", key=GO_KEY) == 0
    assert login(monkeypatch, "opencode-zen", key=KEY) == 0
    assert auth.Store().api_keys() == {"OPENCODE_API_KEY": GO_KEY, "OPENCODE_ZEN_API_KEY": KEY}
    assert fhl_config.load_settings()["api_base"] == GO_BASE
    assert login(monkeypatch, "opencode-zen", "--default", key=KEY) == 0
    settings = fhl_config.load_settings()
    assert settings["api_base"] == BASE
    configs = {p["name"]: p["config"] for p in settings["connections"].values()}
    assert configs["OpenCode Go"]["api_base"] == GO_BASE
    assert configs["OpenCode Zen"]["api_base"] == BASE
    assert configs["OpenCode Go"]["api_key_env"] == "OPENCODE_API_KEY"
    assert configs["OpenCode Zen"]["api_key_env"] == "OPENCODE_ZEN_API_KEY"
    assert connections.current_service(configs["OpenCode Go"]) == "opencode-go"
    assert connections.current_service(configs["OpenCode Zen"]) == "opencode-zen"
    assert connections.label(configs["OpenCode Go"]) == "OpenCode Go"
    assert connections.label(configs["OpenCode Zen"]) == "OpenCode Zen"


def test_logging_out_of_zen_keeps_the_go_key(monkeypatch):
    assert login(monkeypatch, "opencode-go", key=GO_KEY) == 0
    assert login(monkeypatch, "opencode-zen", key=KEY) == 0
    assert cli.main(["logout", "opencode-zen"]) == 0
    assert auth.Store().api_keys() == {"OPENCODE_API_KEY": GO_KEY}


def test_zen_login_copies_the_existing_go_key_when_piped_a_blank_line(monkeypatch):
    assert login(monkeypatch, "opencode-go", key=GO_KEY) == 0
    assert login(monkeypatch, "opencode-zen", key="") == 0
    assert auth.Store().api_keys()["OPENCODE_ZEN_API_KEY"] == GO_KEY


def test_zen_login_offers_the_existing_go_key_on_a_terminal(monkeypatch):
    assert login(monkeypatch, "opencode-go", key=GO_KEY) == 0
    assert login(monkeypatch, "opencode-zen", "--default", key="yes", tty=True) == 0
    assert auth.Store().api_keys()["OPENCODE_ZEN_API_KEY"] == GO_KEY
    assert fhl_config.load_settings()["api_base"] == BASE


def test_zen_login_needs_no_copy_offer_without_a_go_key(tmp_path, monkeypatch, capsys):
    assert login(monkeypatch, "opencode-zen", key=KEY) == 0
    assert auth.Store().api_keys()["OPENCODE_ZEN_API_KEY"] == KEY
    assert "OpenCode Go" not in capsys.readouterr().out


def test_opencode_zen_is_listed_as_a_branded_service_preset():
    presets = {p["id"]: p for p in connections.overview()["presets"]}
    preset = presets["opencode-zen"]
    assert preset["name"] == "OpenCode Zen"
    assert preset["config"] == {
        "provider": providers.CHAT, "api_key_env": "OPENCODE_ZEN_API_KEY", "api_base": BASE,
        "model": MODEL, "auth": "api_key",
    }
    assert preset["key_copy"] == {
        "service": "opencode-go", "name": "OpenCode Go", "variable": "OPENCODE_API_KEY", "present": False,
    }
    auth.Store().set_api_key("OPENCODE_API_KEY", GO_KEY)
    presets = {p["id"]: p for p in connections.overview()["presets"]}
    assert presets["opencode-zen"]["key_copy"]["present"] is True
    assert GO_KEY not in json.dumps(presets)
    assert modelicons.icon_for("opencode-zen") == "opencode"
    saved = connections.mutate({"name": "OpenCode Zen", "key": KEY, "default": True, "config": preset["config"]})
    assert saved["ok"] and auth.Store().api_keys()["OPENCODE_ZEN_API_KEY"] == KEY
    settings = fhl_config.load_settings()
    assert settings["provider"] == providers.CHAT and settings["api_base"] == BASE
    assert settings["api_key_env"] == "OPENCODE_ZEN_API_KEY" and settings["model"] == MODEL


def test_a_connection_can_copy_the_go_key_server_side(monkeypatch):
    auth.Store().set_api_key("OPENCODE_API_KEY", GO_KEY)
    config = {**fhl_config.service_settings("opencode-zen"), "provider": providers.CHAT, "auth": "api_key"}
    saved = connections.mutate({"name": "OpenCode Zen", "config": config, "copy_key_from": "opencode-go"})
    assert saved["ok"]
    assert auth.Store().api_keys() == {"OPENCODE_API_KEY": GO_KEY, "OPENCODE_ZEN_API_KEY": GO_KEY}
