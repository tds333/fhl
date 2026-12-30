"""Snapshot repository edge paths: case sensitivity, git failures, planning and restore errors."""

import json
import os
import subprocess
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from fhl import snapshots


def make_snap(tmp_path):
    snap: Any = snapshots.Snapshots(tmp_path / "session", tmp_path / "work")
    snap.git_dir = tmp_path / "snapshots.git"
    snap.git_dir.mkdir(parents=True)
    snap.workdir = tmp_path / "work"
    snap.workdir.mkdir(parents=True)
    snap.index = tmp_path / "session" / "snapshots.json"
    snap.index.parent.mkdir(parents=True)
    snap.lock = __import__("threading").RLock()
    snap._held = 0
    snap._flocked = False
    snap._ignore_case = False
    snap._permanent_disabled = False
    snap._consecutive_timeouts = 0
    snap._locked = lambda: nullcontext()
    return snap


def test_ignores_case_paths(tmp_path, monkeypatch):
    missing = tmp_path / "missing"
    assert snapshots.ignores_case(missing) is False

    folder = tmp_path / "Folder"
    folder.mkdir()
    (folder / "123").write_text("x")
    real_lstat = os.lstat

    def same_stat(path):
        return SimpleNamespace(st_dev=1, st_ino=2)

    monkeypatch.setattr(snapshots.os, "lstat", same_stat)
    assert snapshots.ignores_case(folder) is True

    calls = []

    def own_error(path):
        calls.append(path)
        if len(calls) == 1:
            raise OSError("gone")
        return real_lstat(path)

    monkeypatch.setattr(snapshots.os, "lstat", own_error)
    assert snapshots.ignores_case(folder) is False

    def other_error(path):
        return real_lstat(path)

    monkeypatch.setattr(snapshots.os, "lstat", other_error)
    assert snapshots.ignores_case(folder) is False


def test_snapshot_git_error_paths(tmp_path, monkeypatch):
    snap = make_snap(tmp_path)
    lock = snap.git_dir / "index.lock"
    lock.write_text("x")
    snap._clear_stale_index_lock()
    assert not lock.exists()
    monkeypatch.setattr(Path, "unlink", lambda self, **k: (_ for _ in ()).throw(OSError("denied")))
    snap._clear_stale_index_lock()
    monkeypatch.undo()

    snap = make_snap(tmp_path / "a")
    monkeypatch.setattr(snapshots.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))
    with pytest.raises(snapshots.SnapshotError, match="git is not installed"):
        snap._git("status")
    assert snap._permanent_disabled

    snap = make_snap(tmp_path / "b")
    monkeypatch.setattr(
        snapshots.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("git", 1))
    )
    with pytest.raises(snapshots.SnapshotTimeout):
        snap._git("status")

    snap = make_snap(tmp_path / "c")
    monkeypatch.setattr(
        snapshots.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("git", 1))
    )
    snap._flocked = True
    with pytest.raises(snapshots.SnapshotTimeout):
        snap._git("status")

    snap = make_snap(tmp_path / "d")
    snap._borrow_objects()
    assert snap._nested_head("x") == ""

    snap = make_snap(tmp_path / "e")
    monkeypatch.setattr(snapshots.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stderr=b"bad"))
    with pytest.raises(snapshots.SnapshotError, match="bad"):
        snap._blob("oid")

    monkeypatch.setattr(snapshots.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("no git")))
    assert snap._merge(b"a", b"b", b"c") is None


def test_checkpoint_async_thread_failure(tmp_path, monkeypatch):
    from fhl import session

    session_dir = session.sessions_dir() / "s"
    (session_dir / ".state").mkdir(parents=True)
    snap = snapshots.Snapshots(session_dir, tmp_path)

    class BadThread:
        def __init__(self, *a, **k):
            pass

        def start(self):
            raise RuntimeError("cannot start")

    monkeypatch.setattr(snapshots.threading, "Thread", BadThread)
    with pytest.raises(RuntimeError, match="cannot start"):
        snap.checkpoint_async("label", lambda commit: None)


def test_plan_detects_overlapping_session_and_ignores_bad_entries(tmp_path):
    snap = make_snap(tmp_path)
    root = snap.index.parent.parent
    self_index = root / "mine" / "snapshots.json"
    self_index.parent.mkdir(parents=True, exist_ok=True)
    snap.index = self_index
    snap.workdir = root / "work"
    snap.workdir.mkdir(exist_ok=True)

    broken = root / "broken"
    broken.mkdir()
    (broken / "snapshots.json").write_text("not json", encoding="utf-8")

    different = root / "different"
    different.mkdir()
    (different / "snapshots.json").write_text("[]", encoding="utf-8")
    (different / "session_config.json").write_text(json.dumps({"workdir": str(root / "other")}), encoding="utf-8")

    same = root / "same"
    same.mkdir()
    (same / "snapshots.json").write_text(
        json.dumps([{"owner": "wrong", "commit": "c0", "time": 0, "end_time": 100}]), encoding="utf-8"
    )
    (same / "session_config.json").write_text(json.dumps({"workdir": str(snap.workdir)}), encoding="utf-8")

    overlap = root / "overlap"
    overlap.mkdir()
    (overlap / "snapshots.json").write_text(
        json.dumps([{"owner": "overlap", "commit": "other", "time": 5, "end_time": 30}]), encoding="utf-8"
    )
    (overlap / "session_config.json").write_text(json.dumps({"workdir": str(snap.workdir)}), encoding="utf-8")

    entries = [{"commit": "c1", "end": "e1", "time": 10, "end_time": 20}]
    with pytest.raises(snapshots.SnapshotError, match="Another session overlapped"):
        snap.plan(entries)


def other_session(root, name, recorded):
    d = root / name
    d.mkdir()
    (d / "snapshots.json").write_text(
        json.dumps([{"owner": name, "commit": "other", "time": 5, "end_time": 30}]), encoding="utf-8"
    )
    (d / "session_config.json").write_text(json.dumps({"workdir": None}), encoding="utf-8")
    (d / "session.json").write_text(json.dumps({"cwd": str(recorded)}), encoding="utf-8")
    return d


def test_plan_detects_overlap_when_the_other_session_has_no_workdir(tmp_path, monkeypatch):
    snap = make_snap(tmp_path)
    root = snap.index.parent.parent
    snap.index = root / "mine" / "snapshots.json"
    snap.index.parent.mkdir(parents=True)
    snap.workdir = root / "work"
    snap.workdir.mkdir(exist_ok=True)
    launch = root / "launch"
    launch.mkdir()
    monkeypatch.chdir(launch)  # not the folder the other session worked in
    other_session(root, "overlap", snap.workdir)

    entries = [{"commit": "c1", "end": "e1", "time": 10, "end_time": 20}]
    with pytest.raises(snapshots.SnapshotError, match="Another session overlapped"):
        snap.plan(entries)


def test_plan_ignores_other_session_without_workdir_in_a_different_recorded_folder(tmp_path, monkeypatch):
    snap = make_snap(tmp_path)
    root = snap.index.parent.parent
    snap.index = root / "mine" / "snapshots.json"
    snap.index.parent.mkdir(parents=True)
    snap.workdir = root / "work"
    snap.workdir.mkdir(exist_ok=True)
    monkeypatch.chdir(snap.workdir)  # the reader's cwd must not stand in for the other session's folder
    other_session(root, "elsewhere", root / "somewhere-else")

    snap._commit = lambda *a: "now"
    snap._git = lambda *a: ""
    entries = [{"commit": "c1", "end": "e1", "time": 10, "end_time": 20}]
    assert snap.plan(entries) == ("now", [])


def test_undo_restore_require_end_and_clear_dir(tmp_path):
    snap = make_snap(tmp_path)
    snap.entries = lambda: [{"commit": "c"}]
    snap.plan = lambda entries: None
    with pytest.raises(snapshots.SnapshotError, match="no recorded turn end"):
        snap.undo(require_end=True)

    snap.entries = list
    with pytest.raises(snapshots.SnapshotError, match="no longer in this session"):
        snap.restore_to("missing", require_end=True)

    target = snap.workdir / "folder"
    target.mkdir()
    (target / "f.txt").write_text("x")
    snap._clear_dir("folder")
    assert not target.exists()


def test_checkpoint_async_runs_under_the_given_lock(tmp_path):
    from fhl import session as session_module

    session_dir = session_module.sessions_dir() / "sl"
    (session_dir / ".state").mkdir(parents=True)
    snap = snapshots.Snapshots(session_dir, tmp_path)
    seen = []
    snap.checkpoint = lambda label: seen.append(label) or "commit"
    done = snap.checkpoint_async("label", lambda commit: seen.append(commit), lock=__import__("threading").Lock())
    assert done.wait(5)
    assert seen == ["label", "commit"]


def test_plan_ignores_a_non_overlapping_other_session(tmp_path):
    snap = make_snap(tmp_path)
    root = snap.index.parent.parent
    snap.index = root / "mine" / "snapshots.json"
    snap.index.parent.mkdir(parents=True)
    snap.workdir = root / "work"
    snap.workdir.mkdir(exist_ok=True)
    future = root / "future"
    future.mkdir()
    (future / "snapshots.json").write_text(
        json.dumps([{"owner": "future", "commit": "other", "time": 40, "end_time": 50}]), encoding="utf-8"
    )
    (future / "session_config.json").write_text(json.dumps({"workdir": str(snap.workdir)}), encoding="utf-8")
    snap._commit = lambda *a: "now"
    snap._git = lambda *a: ""
    entries = [{"commit": "c1", "end": "e1", "time": 10, "end_time": 20}]
    assert snap.plan(entries) == ("now", [])


def test_check_restore_checks_directories_and_multiple_changes(tmp_path):
    snap = make_snap(tmp_path)
    folder = snap.workdir / "folder"
    folder.mkdir()
    (folder / "inside.txt").write_text("x", encoding="utf-8")
    (snap.workdir / "other.txt").write_text("y", encoding="utf-8")
    snap._check_restore([("M", "folder"), ("M", "folder/inside.txt"), ("M", "other.txt")])


def test_git_error_status_and_invalid_other_session_files(tmp_path, monkeypatch):
    snap = make_snap(tmp_path)
    monkeypatch.setattr(
        snapshots.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stderr=b"fatal", stdout=b"")
    )
    with pytest.raises(snapshots.SnapshotError, match="fatal"):
        snap._git("status")

    root = snap.index.parent.parent
    snap.index = root / "mine" / "snapshots.json"
    snap.index.parent.mkdir(parents=True)
    snap.workdir = root / "work"
    snap.workdir.mkdir(exist_ok=True)
    bad_config = root / "bad-config"
    bad_config.mkdir()
    (bad_config / "snapshots.json").write_text("[]", encoding="utf-8")
    (bad_config / "session_config.json").write_text("not json", encoding="utf-8")
    snap._commit = lambda *a: "now"
    snap._git = lambda *a: ""
    entries = [{"commit": "c1", "end": "e1", "time": 10, "end_time": 20}]
    assert snap.plan(entries) == ("now", [])


def test_check_restore_directory_walk_and_cached_parent(tmp_path):
    snap = make_snap(tmp_path)
    folder = snap.workdir / "folder"
    nested = folder / "inside"
    nested.mkdir(parents=True)
    (nested / "file.txt").write_text("x", encoding="utf-8")
    snap._check_restore([("M", "folder/inside/file.txt"), ("M", "folder")])


def test_check_restore_walks_parents_to_the_root_when_the_path_is_outside_the_workdir(tmp_path, monkeypatch):
    # check_within normally guarantees the path is under the workdir; bypassing it covers the loop's walk to root.
    snap = make_snap(tmp_path)
    monkeypatch.setattr(snapshots.safepath, "check_within", lambda root, target: target)
    snap._check_restore([("M", str(tmp_path / "outside"))])


def test_git_env_retries_when_the_environment_changes_mid_copy(monkeypatch):
    class RacingEnv:
        calls = 0

        def items(self):
            self.calls += 1
            if self.calls == 1:

                def broken():
                    yield ("GIT_DIR", "/tmp/other")
                    raise KeyError("PYTEST_CURRENT_TEST")

                return broken()
            return {"PATH": "/bin", "GIT_DIR": "/tmp/other"}.items()

    env = RacingEnv()
    monkeypatch.setattr(snapshots, "os", SimpleNamespace(environ=env))
    assert snapshots._git_env() == {"PATH": "/bin"}
    assert env.calls == 2


def test_git_env_gives_up_when_the_environment_never_settles(monkeypatch):
    class RacingEnv:
        def items(self):
            raise RuntimeError("changed during iteration")

    monkeypatch.setattr(snapshots, "os", SimpleNamespace(environ=RacingEnv()))
    with pytest.raises(RuntimeError, match="kept changing"):
        snapshots._git_env()


@pytest.mark.parametrize("raw", ['{"a": 1}', "[1]", '[{"commit": "c"}, "x"]'])
def test_entries_ignores_a_malformed_snapshot_index(tmp_path, raw):
    snap = make_snap(tmp_path)
    snap.index.write_text(raw, encoding="utf-8")
    assert snap.entries() == []


def test_workdir_reports_a_non_object_session_config(tmp_path, monkeypatch):
    from fhl import snapshot_gc
    from fhl.runtime import sessionconfig

    folder = tmp_path / "session"
    folder.mkdir()
    (folder / "session_config.json").write_text("[]", encoding="utf-8")
    monkeypatch.setattr(sessionconfig, "read", lambda d: (_ for _ in ()).throw(ValueError("not an object")))
    with pytest.raises(ValueError, match="not an object"):
        snapshot_gc._workdir(folder)


def test_checkpoint_ignores_a_sibling_session_with_a_non_object_config(tmp_path):
    from fhl import session

    store = snapshots.Snapshots(session.create(tmp_path, interactive=True), tmp_path)
    other = session.sessions_dir() / "broken"
    other.mkdir(parents=True)
    (other / "snapshots.json").write_text(
        json.dumps([{"owner": "broken", "commit": "c", "time": 0, "end_time": 1, "end": "c"}]),
        encoding="utf-8",
    )
    (other / "session_config.json").write_text("[]", encoding="utf-8")
    assert store.checkpoint("initial")


def test_plan_skips_a_session_with_a_non_object_config(tmp_path):
    from fhl import session

    work = tmp_path / "work"
    work.mkdir()
    store = snapshots.Snapshots(session.create(work, interactive=True), work)
    start = store.checkpoint("initial")
    assert start is not None
    diff = store.diff(start)
    store.finish(start, diff["to"])
    other = session.sessions_dir() / "broken"
    other.mkdir()
    (other / "snapshots.json").write_text("[]", encoding="utf-8")
    (other / "session_config.json").write_text("[]", encoding="utf-8")
    malformed = session.sessions_dir() / "malformed"
    malformed.mkdir()
    (malformed / "snapshots.json").write_text(json.dumps([1]), encoding="utf-8")
    (malformed / "session_config.json").write_text(json.dumps({"workdir": str(work)}), encoding="utf-8")
    mapping = session.sessions_dir() / "mapping"
    mapping.mkdir()
    (mapping / "snapshots.json").write_text("{}", encoding="utf-8")
    (mapping / "session_config.json").write_text(json.dumps({"workdir": str(work)}), encoding="utf-8")
    assert store.plan(store.entries()) is not None


def test_workdir_rejects_a_malformed_recorded_session(tmp_path):
    from fhl import snapshot_gc

    folder = tmp_path / "session"
    folder.mkdir()
    (folder / "session_config.json").write_text("{}", encoding="utf-8")
    (folder / "session.json").write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown original working directory"):
        snapshot_gc._workdir(folder)


def test_warm_index_lock_is_cleared_as_stale(tmp_path):
    snap = make_snap(tmp_path)
    (snap.git_dir / "warm-index.lock").write_text("", encoding="utf-8")
    snap._clear_stale_index_lock()
    assert not (snap.git_dir / "warm-index.lock").exists()


def test_copy_bounded_skips_a_file_that_vanished(tmp_path):
    snap = make_snap(tmp_path)
    source = snap.workdir / "vanished"
    source.write_text("hi", encoding="utf-8")
    info = source.stat()
    source.unlink()
    assert snap._copy_bounded(source, snap.git_dir / "out", info, 100) is None
