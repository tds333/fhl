"""`fhl status` names the service new sessions use, not just the API format."""

import io
import sys

from fhl import cli
from fhl import config as fhl_config
from fhl.runtime import auth, providers


def status(capsys):
    assert cli.main(["status"]) in (0, 1)
    return capsys.readouterr().out


def test_status_names_the_default_opencode_service(capsys):
    out = status(capsys)
    assert "Default connection: OpenCode Zen" in out
    auth.Store().set_api_key("OPENCODE_API_KEY", "go-key-never-shown")
    out = status(capsys)
    assert "Default connection: OpenCode Go" in out


def test_status_names_the_active_opencode_connection(capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("opencode-key\n"))
    assert cli.main(["login", "opencode-go"]) == 0
    capsys.readouterr()
    out = status(capsys)
    line = next(row for row in out.splitlines() if row.startswith("Default connection:"))
    assert line == "Default connection: OpenCode Go"


def test_status_names_a_custom_saved_connection(capsys):
    from fhl import connections

    connections.mutate(
        {
            "name": "Work gateway",
            "default": True,
            "config": {"api_format": providers.CHAT, "api_base": "https://work.example/v1", "model": "custom"},
        }
    )
    out = status(capsys)
    assert "Default connection: Work gateway" in out


def test_status_follows_the_gateway_route_for_the_model(capsys):
    fhl_config.write_settings(
        {"gateway": {"api_base": "https://gateway.example/v1", "api_key_env": "GW_KEY"}, "model": "claude-opus-5-5"}
    )
    out = status(capsys)
    assert "Default connection: Anthropic Messages (through the gateway in config.json)" in out


def test_status_falls_back_to_the_service_or_host_without_a_profile(capsys):
    fhl_config.write_settings(
        {
            "api_format": providers.CHAT,
            "api_base": "https://opencode.ai/zen/v1",
            "api_key_env": "OPENCODE_API_KEY",
            "model": "claude-sonnet-5-5",
        }
    )
    assert "Default connection: OpenCode Zen" in status(capsys)
    fhl_config.write_settings({"api_format": providers.CHAT, "api_base": "https://localhost:9000/v1", "model": "local"})
    assert "Default connection: localhost:9000" in status(capsys)


def test_status_counts_gateway_and_connection_key_variables(capsys, monkeypatch):
    monkeypatch.setenv("GW_KEY", "gw-secret")
    fhl_config.write_settings(
        {
            "gateway": {"api_base": "https://gw.example/v1", "api_key_env": "GW_KEY"},
            "model": "m",
            "connections": {
                "broken": [],
                "odd": {"name": "Odd", "config": {"gateway": ["x"]}},
                "unknown": {"name": "Unknown", "config": {"api_format": "no-such-format"}},
            },
        }
    )
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "API key GW_KEY: environment" in out

    fhl_config.write_settings(
        {
            "connections": {
                "work": {
                    "name": "Work",
                    "config": {
                        "api_format": providers.CHAT,
                        "api_base": "https://w.example/v1",
                        "api_key_env": "WORK_KEY",
                    },
                }
            }
        }
    )
    monkeypatch.setenv("WORK_KEY", "work-secret")
    assert cli.main(["status"]) == 0
    assert "API key WORK_KEY: environment" in capsys.readouterr().out
