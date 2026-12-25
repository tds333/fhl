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
    snap: Any = object.__new__(snapshots.Snapshots)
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
    snap._has_commit("x")

    snap._git = lambda *args: "gone\0big/\0"
    assert snap._leave_out_large() == ["big/"]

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
    (different / "config.json").write_text(json.dumps({"workdir": str(root / "other")}), encoding="utf-8")

    same = root / "same"
    same.mkdir()
    (same / "snapshots.json").write_text(
        json.dumps([{"owner": "wrong", "commit": "c0", "time": 0, "end_time": 100}]), encoding="utf-8"
    )
    (same / "config.json").write_text(json.dumps({"workdir": str(snap.workdir)}), encoding="utf-8")

    overlap = root / "overlap"
    overlap.mkdir()
    (overlap / "snapshots.json").write_text(
        json.dumps([{"owner": "overlap", "commit": "other", "time": 5, "end_time": 30}]), encoding="utf-8"
    )
    (overlap / "config.json").write_text(json.dumps({"workdir": str(snap.workdir)}), encoding="utf-8")

    entries = [{"commit": "c1", "end": "e1", "time": 10, "end_time": 20}]
    with pytest.raises(snapshots.SnapshotError, match="Another session overlapped"):
        snap.plan(entries)


def other_session(root, name, recorded):
    d = root / name
    d.mkdir()
    (d / "snapshots.json").write_text(
        json.dumps([{"owner": name, "commit": "other", "time": 5, "end_time": 30}]), encoding="utf-8"
    )
    (d / "config.json").write_text(json.dumps({"workdir": None}), encoding="utf-8")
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
    with pytest.raises(snapshots.SnapshotError, match="no recorded turn end"):
        snap.restore_to("missing", require_end=True)

    target = snap.workdir / "folder"
    target.mkdir()
    (target / "f.txt").write_text("x")
    snap._clear_dir("folder")
    assert not target.exists()
