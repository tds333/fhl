"""The workbench helpers still used by the runtime: path checks, settings validation and Git reads."""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from fhl import attachments, workbench


def test_require_workbench_error_carries_status_and_code():
    with pytest.raises(workbench.WorkbenchError) as got:
        workbench.require(False, "nope", 409)
    assert str(got.value) == "nope" and got.value.status == 409 and got.value.code == "workbench"




@pytest.mark.parametrize("value", [
    "https://example.com/v1/",
    "http://127.0.0.1:8080/",
    "http://localhost/",
    "http://[::1]/v1",
])
def test_endpoint_accepts_valid_urls_and_strips_trailing_slash(value):
    assert workbench.endpoint(value) == value.rstrip("/")


@pytest.mark.parametrize("value", [
    None, 1, "not a url", "http://example.com", "https://user:pass@example.com",
    "https://example.com/?x=1", "https://example.com/#frag", "ftp://example.com",
    "http://[broken",
])
def test_endpoint_rejects_invalid_urls(value):
    with pytest.raises(workbench.WorkbenchError):
        workbench.endpoint(value)


@pytest.mark.parametrize("values", [
    {"compaction": {"enabled": True}},
    {"api_base": "https://example.com"},
    {"gateway": {"api_base": "https://gw.example", "anthropic_api_base": "https://gw.example",
                 "accounts": {}}},
    {"gateway": {"api_base": "http://127.0.0.1:9", "api_key_env": "GW_KEY", "accounts": {"gw-": "team"}}},
    {"provider": "openai-chat"},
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
    {"retry_budget_s": 86400},
    {"request_max_retries": 0},
    {"stream_max_retries": 100},
    {"stream_idle_timeout_ms": 1},
    {"unbounded_connection_retries": True},
    {"model": "gpt"},
    {"provider": None},
])
def test_validate_advanced_accepts_supported_settings(values):
    workbench.validate_advanced(values)


@pytest.mark.parametrize("values", [
    {"compaction": {"enabled": "yes"}},
    {"api_base": "http://example.com"},
    {"gateway": []},
    {"gateway": {"api_base": "https://gw.example", "unknown": 1}},
    {"gateway": {"api_base": "https://gw.example", "accounts": []}},
    {"gateway": {"api_base": "https://gw.example", "accounts": {"a": 1}}},
    {"gateway": {"api_base": "https://gw.example", "api_key_env": "bad-name"}},
    {"provider": "unknown"},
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
    {"request_max_retries": -1},
    {"stream_max_retries": 101},
    {"stream_idle_timeout_ms": 0},
    {"unbounded_connection_retries": "yes"},
    {"model": 5},
])
def test_validate_advanced_rejects_invalid_settings(values):
    with pytest.raises((workbench.WorkbenchError, ValueError)):
        workbench.validate_advanced(values)



def test_run_maps_timeouts_missing_programs_and_failures(monkeypatch):
    class Failed:
        returncode = 1
        stdout = ""
        stderr = "failure detail"

    monkeypatch.setattr(workbench.subprocess, "run", lambda *a, **k: Failed())
    with pytest.raises(workbench.WorkbenchError, match="failure detail") as got:
        workbench.run(Path("."), ["git", "status"])
    assert got.value.status == 409

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 1)

    monkeypatch.setattr(workbench.subprocess, "run", timeout)
    with pytest.raises(workbench.WorkbenchError, match="timed out") as got:
        workbench.run(Path("."), ["git"])
    assert got.value.status == 409

    def missing(*args, **kwargs):
        raise OSError("not found")

    monkeypatch.setattr(workbench.subprocess, "run", missing)
    with pytest.raises(workbench.WorkbenchError, match="Could not start git") as got:
        workbench.run(Path("."), ["git"])
    assert got.value.status == 409

    monkeypatch.setattr(workbench.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout="ok" * 1_000_000, stderr=""))
    assert len(workbench.run(Path("."), ["git"])) == 1_000_000
