"""The store is a bounded undo history, not a second working copy of downloads."""

from __future__ import annotations

import os
import shutil
import time

import pytest

from fhl import cli, session, snapshots
from fhl.snapshots import Snapshots


@pytest.fixture
def store(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    return Snapshots(session.create(work, interactive=True), work)


def finish(store, start):
    diff = store.diff(start)
    store.finish(start, diff["to"])
    return diff


def test_growing_file_is_not_a_deletion_even_when_forced(store, monkeypatch):
    monkeypatch.setattr(snapshots, "MAX_FILE_BYTES", 10)
    movie, note = store.workdir / "video.bin", store.workdir / "note"
    movie.touch()
    note.write_text("before")
    start = store.checkpoint("download")
    movie.write_bytes(b"x" * 11)
    note.write_text("after")
    diff = finish(store, start)
    assert [f["path"] for f in diff["files"]] == ["note"] and "video.bin" not in diff["patch"]
    assert not store._git("ls-tree", diff["to"], "--", "video.bin")
    movie.write_bytes(b"y" * 20)
    assert store.restore_paths(start, ["video.bin"]) == []
    assert store.undo(require_end=True, force=True)[1] == [("M", "note")]
    assert movie.read_bytes() == b"y" * 20 and note.read_text() == "before"


def test_downloads_are_excluded_but_an_ordinary_document_is_saved(store):
    for name in ["video.part", "file.crdownload", "file.download"]:
        (store.workdir / name).touch()
    (store.workdir / "data.csv").write_bytes(b"a" * 1_500_000)
    start = store.checkpoint("initial")
    assert store._git("ls-tree", "--name-only", start).splitlines() == ["data.csv"]
    assert snapshots.MAX_FILE_BYTES == 10 * 1024**2 and snapshots.MAX_TURN_BYTES == 100 * 1024**2


def test_growth_during_add_cannot_write_a_large_blob(store, monkeypatch):
    monkeypatch.setattr(snapshots, "MAX_FILE_BYTES", 10)
    path = store.workdir / "new"
    path.touch()
    run = store._git

    def race(*args, **kwargs):
        if args[0] == "add":
            path.write_bytes(b"x" * 500)
        return run(*args, **kwargs)

    monkeypatch.setattr(store, "_git", race)
    assert store.checkpoint("growing") and path.stat().st_size == 500
    objects = run("cat-file", "--batch-all-objects", "--batch-check=%(objecttype) %(objectsize)")
    assert all(int(size) <= 10 for kind, size in map(str.split, objects.splitlines()) if kind == "blob")
    finish(store, store.entries()[-1]["commit"])
    store.undo()
    assert path.stat().st_size == 500


def test_budget_failure_does_not_publish_a_partial_checkpoint(store, monkeypatch):
    monkeypatch.setattr(snapshots, "MAX_TURN_BYTES", 10)
    for name in ["a", "b"]:
        (store.workdir / name).write_text("123456")
    assert store.checkpoint("too much") is None and not store.entries()
    assert "budget" in store.disabled
    (store.workdir / "b").unlink()
    assert store.checkpoint("small")
    (store.workdir / "b").write_text("654321")
    assert store.checkpoint("only six new bytes")


def test_no_new_snapshot_when_disk_space_is_low(store, monkeypatch):
    monkeypatch.setattr(snapshots, "MIN_FREE_BYTES", 10**18)
    assert store.checkpoint("low space") is None and "disk" in store.disabled
    monkeypatch.setattr(snapshots, "MIN_FREE_BYTES", 0)
    assert store.checkpoint("ok")


def test_history_bound_idle_expiry_and_live_branch(store, monkeypatch):
    assert snapshots.MAX_CHECKPOINTS == 100 and snapshots.RETENTION_DAYS == 30
    monkeypatch.setattr(snapshots, "MAX_CHECKPOINTS", 2)
    path = store.workdir / "file"
    for value in ["a", "b", "c"]:
        start = store.checkpoint(value)
        path.write_text(value)
        finish(store, start)
    assert [e["label"] for e in store.entries()] == ["b", "c"]
    branch = Snapshots(session.create(store.workdir, interactive=True), store.workdir)
    shutil.copy2(store.index, branch.index)
    old = time.time() - 31 * 86400
    entries = store.entries()
    for entry in entries:
        entry.update(time=old, end_time=old)
    store._save(entries)
    assert not store.entries() and len(branch.entries()) == 2
    assert cli.main(["gc"]) == 0
    assert not store.entries() and path.read_text() == "c"
    result = branch.undo(require_end=True)
    assert result and result[1] == [("M", "file")]
    assert path.read_text() == "b"


def test_gc_only_removes_stale_temporary_objects(store):
    assert store.checkpoint("first")
    directory = store.git_dir / "objects" / "ff"
    directory.mkdir(exist_ok=True)
    stale = directory / "tmp_obj_abcd12"
    recent = directory / "tmp_obj_new123"
    other = directory / "not_a_git_temp"
    for path in [stale, recent, other]:
        path.write_bytes(b"data")
    os.utime(stale, (1, 1))
    assert cli.main(["gc", "--dry-run"]) == 0 and stale.exists()
    assert cli.main(["gc"]) == 0 and not stale.exists()
    assert recent.exists() and other.exists()


def test_dry_run_does_not_clear_an_index_lock(store):
    assert store.checkpoint("first")
    lock = store.git_dir / "index.lock"
    lock.touch()
    assert cli.main(["gc", "--dry-run"]) == 0 and lock.exists()


def test_gc_reclaims_old_blobs_without_touching_another_session(store, monkeypatch):
    from fhl import snapshot_gc

    old = int(time.time() - 32 * 86400)
    path = store.workdir / "one"
    path.write_bytes(os.urandom(2048))
    first = store.checkpoint("gone")
    oid = store._git("rev-parse", first + ":one").strip()
    # Git keeps even old blobs reachable from a recent unreferenced tree. Age the whole first snapshot.
    for item in (store.git_dir / "objects").glob("??/*"):
        os.utime(item, (old, old))
    path.write_text("keep this")
    other = Snapshots(session.create(store.workdir, interactive=True), store.workdir)
    live = other.checkpoint("keep")
    assert live
    assert store.drop(first)
    # Advance the pin grace period independently of Git's own on-disk prune cutoff.
    with monkeypatch.context() as age:
        future = time.time() + 2 * 86400
        age.setattr(time, "time", lambda: future)
        report = snapshot_gc.maintain(store.git_dir)
    assert not any("skipped" in action for action in report), report
    assert not store._git("cat-file", "-t", oid, check=False).strip()
    assert store._git("show", live + ":one") == "keep this" and path.read_text() == "keep this"


def test_turn_shares_one_budget_and_never_falls_back_to_unsafe_undo(store, monkeypatch):
    monkeypatch.setattr(snapshots, "MAX_TURN_BYTES", 10)
    path = store.workdir / "note"
    path.write_bytes(b"before")
    start = store.checkpoint("before and after")
    path.write_bytes(b"after")
    with pytest.raises(snapshots.SnapshotLimit, match="budget"):
        finish(store, start)
    assert not store.has_checkpoint(start) and store.undo(force=True) is None
    assert path.read_bytes() == b"after" and store.checkpoint("recovered")


def test_grown_after_turn_is_safe_even_in_force_and_single_file_restore(store, monkeypatch):
    monkeypatch.setattr(snapshots, "MAX_FILE_BYTES", 12)
    path = store.workdir / "notes.txt"
    path.write_bytes(b"original")
    start = store.checkpoint("edit")
    path.write_bytes(b"new")
    finish(store, start)
    path.write_bytes(b"later changes" * 10)
    assert store.restore_paths(start, [path.name]) == []
    assert store.undo(require_end=True, force=True)[1] == []
    assert path.read_bytes() == b"later changes" * 10


def test_legacy_restore_will_not_remove_a_directory_holding_an_omitted_file(store):
    path = store.workdir / "note"
    path.write_text("old")
    start = store.checkpoint("folder replacement")
    store._save([{"commit": start, "label": "legacy"}])
    path.unlink()
    path.mkdir()
    (path / "video.part").write_bytes(b"not in snapshots")
    with pytest.raises(snapshots.SnapshotBlocked):
        store.restore_to(start)
    assert (path / "video.part").read_bytes() == b"not in snapshots"


def test_gc_respects_in_use_store_and_trash_pins(store, monkeypatch):
    from fhl import snapshot_gc

    (store.workdir / "note").write_text("recoverable")
    commit = store.checkpoint("session")
    ref = snapshot_gc.PIN + commit
    session.trash(store.index.parent)
    future = time.time() + 32 * 86400
    monkeypatch.setattr(time, "time", lambda: future)
    with store._locked():
        assert any("skipped" in item for item in snapshot_gc.maintain(store.git_dir))
    assert snapshot_gc.maintain(store.git_dir) == []
    assert store._git("rev-parse", ref).strip() == commit
    assert store._git("show", commit + ":note") == "recoverable"


def test_gc_skips_unknown_history_instead_of_guessing(store):
    from fhl import snapshot_gc

    start = store.checkpoint("first")
    store.index.write_text("truncated")
    assert any("skipped" in action for action in snapshot_gc.maintain(store.git_dir))
    assert store._git("rev-parse", snapshot_gc.PIN + start).strip() == start


def test_legacy_chain_migrates_only_after_live_anchors_are_pinned(store, monkeypatch):
    from fhl import snapshot_gc

    (store.workdir / "file").write_text("old contents")
    initial = store.checkpoint("live")
    # Simulate a pre-upgrade store where the default branch is the only reference to the ancestry.
    store._git("update-ref", "HEAD", initial)
    store._git("update-ref", "-d", snapshot_gc.PIN + initial)
    store._git("commit", "--allow-empty", "-qm", "legacy tip")
    # Reproduce subprocess text-mode newline translation on Windows, also on POSIX runners.
    run = snapshots._Store._git

    def windows_input(*args, **kwargs):
        if "--stdin" in args:
            kwargs["stdin"] = kwargs["stdin"].replace("\n", "\r\n")
        return run(*args, **kwargs)

    monkeypatch.setattr(snapshots._Store, "_git", windows_input)
    advance = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: advance)
    assert not any("skipped" in s for s in snapshot_gc.maintain(store.git_dir))
    assert not store._git("rev-parse", "-q", "--verify", "HEAD", check=False)
    assert store._git("rev-parse", snapshot_gc.PIN + initial).strip() == initial
    assert store._git("show", initial + ":file") == "old contents"


def test_git_baseline_is_borrowed_without_spending_the_turn_budget(store, monkeypatch):
    import subprocess

    def git(*args):
        subprocess.run([*snapshots.GIT, *snapshots.IDENTITY, *args], cwd=store.workdir, check=True)

    git("init", "-q")
    (store.workdir / "project").write_bytes(b"committed" * 10)
    (store.workdir / "video.part").write_bytes(b"partial")
    (store.workdir / "big").write_bytes(b"big" * 100)
    (store.workdir / "dirty").write_text("before")
    (store.workdir / "local").write_text("not tracked here")
    git("add", ".")
    git("commit", "-qm", "base")
    (store.workdir / "dirty").write_text("a")
    (store.workdir / ".gitignore").write_text("local\n")
    monkeypatch.setattr(snapshots, "MAX_FILE_BYTES", 100)
    monkeypatch.setattr(snapshots, "MAX_TURN_BYTES", 12)
    project_index = store.workdir / ".git" / "index"
    before = project_index.read_bytes()
    start = store.checkpoint("baseline")
    assert start, store.disabled
    assert store._git("ls-tree", "--name-only", start).splitlines() == [".gitignore", "dirty", "project"]
    assert store._git("show", start + ":dirty") == "a"
    assert project_index.read_bytes() == before


def test_upgrade_reconsiders_old_one_mib_exclusions_but_respects_gitignore(store):
    path = store.workdir / "data.csv"
    path.write_bytes(b"v" * 1_500_000)
    (store.workdir / "secret.csv").write_bytes(b"ignored")
    (store.workdir / ".gitignore").write_text("secret.csv\n")
    assert store.checkpoint("initial")
    exclude = store.git_dir / "info" / "exclude"
    exclude.write_text("# git template\n" + exclude.read_text())
    with exclude.open("a") as fp:
        fp.write("/data.csv\n/secret.csv\n")
    store._git("update-index", "--force-remove", "data.csv")
    (store.git_dir / "bounded-index").unlink()
    current = store.checkpoint("upgraded")
    assert exclude.read_text().startswith("# git template\n")
    assert store._git("ls-tree", "--name-only", current).splitlines() == [".gitignore", "data.csv"]


def test_nested_private_state_is_not_part_of_the_turn(tmp_path, isolated_home):
    store = Snapshots(session.create(tmp_path, interactive=True), tmp_path)
    private = isolated_home / "internal.txt"
    private.write_text("before")
    # An old index may already track fhl's files, even its own changing object store.
    store._git("init", "-q")
    store._git("add", "--", private.relative_to(tmp_path).as_posix())
    start = store.checkpoint("make a file")
    assert start, store.disabled
    assert not store._git("ls-tree", "-r", "--name-only", start)
    private.write_text("after")
    (tmp_path / "made.txt").write_text("hi")
    assert [f["path"] for f in finish(store, start)["files"]] == ["made.txt"]
    result = store.undo(require_end=True)
    assert result and result[1] == [("A", "made.txt")]
    assert private.read_text() == "after"


def test_maintenance_handles_missing_metadata_links_and_legacy_settings(store, isolated_home):
    from fhl import snapshot_gc

    commit = store.checkpoint("keep")
    d = store.index.parent
    (d / "session_config.json").rename(d / "config.json")
    (d.parent / "extra").touch()
    (d.parent / "empty").mkdir()
    other = d.parent / "other"
    other.mkdir()
    (other / "config.json").write_text('{"workdir":"/"}')
    (other / "snapshots.json").write_text("[]")
    assert snapshot_gc._live(store) == {commit}
    trash = isolated_home / "trash"
    trash.symlink_to(d.parent)
    assert "linked session root" in snapshot_gc.maintain(store.git_dir)[0]
    trash.unlink()
    store.index.write_text('[{"commit":"invalid"}]')
    assert "invalid checkpoint" in snapshot_gc.maintain(store.git_dir)[0]
    store.index.rename(d / "moved")
    store.index.symlink_to(d / "moved")
    assert "linked session metadata" in snapshot_gc.maintain(store.git_dir)[0]


def test_maintenance_skips_unsafe_or_uninitialized_stores(store):
    from fhl import snapshot_gc

    repo = store.git_dir
    assert snapshot_gc._temporaries(repo, time.time()) == []
    assert store.checkpoint("saved")
    lock = repo / "fhl.lock"
    lock.unlink()
    assert snapshot_gc.maintain(repo, dry=True) == [] and not lock.exists()
    lock.symlink_to(repo / "workdir")
    assert snapshot_gc.maintain(repo) == []


def test_idle_store_releases_old_indexes_and_scratch_not_recent_files(store, monkeypatch):
    from fhl import snapshot_gc

    start = store.checkpoint("old")
    assert store.drop(start)
    repo = store.git_dir
    index = repo / "index"
    old = repo / "stage-old"
    old.mkdir()
    recent = repo / "stage-new"
    recent.mkdir()
    for path in (old, index):
        os.utime(path, (1, 1))
    monkeypatch.setattr(snapshots, "MIN_FREE_BYTES", 10**18)
    store._git("update-ref", "--no-deref", "HEAD", start)
    assert snapshot_gc.maintain(repo, dry=True) == []
    assert old.exists() and index.exists()
    assert snapshot_gc.maintain(repo) == []
    assert not old.exists() and not index.exists() and recent.exists()
    assert store._git("rev-parse", "HEAD").strip() == start


def test_daily_sweep_handles_stale_stores_once_and_ignores_io_failure(store, monkeypatch):
    from fhl import snapshot_gc

    assert store.checkpoint("old")
    repo = store.git_dir
    os.utime(repo / "workdir", (1, 1))
    calls = []

    class Inline:
        def __init__(self, *, target, **kwargs):
            self.start = target

    def maintain(path):
        calls.append(path)
        raise OSError("vanished")

    monkeypatch.setattr(snapshot_gc.threading, "Thread", Inline)
    monkeypatch.setattr(snapshot_gc, "maintain", maintain)
    snapshot_gc.schedule(repo)
    snapshot_gc.schedule(repo)
    snapshot_gc.schedule(repo / "not-managed")
    snapshot_gc.schedule(repo / "missing" / "snapshots" / "other")
    assert calls == [repo]


def test_warm_failure_drops_incomplete_index(store, monkeypatch):
    session.set_trust(store.workdir, True)
    cached = store.git_dir / "warm-index"

    def fail(self, *args, **kwargs):
        cached.touch()
        raise OSError("full")

    monkeypatch.setattr(snapshots._Store, "_stage_changes", fail)
    snapshots.warm_async(store.workdir).join(5)
    assert not cached.exists()
    assert not store.checkpoint("unavailable") and "full" in store.disabled


def test_staging_handles_failed_scan_and_newly_ignored_changes(store, monkeypatch):
    path = store.workdir / "local"
    path.write_text("before")
    assert store.checkpoint("first")
    (store.git_dir / "bounded-index").unlink()
    (store.workdir / ".gitignore").write_text("local\n")
    path.write_text("changed")
    second = store.checkpoint("second")
    assert not store._git("ls-tree", second, "--", "local")
    run = store._git

    def broken(*args, **kwargs):
        if args[0] == "ls-files":
            raise snapshots.SnapshotError("scan failed")
        return run(*args, **kwargs)

    monkeypatch.setattr(store, "_git", broken)
    assert not store.checkpoint("failed") and "scan failed" in store.disabled


def test_bounded_copy_preserves_executable_and_skips_changed_source(store):
    source = store.workdir / "script"
    target = store.workdir / "copy"
    source.write_text("x")
    source.chmod(0o700)
    info = source.stat()
    assert store._copy_bounded(source, target, info, 10) == 1 and os.access(target, os.X_OK)
    source.write_text("longer")
    assert store._copy_bounded(source, target, info, 10) is None
    source.unlink()
    os.mkfifo(source)
    assert store._copy_bounded(source, target, info, 10) is None


def test_restore_rejects_private_download_and_linked_paths(tmp_path, isolated_home):
    store = Snapshots(session.create(tmp_path, interactive=True), tmp_path)
    (tmp_path / "data.part").touch()
    (tmp_path / "link").symlink_to(isolated_home)
    for path in (isolated_home.name, "data.part"):
        with pytest.raises(snapshots.SnapshotBlocked):
            store._check_restore([("M", path)])
    linked = "link/sessions"
    assert store._in_the_way(tmp_path, tmp_path / linked, []) == "conflict"
    with pytest.raises(snapshots.SnapshotError, match="through a link"):
        store._check_restore([("M", linked)])


def test_maintenance_leaves_store_alone_without_process_locking(store, monkeypatch):
    from fhl import snapshot_gc

    assert store.checkpoint("keep")
    lock = store.git_dir / "index.lock"
    lock.touch()
    monkeypatch.setattr(snapshots, "fcntl", None)
    with store._locked():
        assert not store._flocked and lock.exists()
    assert snapshot_gc.maintain(store.git_dir) == [] and lock.exists()


@pytest.mark.parametrize("failed_end", [False, True])
def test_unfinished_modern_checkpoint_cannot_revert_later_edits(store, monkeypatch, failed_end):
    start = store.checkpoint("unfinished")
    (store.workdir / "agent").touch()
    if failed_end:

        def fail(*args, **kwargs):
            raise snapshots.SnapshotTimeout("failed")

        with monkeypatch.context() as patch:
            patch.setattr(store, "_commit", fail)
            with pytest.raises(snapshots.SnapshotTimeout):
                finish(store, start)
    mine = store.workdir / "manual"
    mine.write_text("keep")
    resumed = Snapshots(store.index.parent, store.workdir)
    with pytest.raises(snapshots.SnapshotError, match="no recorded turn end"):
        resumed.undo(force=True)
    with pytest.raises(snapshots.SnapshotError, match="no recorded turn end"):
        resumed.restore_to(start, force=True)
    assert mine.read_text() == "keep" and resumed.has_checkpoint(start)


def test_newly_ignored_tracked_file_is_not_captured_or_restored(store):
    local = store.workdir / "local"
    local.write_text("before")
    start = store.checkpoint("ignore")
    (store.workdir / ".gitignore").write_text("local\n")
    local.write_text("private")
    diff = finish(store, start)
    assert not store._git("ls-tree", diff["to"], "--", "local")
    assert [f["path"] for f in diff["files"]] == [".gitignore"]
    store.undo(force=True)
    assert local.read_text() == "private"


@pytest.mark.parametrize("configured", ["~/work", None])
def test_gc_resolves_home_and_recorded_workdir(store, monkeypatch, configured):
    from fhl import snapshot_gc
    from fhl.runtime import sessionconfig

    monkeypatch.setenv("HOME", str(store.workdir.parent))
    start = store.checkpoint("keep")
    sessionconfig.write(store.index.parent, {"workdir": configured})
    future = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: future)
    assert snapshot_gc.maintain(store.git_dir) == []
    assert store._git("rev-parse", "--verify", snapshot_gc.PIN + start).strip() == start


def test_gc_cannot_remove_unmounted_store_with_live_history_or_busy_writer(store):
    start = store.checkpoint("keep")
    store.workdir.rename(store.workdir.with_name("offline"))
    assert cli.main(["gc", "--days", "0"]) == 0 and store.git_dir.exists()
    assert store.drop(start)
    with store._locked():
        assert cli.main(["gc", "--days", "0"]) == 0 and store.git_dir.exists()
    assert cli.main(["gc", "--days", "0"]) == 0 and not store.git_dir.exists()


def test_gc_reclaims_expired_private_session_objects_and_preserves_live_history(store, monkeypatch):
    import subprocess

    from fhl import snapshot_gc

    repo = store.index.parent / "snapshots.git"
    subprocess.run(["git", f"--git-dir={repo}", "init", "-q"], check=True)
    private = Snapshots(store.index.parent, store.workdir)
    path = store.workdir / "note"
    path.write_text("old")
    first = private.checkpoint("expired")
    assert first
    oid = private._git("rev-parse", first + ":note").strip()
    old = time.time() - 32 * 86400
    for obj in (repo / "objects").glob("??/*"):
        os.utime(obj, (old, old))
    monkeypatch.setattr(snapshots, "MAX_CHECKPOINTS", 1)
    path.write_text("current")
    live = private.checkpoint("keep")
    assert live
    future = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: future)
    assert cli.main(["gc"]) == 0
    assert not private._git("cat-file", "-t", oid, check=False).strip()
    assert private._git("show", snapshot_gc.PIN + live + ":note") == "current"


@pytest.mark.parametrize("bad", ["linked-config", "linked-fallback", "relative", "wrong-shape"])
def test_gc_preserves_references_when_metadata_is_uncertain(store, bad, monkeypatch):
    from fhl import snapshot_gc
    from fhl.runtime import sessionconfig

    start = store.checkpoint("keep")
    d = store.index.parent
    if bad == "wrong-shape":
        store.index.write_text("{}")
    elif bad == "relative":
        sessionconfig.write(d, {"workdir": "relative"})
    else:
        sessionconfig.write(d, {"workdir": None})
        path = sessionconfig.path(d) if bad == "linked-config" else d / "session.json"
        path.rename(d / "real")
        path.symlink_to(d / "real")
    future = time.time() + 2 * 86400
    monkeypatch.setattr(time, "time", lambda: future)
    assert "skipped" in snapshot_gc.maintain(store.git_dir)[0]
    assert store._git("rev-parse", snapshot_gc.PIN + start).strip() == start


def test_private_store_schedules_maintenance_only_in_managed_home(store, monkeypatch):
    from fhl import snapshot_gc

    repo = store.index.parent / "snapshots.git"
    repo.mkdir()
    (repo / "HEAD").touch()
    os.utime(repo / "HEAD", (1, 1))
    calls = []

    class Inline:
        def __init__(self, *, target, **kwargs):
            self.start = target

    monkeypatch.setattr(snapshot_gc.threading, "Thread", Inline)
    with monkeypatch.context() as patch:
        patch.setattr(snapshot_gc, "maintain", calls.append)
        snapshot_gc.schedule(repo)
    assert calls == [repo]
    assert snapshot_gc.maintain(store.workdir / "snapshots.git") == []
