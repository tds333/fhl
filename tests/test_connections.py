"""Connection settings validation."""

import pytest

from fhl import attachments, config, connections


def test_require_connection_request_error_carries_status_and_code():
    with pytest.raises(connections.ConnectionRequestError) as got:
        connections.require(False, "nope", 409)
    assert str(got.value) == "nope" and got.value.status == 409 and got.value.code == "connection"


@pytest.mark.parametrize(
    "value",
    [
        "https://example.com/v1/",
        "http://127.0.0.1:8080/",
        "http://localhost/",
        "http://[::1]/v1",
    ],
)
def test_endpoint_accepts_valid_urls_and_strips_trailing_slash(value):
    assert connections.endpoint(value) == value.rstrip("/")


@pytest.mark.parametrize(
    "value",
    [
        None,
        1,
        "not a url",
        "http://example.com",
        "https://user:pass@example.com",
        "https://example.com/?x=1",
        "https://example.com/#frag",
        "ftp://example.com",
        "http://[broken",
    ],
)
def test_endpoint_rejects_invalid_urls(value):
    with pytest.raises(connections.ConnectionRequestError):
        connections.endpoint(value)


@pytest.mark.parametrize(
    "values",
    [
        {"compaction": {"enabled": True}},
        {"api_base": "https://example.com"},
        {"gateway": {"api_base": "https://gw.example", "anthropic_api_base": "https://gw.example", "accounts": {}}},
        {"gateway": {"api_base": "http://127.0.0.1:9", "api_key_env": "GW_KEY", "accounts": {"gw-": "team"}}},
        {"api_format": "openai-chat"},
        {"auth": "none"},
        {"api_key_env": "MY_KEY"},
        {"service_tier": "priority"},
        {"context_window": 1000},
        {"max_output_tokens": 100},
        {"image_max_bytes": attachments.OUTPUT_MIN},
        {"model_options": {"m": {"context_window": 1000, "service_tier": "priority"}}},
        {"request_extra": {"a": 1}},
        {"shell_environment_policy": {"inherit": "core"}},
        {"bash_timeout_s": 1},
        {"retry_budget_s": 0},
        {"retry_budget_s": 0.5},
        {"retry_budget_s": 86401},
        {"request_max_retries": 0},
        {"stream_max_retries": 100},
        {"stream_idle_timeout_ms": 1},
        {"unbounded_connection_retries": True},
        {"model": "gpt"},
        {"api_format": None},
    ],
)
def test_validate_advanced_accepts_supported_settings(values):
    connections.validate_advanced(values)


@pytest.mark.parametrize(
    "values",
    [
        {"compaction": {"enabled": "yes"}},
        {"api_base": "http://example.com"},
        {"gateway": []},
        {"gateway": {"api_base": "https://gw.example", "unknown": 1}},
        {"gateway": {"api_base": "https://gw.example", "accounts": []}},
        {"gateway": {"api_base": "https://gw.example", "accounts": {"a": 1}}},
        {"gateway": {"api_base": "https://gw.example", "api_key_env": "bad-name"}},
        {"api_format": "unknown"},
        {"auth": "unknown"},
        {"api_key_env": "bad-name"},
        {"service_tier": "has space"},
        {"service_tier": ""},
        {"context_window": True},
        {"context_window": 0},
        {"max_output_tokens": 100_000_001},
        {"image_max_bytes": attachments.OUTPUT_MIN - 1},
        {"image_max_bytes": attachments.OUTPUT_MAX + 1},
        {"model_options": []},
        {"model_options": {"m": {"unknown": 1}}},
        {"model_options": {"m": {"context_window": 0}}},
        {"request_extra": []},
        {"shell_environment_policy": []},
        {"bash_timeout_s": 0},
        {"retry_budget_s": "1"},
        {"retry_budget_s": -1},
        {"retry_budget_s": True},
        {"retry_budget_s": float("inf")},
        {"retry_budget_s": float("nan")},
        {"request_max_retries": -1},
        {"stream_max_retries": 101},
        {"stream_idle_timeout_ms": 0},
        {"unbounded_connection_retries": "yes"},
        {"model": 5},
    ],
)
def test_validate_advanced_rejects_invalid_settings(values):
    with pytest.raises((connections.ConnectionRequestError, ValueError)):
        connections.validate_advanced(values)


@pytest.mark.parametrize("budget", [None, 0, 0.125, 100000])
def test_retry_budget_in_user_settings(budget, tmp_path):
    config.write_settings({"retry_budget_s": budget})
    assert config.new_config(tmp_path, interactive=True)["retry_budget_s"] == budget


@pytest.mark.parametrize("budget", [-1, True, float("inf"), "1"])
def test_invalid_retry_budget_in_user_settings(budget):
    config.write_settings({"retry_budget_s": budget})
    with pytest.raises(config.SettingsError, match="retry_budget_s"):
        config.read_settings()


def test_sync_connection_keeps_the_profile_when_flat_settings_are_absent():
    profile = {
        "name": "Work",
        "config": {"api_format": "openai-chat", "api_base": "https://work.example/v1", "model": "m"},
    }
    data = {"active_connection": "work", "connections": {"work": profile}}
    config.sync_connection(data)
    assert data["connections"]["work"]["config"] == profile["config"]
    data["api_format"] = "openai-responses"
    config.sync_connection(data)
    assert data["connections"]["work"]["config"]["api_format"] == "openai-responses"
