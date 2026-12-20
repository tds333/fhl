"""`fhl status` names the service new sessions use, not just the API format."""
from __future__ import annotations

import io
import sys

from fhl import cli, session
from fhl.runtime import auth, providers
from fhl import config as fhl_config


def status(capsys):
    assert cli.main(["status"]) in (0, 1)
    return capsys.readouterr().out


def test_status_names_the_default_opencode_service(capsys):
    out = status(capsys)
    assert "Provider of new sessions: OpenCode Zen" in out
    auth.Store().set_api_key("OPENCODE_API_KEY", "go-key-never-shown")
    out = status(capsys)
    assert "Provider of new sessions: OpenCode Go" in out


def test_status_names_the_active_opencode_connection(capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("opencode-key\n"))
    assert cli.main(["login", "opencode-go"]) == 0
    capsys.readouterr()
    out = status(capsys)
    line = next(row for row in out.splitlines() if row.startswith("Provider of new sessions:"))
    assert line == "Provider of new sessions: OpenCode Go"


def test_status_names_a_custom_saved_connection(capsys):
    from fhl import connections
    connections.mutate({"name": "Work gateway", "default": True,
                        "config": {"provider": providers.CHAT, "api_base": "https://work.example/v1",
                                   "model": "custom"}})
    out = status(capsys)
    assert "Provider of new sessions: Work gateway" in out


def test_status_follows_the_gateway_route_for_the_model(capsys):
    fhl_config.write_settings({"gateway": {"api_base": "https://gateway.example/v1", "api_key_env": "GW_KEY"},
                            "model": "claude-opus-5-5"})
    out = status(capsys)
    assert "Provider of new sessions: Anthropic Messages (through the gateway in config.json)" in out


def test_status_falls_back_to_the_service_or_host_without_a_profile(capsys):
    fhl_config.write_settings({"provider": providers.CHAT, "api_base": "https://opencode.ai/zen/v1",
                            "api_key_env": "OPENCODE_ZEN_API_KEY", "model": "claude-sonnet-5-5"})
    assert "Provider of new sessions: OpenCode Zen" in status(capsys)
    fhl_config.write_settings({"provider": providers.CHAT, "api_base": "https://localhost:9000/v1", "model": "local"})
    assert "Provider of new sessions: localhost:9000" in status(capsys)
