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


def test_read_json_handles_valid_invalid_missing_and_non_object(tmp_path):
    path = tmp_path / "a.json"
    path.write_text('{"x": 1}', encoding="utf-8")
    assert workbench.read_json(path) == {"x": 1}
    path.write_text("[1, 2]", encoding="utf-8")
    assert workbench.read_json(path) == {}
    path.write_text("not json", encoding="utf-8")
    assert workbench.read_json(path) == {}
    assert workbench.read_json(tmp_path / "missing.json") == {}


def test_inside_checks_traversal_controls_and_existence(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "file.txt").write_text("x", encoding="utf-8")
    assert workbench.inside(root, "file.txt") == (root / "file.txt").resolve()
    assert workbench.inside(root, ".") == root.resolve()
    with pytest.raises(workbench.WorkbenchError, match="Invalid path"):
        workbench.inside(root, "bad\nname")
    with pytest.raises(workbench.WorkbenchError, match="outside") as got:
        workbench.inside(root, "../outside")
    assert got.value.status == 403
    with pytest.raises(workbench.WorkbenchError, match="no longer exists") as got:
        workbench.inside(root, "missing")
    assert got.value.status == 404
    assert workbench.inside(root, "new.txt", exists=False) == (root / "new.txt").resolve()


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


def test_locked_tracks_real_session_locks(tmp_path):
    fcntl = pytest.importorskip("fcntl")
    folder = tmp_path / "locked"
    (folder / ".state").mkdir(parents=True)
    lock_file = folder / ".state" / "session.lock"
    lock_file.write_text("")
    assert not workbench.locked(folder)
    with lock_file.open("r") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert workbench.locked(folder)
        fcntl.flock(stream, fcntl.LOCK_UN)
    assert not workbench.locked(folder)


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


def test_filters_and_no_filters_parse_git_config(monkeypatch):
    monkeypatch.setattr(workbench.subprocess, "run", lambda *a, **k: SimpleNamespace(
        stdout="filter.foo.clean\n\0filter.bar.process\0filter.x.y.z\0other.key\0"))
    assert workbench.filters(Path(".")) == ["bar", "foo", "x.y"]
    args = workbench.no_filters(["foo"])
    assert args == ["-c", "filter.foo.clean=", "-c", "filter.foo.smudge=",
                    "-c", "filter.foo.process=", "-c", "filter.foo.required=false"]

    def fail(*args, **kwargs):
        raise OSError("no git")

    monkeypatch.setattr(workbench.subprocess, "run", fail)
    assert workbench.filters(Path(".")) == []


def test_status_rows_parses_renames_and_filter_markers(monkeypatch):
    responses = iter([
        " M a.txt\0R  new.txt\0old.txt\0?? b.txt\0",
        "a.txt\0filter\0x\0b.txt\0filter\0y\0",
    ])
    monkeypatch.setattr(workbench, "read_git", lambda *a, **k: next(responses))
    rows = workbench.status_rows(Path("."), ["x", "y"])
    assert rows == [
        {"index": " ", "worktree": "M", "path": "a.txt", "from": None, "unchecked": True},
        {"index": "R", "worktree": " ", "path": "new.txt", "from": "old.txt", "unchecked": False},
        {"index": "?", "worktree": "?", "path": "b.txt", "from": None, "unchecked": False},
    ]
    monkeypatch.setattr(workbench, "read_git", lambda *a, **k: " M c.txt\0")
    assert workbench.status_rows(Path("."), []) == [
        {"index": " ", "worktree": "M", "path": "c.txt", "from": None}]


def test_push_target_reads_git_configuration(monkeypatch):
    config = {"branch.main.remote": "origin", "branch.main.merge": "refs/heads/main"}
    monkeypatch.setattr(workbench, "read_git", lambda root, *args, **kwargs: (
        config.get(args[-1], "") + "\n" if args[:2] == ("config", "--get") else ""))
    assert workbench.push_target(Path("."), "main", []) == ("origin", "refs/heads/main")
    monkeypatch.setitem(config, "branch.main.pushRemote", "mirror")
    assert workbench.push_target(Path("."), "main", []) == ("mirror", "refs/heads/main")
    assert workbench.push_target(Path("."), "", []) is None
    assert workbench.push_target(Path("."), "-bad", []) is None
    assert workbench.push_target(Path("."), "feature", []) is None


def test_git_root_finds_the_repository_root(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    nested = repo / "a" / "b"
    nested.mkdir(parents=True)
    assert workbench.git_root(nested) == repo.resolve()
