"""Snapshot failures and races leave files and recorded history intact."""

import threading
from types import SimpleNamespace

import pytest
from test_snapshots_edges import make_snap

from fhl import session, snapshots


def test_failed_warm_index_reuse_discards_cached_index(tmp_path):
    snap = make_snap(tmp_path)
    cached = snap.git_dir / "warm-index"
    cached.write_text("old index")
    snap._git = lambda *a, **kw: (_ for _ in ()).throw(snapshots.SnapshotError("git failed"))
    assert snap._reuse_index() is None
    assert not cached.exists()


def test_restore_requiring_end_rejects_unfinished_checkpoint(tmp_path):
    snap = make_snap(tmp_path)
    snap.entries = lambda: [{"commit": "checkpoint"}]
    snap.plan = lambda entries: None
    with pytest.raises(snapshots.SnapshotError, match="no recorded turn end"):
        snap.restore_to("checkpoint", require_end=True)


def test_missing_removed_path_does_not_hide_blocking_file(tmp_path):
    target = tmp_path / "file"
    target.write_text("keep")
    assert snapshots.Snapshots._in_the_way(tmp_path, target, [tmp_path / "already-removed"]) == "blocked"
    assert target.read_text() == "keep"


def test_checkpoint_that_expires_after_commit_does_not_publish_entry(tmp_path):
    snap = make_snap(tmp_path)
    gate = snapshots.CheckpointGate(snap, lambda _: None)
    snap._worker = SimpleNamespace(gate=gate)

    def commit(*args, **kwargs):
        gate.expired = True
        return "commit"

    snap._commit = commit
    snap.entries = list
    assert snap.checkpoint("edit") is None
    assert not snap.index.exists()


def test_async_checkpoint_expired_before_work_does_not_run(tmp_path):
    session_dir = session.sessions_dir() / "blocked"
    (session_dir / ".state").mkdir(parents=True)
    snap = snapshots.Snapshots(session_dir, tmp_path)
    calls = []
    snap.checkpoint = lambda label: calls.append(label)
    start = threading.Event()
    done = threading.Event()
    gate = snap.checkpoint_async("edit", lambda commit: (calls.append(commit), done.set()), after=start)
    with gate.lock:
        gate.expired = True
    start.set()
    assert done.wait(5)
    assert calls == [None]


def test_wait_after_checkpoint_committed_does_not_disable_snapshots(monkeypatch):
    saved = SimpleNamespace(disabled=None)
    gate = snapshots.CheckpointGate(saved, lambda _: None)
    gate.committed = True
    monkeypatch.setattr(snapshots.time, "monotonic", lambda: 10)
    gate.deadline = 9
    assert gate.wait(0)
    assert not gate.expired and saved.disabled is None


def test_disabled_store_is_not_warmed(monkeypatch, tmp_path):
    class DisabledStore:
        disabled = "disabled"
        git_dir = tmp_path / "store" / "git"

        def __init__(self, *args):
            pass

    monkeypatch.setattr(snapshots, "_Store", DisabledStore)
    thread = snapshots.warm_async(tmp_path / "work")
    thread.join(5)
    assert not thread.is_alive()
    assert not (tmp_path / "store").exists()


def test_warmup_does_not_stage_if_other_process_created_head(monkeypatch, tmp_path):
    from contextlib import contextmanager

    work = tmp_path / "work"
    work.mkdir()
    git_dir = tmp_path / "other" / "store" / "git"
    git_dir.mkdir(parents=True)
    staged = []

    class Store:
        disabled = None

        def __init__(self, *args):
            self.git_dir = git_dir

        @contextmanager
        def _locked(self, *, blocking):
            assert not blocking
            (git_dir / "HEAD").write_text("created by another process")
            yield

        def _stage(self, *, warm):
            staged.append(warm)

    monkeypatch.setattr(snapshots, "_Store", Store)
    monkeypatch.setattr(session, "trust", lambda _: True)
    thread = snapshots.warm_async(work)
    thread.join(5)
    assert not thread.is_alive()
    assert (git_dir / "HEAD").exists() and staged == []
