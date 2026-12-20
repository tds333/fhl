"""The human-side workbench helpers: path checks, settings validation, Git reads, and actions without a browser."""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from fhl import attachments, session, workbench
from fhl import config as fhl_config
from fhl.runtime import auth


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


def test_inventory_skips_symlinks_and_counts_regular_files(tmp_path):
    root = tmp_path / "folder"
    root.mkdir()
    (root / "a.txt").write_bytes(b"1234")
    (root / "b.txt").write_bytes(b"12")
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"ignored")
    (root / "link.txt").symlink_to(outside)
    directory = root / "sub"
    directory.mkdir()
    (directory / "c.txt").write_bytes(b"123")
    assert workbench.inventory(root) == (9, 3, False)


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


def test_parse_mcp_splits_commands_and_validates_assignments():
    argv, env = workbench.parse_mcp("npx -y server --flag 'a b'", "A=1 B=two=parts")
    assert argv == ["npx", "-y", "server", "--flag", "a b"]
    assert env == {"A": "1", "B": "two=parts"}
    with pytest.raises(workbench.WorkbenchError, match="Check the quotes"):
        workbench.parse_mcp("bad 'quote", "")
    with pytest.raises(workbench.WorkbenchError, match="NAME=VALUE"):
        workbench.parse_mcp("tool", "NOVALUE =x")


def test_scripts_are_saved_per_project_and_validated():
    assert workbench.scripts(None) == []
    assert workbench.scripts("/missing") == []
    saved = workbench.save_scripts("/project", [
        {"name": " test ", "command": " pytest -q ", "setup": 1},
        {"name": "lint", "command": "ruff check"},
    ])
    assert saved == [
        {"name": "test", "command": "pytest -q", "setup": True},
        {"name": "lint", "command": "ruff check", "setup": False},
    ]
    assert workbench.scripts("/project") == saved
    assert workbench.save_scripts("/project", []) == []
    assert workbench.scripts("/project") == []
    with pytest.raises(workbench.WorkbenchError, match="up to 30"):
        workbench.save_scripts("/project", [{}] * 31)
    for bad in ([1], [{"name": "", "command": "x"}], [{"name": "x", "command": ""}],
                [{"name": "x" * 61, "command": "x"}], [{"name": "x", "command": "a\nb"}]):
        with pytest.raises(workbench.WorkbenchError):
            workbench.save_scripts("/project", bad)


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


def test_all_records_and_locked_track_real_sessions(tmp_path):
    d = session.create(tmp_path, interactive=True)
    records = workbench.all_records()
    assert any(r["id"] == d.name and r["trash"] is False for r in records)
    trashed = session.trash(d)
    assert any(r["id"] == d.name and r["trash"] is True for r in workbench.all_records(True))
    assert not any(r["id"] == d.name for r in workbench.all_records())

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
    assert trashed.is_dir()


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


def test_git_repository_reads_status_log_worktrees_and_root(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    (repo / "file.txt").write_text("one\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "file.txt"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "first"], check=True)
    (repo / "file.txt").write_text("two\n", encoding="utf-8")
    (repo / "new.txt").write_text("new\n", encoding="utf-8")
    monkeypatch.chdir(repo)
    assert workbench.git_root(repo) == repo.resolve()
    status = workbench.git_status(repo)
    assert status["branch"] == "main"
    assert status["root"] == str(repo.resolve())
    assert status["remotes"] == [] and status["push_to"] == ""
    assert any(row["path"] == "file.txt" and row["worktree"] == "M" for row in status["files"])
    assert any(row["path"] == "new.txt" for row in status["files"])
    assert "first" in status["log"]
    assert status["worktrees"][0]["worktree"] == str(repo)
    assert workbench.git_status(repo)["stashes"] == []


def test_workbench_get_and_post_actions_with_fake_hub(tmp_path, monkeypatch):
    fhl_config.save_setting("model", "keep-me")
    fhl_config.save_setting("project_scripts", {"/project": [{"name": "old", "command": "echo old"}]})
    work = tmp_path / "work"
    work.mkdir()
    (work / "a.txt").write_text("hello", encoding="utf-8")
    (work / "data.csv").write_text("\ufeffname,value\nx,1\n", encoding="utf-8")
    (work / "bad.csv").write_bytes(b"\xff\xfe\x00")
    sdir = tmp_path / "session"
    sdir.mkdir()

    class Controller:
        def __init__(self):
            self.dir = sdir
            self.cwd = work
            self.agent = SimpleNamespace(cfg={"workdir": str(work)})
            self.busy = False
            self.doing = None
            self.asked_at = None
            self.elsewhere_since = None
            self.idle_calls = 0
            self.doing = None

        def idle(self):
            self.idle_calls += 1

    controller = Controller()

    class Hub:
        def __init__(self):
            self.cwd = tmp_path
            self.build = "build-id"
            self.controllers = {"sid": controller}
            self.listed = []
            self.projects_called = []

        def busy(self):
            return False

        def controller(self, sid):
            return self.controllers[sid]

        def listed_sessions(self):
            return []

        def row(self, s):
            return {}

        def credentials(self):
            return [{"id": "chatgpt", "name": "ChatGPT", "present": True}]

        def projects(self, cwd, limit=100):
            self.projects_called.append((cwd, limit))
            return [{"path": str(work)}]

        def list_project(self, path, trust):
            self.listed.append((path, trust))

        def close(self):
            pass

    hub = Hub()
    wb = workbench.Workbench(hub)
    monkeypatch.setattr(workbench.limits, "read", lambda service, fresh=False: {
        "state": "ok", "plan": "plus", "windows": [], "fresh": fresh})
    assert wb.get("state", {}) == {}
    assert wb.post("state", {"changes": {"folded": "yes"}, "client": "c", "seq": 1}) == {"ok": True}
    assert workbench.workbench_state.read() == {"folded": "yes"}

    health = wb.get("health", {})
    assert health["build"] == "build-id" and health["config_ok"] is True
    assert health["terminals"] == 0 and health["ui_bytes"] > 0
    assert wb.get("limits", {"fresh": "1"})["items"][0]["fresh"] is True
    assert wb.get("model-metadata", {"model": "m"})["model"] == "m"
    with pytest.raises(workbench.WorkbenchError):
        wb.get("model-metadata", {"model": 5})
    assert wb.get("advanced", {})["values"]["model"] == "keep-me"
    assert wb.get("skills", {}) == {"items": []}
    assert wb.get("trash", {})["items"] == []
    assert wb.get("workspaces", {})["items"] == []
    assert wb.get("scripts", {"folder": str(work)})["items"] == []
    assert wb.post("scripts", {"folder": str(work), "items": [{"name": "run", "command": "echo hi"}]}) == {
        "items": [{"name": "run", "command": "echo hi", "setup": False}]}
    assert wb.get("scripts", {"folder": str(work)})["items"][0]["name"] == "run"

    files = wb.get("files", {"session": "sid"})
    assert any(row["name"] == "a.txt" for row in files["items"])
    csv_data = wb.get("csv", {"session": "sid", "path": "data.csv"})
    assert csv_data["rows"] == [["name", "value"], ["x", "1"]]
    with pytest.raises(workbench.WorkbenchError, match="UTF-8"):
        wb.get("csv", {"session": "sid", "path": "bad.csv"})
    with pytest.raises(workbench.WorkbenchError, match="Not found"):
        wb.get("missing", {"session": "sid"})
    with pytest.raises(workbench.WorkbenchError, match="Open or create"):
        wb.get("files", {})

    assert wb.post("endpoint-key", {"name": "MY_KEY", "key": " secret "}) == {"ok": True}
    assert auth.Store().api_keys()["MY_KEY"] == "secret"
    assert wb.post("endpoint-key", {"name": "MY_KEY", "key": None}) == {"ok": True}
    assert "MY_KEY" not in auth.Store().api_keys()
    with pytest.raises(workbench.WorkbenchError, match="uppercase"):
        wb.post("endpoint-key", {"name": "bad", "key": "x"})

    assert wb.post("advanced", {"values": {"bash_timeout_s": 5, "model": None}}) == {"ok": True}
    assert fhl_config.load_settings()["bash_timeout_s"] == 5
    with pytest.raises(workbench.WorkbenchError, match="Unknown advanced"):
        wb.post("advanced", {"values": {"secret": "x"}})
    with pytest.raises(workbench.WorkbenchError):
        wb.post("advanced", {"values": {"bash_timeout_s": 0}})

    skill = wb.post("skill", {"name": "demo", "text": "# skill\n"})
    assert skill == {"ok": True}
    assert (auth.config_home() / "skills" / "demo" / "SKILL.md").read_text() == "# skill\n"
    assert wb.get("skills", {})["items"][0]["name"] == "demo"
    with pytest.raises(workbench.WorkbenchError, match="Confirm replacement"):
        wb.post("skill", {"name": "demo", "text": "changed"})
    assert wb.post("skill", {"name": "demo", "text": "changed", "replace": True}) == {"ok": True}
    with pytest.raises(workbench.WorkbenchError, match="Confirm removal"):
        wb.post("skill", {"name": "demo", "remove": True})
    assert wb.post("skill", {"name": "demo", "remove": True, "confirm": True}) == {"ok": True}
    with pytest.raises(workbench.WorkbenchError, match="skill name"):
        wb.post("skill", {"name": "bad/name", "text": "x"})

    calls = []
    monkeypatch.setattr(workbench, "run", lambda cwd, args: calls.append((cwd, args)) or "ok")
    assert wb.post("open-folder", {"session": "sid"}) == {"ok": True}
    assert calls[-1][0] == work and calls[-1][1][0] == "xdg-open"
    assert wb.post("editor", {"session": "sid", "path": "a.txt", "editor": "code", "line": 7}) == {"ok": True}
    assert calls[-1][1] == ["code", "--goto", f"{(work / 'a.txt').resolve()}:7"]
    with pytest.raises(workbench.WorkbenchError, match="supported editor"):
        wb.post("editor", {"session": "sid", "editor": "vim"})

    destination = tmp_path / "copy.txt"
    assert wb.post("save-as", {"session": "sid", "path": "a.txt", "destination": str(destination)}) == {
        "path": str(destination)}
    assert destination.read_text() == "hello"
    with pytest.raises(workbench.WorkbenchError, match="already exists"):
        wb.post("save-as", {"session": "sid", "path": "a.txt", "destination": str(destination)})
    with pytest.raises(workbench.WorkbenchError, match="absolute"):
        wb.post("save-as", {"session": "sid", "path": "a.txt", "destination": "relative"})
    with pytest.raises(workbench.WorkbenchError, match="outside the source"):
        wb.post("save-as", {"session": "sid", "path": ".",
                            "destination": str(work / "inside.txt")})

    # terminal actions use the real Terminal class replaced by a stub
    class FakeTerminal:
        def __init__(self, cwd, owner):
            self.id, self.cwd, self.owner = "term1", str(cwd), owner
            self.name = ""
            self.process = SimpleNamespace(poll=lambda: None)
            self.written, self.resized, self.closed = [], [], False

        def read(self, after=0):
            return {"id": self.id, "output": "ready"}

        def write(self, text):
            self.written.append(text)

        def resize(self, rows, cols):
            self.resized.append((rows, cols))

        def close(self):
            self.closed = True

    monkeypatch.setattr(workbench, "Terminal", FakeTerminal)
    started = wb.post("terminal", {"session": "sid", "action": "start", "command": "echo hi", "name": "n" * 70})
    assert started == {"id": "term1", "output": "ready"}
    assert wb.post("terminal", {"session": "sid", "action": "input", "id": "term1", "text": "x"}) == {"ok": True}
    assert wb.post("terminal", {"session": "sid", "action": "resize", "id": "term1", "rows": 40,
                                "cols": 120}) == {"ok": True}
    assert wb.post("terminal", {"session": "sid", "action": "close", "id": "term1"}) == {"ok": True}
    with pytest.raises(workbench.WorkbenchError, match="No such terminal"):
        wb.post("terminal", {"session": "sid", "action": "input", "id": "term1", "text": "x"})

    # trash restore/purge and workspace cleanup
    fake = session.create(work, interactive=True)
    trashed = session.trash(fake)
    assert wb.post("restore", {"id": trashed.name}) == {"id": trashed.name}
    restored = session.sessions_dir() / trashed.name
    assert restored.is_dir()
    fake2 = session.create(work, interactive=True)
    trashed2 = session.trash(fake2)
    assert wb.post("purge", {"id": trashed2.name, "confirm": trashed2.name}) == {"ok": True}
    assert not trashed2.exists()
    with pytest.raises(workbench.WorkbenchError):
        wb.post("purge", {"id": "missing", "confirm": "missing"})

    workspace = auth.data_home() / "workspaces" / "ws1"
    workspace.mkdir(parents=True)
    assert wb.post("cleanup", {"id": "ws1", "confirm": "ws1"}) == {"ok": True}
    assert not workspace.exists()
    assert wb.post("limits-install", {"confirm": True, "service": "unknown"}) == {
        "ok": False, "detail": "Nothing to install for this service."}

    # invalid config repair renames the broken file and writes an empty config
    fhl_config.settings_path().write_text("{broken", encoding="utf-8")
    assert wb.config_problem() is not None
    got = wb.post("repair-config", {"confirm": True})
    assert got["backup"].startswith(str(fhl_config.settings_path().parent))
    assert wb.config_problem() is None
    wb.close()
    assert controller.idle_calls > 0
