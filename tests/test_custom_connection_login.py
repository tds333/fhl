"""Setting up a local server or gateway from /login and from `fhl login`."""

import argparse
import io

from test_ui_account_commands import make_ui

from fhl import cli, ui
from fhl import config as fhl_config
from fhl.runtime import auth, providers


def args(**kwargs):
    defaults = {
        "service": None,
        "api_key_env": None,
        "api_format": None,
        "api_base": None,
        "model": None,
        "name": None,
        "default": False,
        "deployment": None,
        "region": None,
        "resource": None,
        "new_account": False,
        "port": 0,
        "no_browser": False,
    }
    defaults.update(kwargs)
    return argparse.Namespace(**defaults)


def no_browser(monkeypatch):
    def fail(*a, **k):
        raise AssertionError("launched browser sign-in")

    monkeypatch.setattr(cli.auth, "login", fail)


def active_profile():
    settings = fhl_config.read_settings()
    return settings["connections"][settings["active_connection"]], settings


def test_cli_login_local_server_creates_a_connection(monkeypatch, capsys):
    no_browser(monkeypatch)
    assert cli.cmd_login(args(api_format=providers.CHAT, api_base="http://localhost:11434/v1", model="qwen3:8b")) == 0
    profile, _ = active_profile()
    assert profile["config"] == {
        "api_format": providers.CHAT,
        "api_base": "http://localhost:11434/v1",
        "model": "qwen3:8b",
        "auth": "none",
    }
    assert "localhost:11434" in capsys.readouterr().out
    assert auth.Store().api_keys() == {}
    assert active_profile()[1]["active_connection"] == "localhost-11434"


def test_cli_login_gateway_with_key_variable_saves_key_and_connection(monkeypatch, capsys):
    no_browser(monkeypatch)
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("sk-gateway-secret\n"))
    assert (
        cli.cmd_login(
            args(
                api_format=providers.CHAT,
                api_base="https://gw.example/v1",
                api_key_env="GATEWAY_API_KEY",
                model="gw-model",
            )
        )
        == 0
    )
    profile, _ = active_profile()
    assert profile["config"] == {
        "api_format": providers.CHAT,
        "api_base": "https://gw.example/v1",
        "api_key_env": "GATEWAY_API_KEY",
        "auth": "api_key",
        "model": "gw-model",
    }
    assert auth.Store().api_keys() == {"GATEWAY_API_KEY": "sk-gateway-secret"}
    assert "sk-gateway-secret" not in capsys.readouterr().out


def test_cli_login_rejects_invalid_or_missing_key_settings(monkeypatch, capsys):
    no_browser(monkeypatch)
    assert cli.cmd_login(args(api_format=providers.CHAT, api_base="http://gw.example/v1")) == 1
    assert "HTTPS" in capsys.readouterr().err
    assert cli.cmd_login(args(api_format=providers.CHAT, api_base="https://gw.example/v1")) == 1
    assert "--api-key-env" in capsys.readouterr().err


def test_login_quick_start_ollama_creates_a_connection(tmp_path, monkeypatch):
    obj, _calls = make_ui(tmp_path, monkeypatch)
    obj.login_server = ui.Interactive.login_server.__get__(obj, type(obj))
    obj.select = lambda *a, **k: 0  # Ollama (local)
    obj.ask = lambda title, subtitle="", default="": "llama4"

    obj.login_server()

    profile, _ = active_profile()
    assert profile["config"] == {
        "api_format": providers.CHAT,
        "api_base": "http://localhost:11434/v1",
        "model": "llama4",
        "auth": "none",
    }
    assert obj.agent.cfg["api_base"] == "http://localhost:11434/v1"
    assert active_profile()[1]["active_connection"] == "ollama-local"


def test_login_guided_gateway_saves_a_gateway_connection(tmp_path, monkeypatch):
    obj, _calls = make_ui(tmp_path, monkeypatch)
    obj.login_server = ui.Interactive.login_server.__get__(obj, type(obj))
    answers = iter(["http://localhost:4000/v1", "My Gateway", "GATEWAY_API_KEY", "gw-gpt-6-astra"])
    picks = iter([2, 1, 1])  # another server, gateway, API key
    obj.select = lambda *a, **k: next(picks)
    obj.ask = lambda title, subtitle="", default="": next(answers)
    obj.secret = lambda *a, **k: "sk-local-gateway"

    obj.login_server()

    profile, _ = active_profile()
    assert profile["config"]["gateway"] == {
        "api_base": "http://localhost:4000/v1",
        "api_key_env": "GATEWAY_API_KEY",
    }
    assert profile["config"]["model"] == "gw-gpt-6-astra"
    assert profile["name"] == "My Gateway"
    assert "my-gateway" in fhl_config.read_settings()["connections"]
    assert auth.Store().api_keys() == {"GATEWAY_API_KEY": "sk-local-gateway"}


def test_login_guided_custom_server_saves_key_and_connection(tmp_path, monkeypatch):
    obj, _calls = make_ui(tmp_path, monkeypatch)
    obj.login_server = ui.Interactive.login_server.__get__(obj, type(obj))
    answers = iter(["https://gw.example/v1", "gw-example", "GATEWAY_API_KEY", "gw-model"])
    picks = iter([2, 0, 0, 1])  # another server, one API format, Chat Completions, API key
    obj.select = lambda *a, **k: next(picks)
    obj.ask = lambda title, subtitle="", default="": next(answers)
    obj.secret = lambda *a, **k: "sk-guided-gateway"

    obj.login_server()

    profile, _ = active_profile()
    assert profile["config"] == {
        "api_format": providers.CHAT,
        "api_base": "https://gw.example/v1",
        "api_key_env": "GATEWAY_API_KEY",
        "auth": "api_key",
        "model": "gw-model",
    }
    assert auth.Store().api_keys() == {"GATEWAY_API_KEY": "sk-guided-gateway"}
    assert obj.agent.cfg["api_base"] == "https://gw.example/v1"


def test_cli_login_without_target_lists_choices(monkeypatch, capsys):
    no_browser(monkeypatch)
    assert cli.cmd_login(args()) == 0
    out = capsys.readouterr().out
    assert "chatgpt" in out and "kimi-cn" in out and "fhl login --api-base" in out
    assert auth.Store().api_keys() == {}
    assert not fhl_config.read_settings()


def test_cli_login_name_sets_connection_key(monkeypatch, capsys):
    no_browser(monkeypatch)
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("sk-local\n"))
    assert (
        cli.cmd_login(
            args(
                api_format=providers.CHAT,
                api_base="http://localhost:11434/v1",
                api_key_env="LOCAL_KEY",
                model="m",
                name="work",
            )
        )
        == 0
    )
    settings = fhl_config.read_settings()
    assert settings["active_connection"] == "work"
    assert settings["connections"]["work"]["name"] == "work"

    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("sk-local-2\n"))
    assert (
        cli.cmd_login(
            args(
                api_format=providers.CHAT,
                api_base="http://localhost:11435/v1",
                api_key_env="LOCAL_KEY",
                model="m",
                name="My Gateway",
            )
        )
        == 0
    )
    settings = fhl_config.read_settings()
    assert settings["connections"]["my-gateway"]["name"] == "My Gateway"


def test_invalid_port_is_rejected(monkeypatch, capsys):
    no_browser(monkeypatch)
    assert cli.main(["login", "--api-base", "http://localhost:bad/v1"]) == 1
    assert "Invalid endpoint" in capsys.readouterr().err
    assert not fhl_config.read_settings()


def test_repeat_custom_login_preserves_name_and_updates_model(monkeypatch):
    no_browser(monkeypatch)
    monkeypatch.setenv("OPENCODE_API_KEY", "unused")
    monkeypatch.setattr(cli, "read_secret", lambda prompt: "")
    for model in ("first", "second"):
        assert (
            cli.main(
                [
                    "login",
                    "--api-base",
                    "https://opencode.ai/zen/v1",
                    "--name",
                    "Work",
                    "--api-key-env",
                    "OPENCODE_API_KEY",
                    "--model",
                    model,
                ]
            )
            == 0
        )
    profile, settings = active_profile()
    assert list(settings["connections"]) == ["Work"]
    assert profile["config"]["model"] == "second"


def test_cancel_secret_does_not_authorize_an_existing_key(tmp_path, monkeypatch):
    obj, _ = make_ui(tmp_path, monkeypatch)
    monkeypatch.setenv("GATEWAY_API_KEY", "unused")
    answers = iter(["https://gw.example/v1", "Work", "GATEWAY_API_KEY", "model"])
    picks = iter([0, 0, 1])
    obj.select = lambda *a, **k: next(picks)
    obj.ask = lambda *a, **k: next(answers)
    obj.secret = lambda *a, **k: None
    obj.login_custom_server()
    assert not fhl_config.read_settings()


def test_gateway_rejects_chatgpt_sign_in():
    import pytest

    from fhl import connections

    with pytest.raises(connections.ConnectionRequestError, match="official OpenAI"):
        connections.validate({"auth": "chatgpt", "gateway": {"api_base": "https://gw.example/v1"}})
