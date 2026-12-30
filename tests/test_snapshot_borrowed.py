"""What a snapshot borrows from the project's repository, the project's own `git gc` may delete."""

import subprocess
import time

import pytest

from fhl import session, snapshot_gc, snapshots
from fhl.snapshots import SnapshotError, Snapshots


def git(store, *args):
    subprocess.run(
        [*snapshots.GIT, "-c", "core.autocrlf=false", *snapshots.IDENTITY, *args],
        cwd=store.workdir,
        check=True,
        capture_output=True,
    )


def prune(store):
    git(store, "reflog", "expire", "--expire=now", "--expire-unreachable=now", "--all")
    git(store, "gc", "-q", "--prune=now")


@pytest.fixture
def store(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    store = Snapshots(session.create(work, interactive=True), work)
    git(store, "init", "-q")
    (work / "code.py").write_bytes(b"committed\n")
    git(store, "add", ".")
    git(store, "commit", "-qm", "first")
    return store


def stage_and_unstage(store):
    notes = store.workdir / "notes.txt"
    notes.write_bytes(b"my own notes\n")
    git(store, "add", "notes.txt")
    git(store, "reset", "-q")
    return notes


def turn(store, **files):
    start = store.checkpoint("turn")
    assert start, store.disabled
    for name, text in files.items():
        (store.workdir / name.replace("_", ".")).write_bytes(text)
    store.finish(start, store.diff(start)["to"])
    return start


def marks(store):
    return list((store.git_dir / "objects" / "pack").glob("*.keep"))


def maintain(store, monkeypatch, days=2):
    with monkeypatch.context() as age:
        future = time.time() + days * 86400
        age.setattr(time, "time", lambda: future)
        report = snapshot_gc.maintain(store.git_dir)
    assert not any("skipped" in action for action in report), report


def test_undo_restores_a_file_the_project_staged_and_then_pruned(store):
    notes = stage_and_unstage(store)
    turn(store)
    prune(store)
    start = store.checkpoint("turn")
    assert start, store.disabled
    notes.write_bytes(b"agent\n")
    (store.workdir / "new.txt").write_bytes(b"agent\n")
    # Generating a patch would read the missing blob before undo gets a chance to restore it.
    store.finish(start, store._commit("now"))
    assert store.undo(require_end=True)[1] == [("A", "new.txt"), ("M", "notes.txt")]
    assert notes.read_bytes() == b"my own notes\n" and not (store.workdir / "new.txt").exists()


def test_maintenance_does_not_give_up_a_copy_the_project_has_too(store, monkeypatch):
    notes = store.workdir / "notes.txt"
    notes.write_bytes(b"my own notes\n")
    turn(store, notes_txt=b"agent\n")
    stage_and_unstage(store)  # only after the snapshot stored it itself
    maintain(store, monkeypatch)
    first = marks(store)
    maintain(store, monkeypatch)
    assert marks(store) == first and len(first) == 1
    prune(store)
    assert store._git("show", store.entries()[0]["commit"] + ":notes.txt") == "my own notes\n"


@pytest.mark.parametrize("error", ["timed out", "bad index"])
def test_maintenance_skips_gc_when_reading_a_pack_index_fails(store, monkeypatch, error):
    stage_and_unstage(store)
    turn(store)
    kept = marks(store)
    assert kept
    run = subprocess.run

    def broken_index(command, *args, **kwargs):
        if "show-index" in command:
            if error == "bad index":
                return subprocess.CompletedProcess(command, 1, stderr=error)
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        assert "gc" not in command
        return run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", broken_index)
    report = snapshot_gc.maintain(store.git_dir)
    assert any("skipped snapshot maintenance" in action and error in action for action in report)
    assert marks(store) == kept


def test_a_kept_copy_goes_with_its_last_checkpoint(store, monkeypatch):
    stage_and_unstage(store)
    start = turn(store)
    assert len(marks(store)) == 1
    assert store.drop(start)
    maintain(store, monkeypatch)
    assert not marks(store)


def test_committed_files_stay_borrowed(store):
    turn(store)
    (store.workdir / "code.py").write_bytes(b"next commit\n")
    git(store, "commit", "-qam", "second")
    turn(store, code_py=b"agent\n")
    assert not marks(store)


@pytest.mark.parametrize("restore", ["undo", "rewind", "force", "files", "legacy"])
def test_nothing_changes_when_the_saved_content_is_gone(store, restore):
    (store.workdir / "mine.txt").write_bytes(b"mine\n")
    start = turn(store, code_py=b"agent\n", new_txt=b"agent\n")
    if restore == "legacy":
        store._save([{"commit": start}])
    entries = store.entries()
    git(store, "commit", "-qam", "first", "--amend")  # code.py as it was is now in no commit
    prune(store)
    calls = {
        "undo": lambda: store.undo(require_end=True),
        "rewind": lambda: store.restore_to(start),
        "force": lambda: store.undo(require_end=True, force=True),
        "files": lambda: store.restore_paths(start, ["code.py", "new.txt"]),
        "legacy": lambda: store.undo(),
    }
    with pytest.raises(SnapshotError, match="code.py: the saved content is gone.*No files were changed"):
        calls[restore]()
    assert (store.workdir / "code.py").read_bytes() == b"agent\n"
    assert (store.workdir / "new.txt").read_bytes() == b"agent\n"
    assert store.entries() == entries


def test_colon_filename_is_checked_before_removing_other_files(store):
    path = store.workdir / ":notes.txt"
    path.write_bytes(b"original\n")
    git(store, "add", "--", ":(literal):notes.txt")
    git(store, "commit", "-qm", "notes")
    (store.workdir / "mine.txt").write_bytes(b"not committed\n")
    start = turn(store, **{":notes.txt": b"changed\n", "new.txt": b"new\n"})
    git(store, "commit", "-qam", "changed", "--amend")
    prune(store)
    with pytest.raises(SnapshotError, match=":notes.txt: the saved content is gone"):
        store.restore_paths(start, [":notes.txt", "new.txt"])
    assert path.read_bytes() == b"changed\n"
    assert (store.workdir / "new.txt").read_bytes() == b"new\n"


def test_restore_refuses_unresolved_source(store):
    start = turn(store)
    with pytest.raises(SnapshotError, match="absent.txt"):
        store._check_saved({start: ["absent.txt"]})
    with pytest.raises(SnapshotError, match="missing.txt"):
        store._check_saved({"0" * 40: ["missing.txt"]})


def test_restore_refuses_when_a_saved_tree_is_gone(store, monkeypatch):
    start = turn(store)
    real = store._walk_tree

    def missing_tree(commit, paths=None):
        trees, blobs = real(commit, paths)
        if commit == start:
            trees.add("0" * 40)
        return trees, blobs

    monkeypatch.setattr(store, "_walk_tree", missing_tree)
    with pytest.raises(SnapshotError, match="code.py: the saved content is gone"):
        store._check_saved({start: ["code.py"]})


def test_missing_staged_content_fails_checkpoint(store, monkeypatch):
    turn(store)
    (store.workdir / "local.txt").write_text("new")
    monkeypatch.setattr(store, "_protect_objects", lambda *args, **kwargs: {"missing"})
    with pytest.raises(SnapshotError, match="staged files"):
        store._stage()


def test_protection_reports_missing_commits_and_maintenance_ignores_them(store):
    turn(store)
    missing = "0" * 40
    with pytest.raises(SnapshotError):
        store._protect_commits({missing})
    store.keep_live({missing})


def test_commit_does_not_publish_when_protection_fails(store, monkeypatch):
    turn(store)
    entries = store.entries()
    (store.workdir / "local.txt").write_text("new")
    monkeypatch.setattr(store, "_protect_commits", lambda *args, **kwargs: {"missing"})
    with pytest.raises(SnapshotError, match="Cannot protect the snapshot"):
        store._commit("new")
    assert store.entries() == entries


def test_history_protection_keeps_retrying_missing_content(store, monkeypatch):
    monkeypatch.setattr(store, "_protect_commits", lambda *args, **kwargs: {"missing"})
    store._protect_history()
    assert not (store.git_dir / "borrowed-history").exists()
    assert store._keep(set()) == set()


@pytest.mark.parametrize("warm", [False, True])
def test_existing_index_protects_unchanged_uncommitted_contents(store, monkeypatch, warm):
    notes = stage_and_unstage(store)
    with store._locked(), monkeypatch.context() as old:
        old.setattr(store, "_protect_index", lambda *args: None)
        store._stage(warm=warm)
    assert not marks(store)
    turn(store, notes_txt=b"agent\n")
    prune(store)
    store.undo(require_end=True)
    assert notes.read_bytes() == b"my own notes\n"


def test_split_packs_each_have_a_keep_marker(store, monkeypatch):
    import os

    turn(store)
    store._git("config", "pack.packSizeLimit", "1m")
    for name in ("one", "two"):
        (store.workdir / name).write_bytes(os.urandom(800_000))
        git(store, "hash-object", "-w", name)
    turn(store)
    maintain(store, monkeypatch)
    assert len(marks(store)) == 2
    assert all(mark.with_suffix(".pack").exists() for mark in marks(store))


def test_forced_undo_recovery_survives_maintenance_and_pruning(store, monkeypatch):
    turn(store, code_py=b"agent\n")
    path = store.workdir / "code.py"
    path.write_bytes(b"personal edit\n")
    git(store, "hash-object", "-w", "code.py")
    store.undo(require_end=True, force=True)
    before, paths = store.overwritten
    maintain(store, monkeypatch, days=0)
    prune(store)
    store.restore_paths(before, paths)
    assert path.read_bytes() == b"personal edit\n"


def test_upgrade_protects_history_not_in_index(store, monkeypatch):
    notes = stage_and_unstage(store)
    with monkeypatch.context() as old:
        old.setattr(store, "_keep", lambda *args: set())
        start = turn(store, notes_txt=b"agent\n")
    (store.git_dir / "borrowed-history").unlink(missing_ok=True)
    store._commit("first upgraded snapshot")
    maintain(store, monkeypatch)
    prune(store)
    store.restore_to(start, require_end=True)
    assert notes.read_bytes() == b"my own notes\n"


def test_warm_index_survives_maintenance_before_first_turn(store, monkeypatch):
    notes = stage_and_unstage(store)
    with store._locked():
        store._stage(warm=True)
    maintain(store, monkeypatch, days=0)
    turn(store, notes_txt=b"agent\n")
    prune(store)
    store.undo(require_end=True)
    assert notes.read_bytes() == b"my own notes\n"


def test_retry_after_protection_failure_rechecks_unchanged_files(store, monkeypatch):
    turn(store)
    notes = stage_and_unstage(store)

    def fail(*args):
        raise snapshots.SnapshotTimeout("interrupted")

    with monkeypatch.context() as interrupted:
        interrupted.setattr(store, "_keep", fail)
        with pytest.raises(snapshots.SnapshotTimeout):
            store._commit("interrupted")
    turn(store, notes_txt=b"agent\n")
    prune(store)
    store.undo(require_end=True)
    assert notes.read_bytes() == b"my own notes\n"


def test_changed_project_tree_rechecks_unchanged_index(store):
    notes = store.workdir / "notes.txt"
    notes.write_bytes(b"temporarily committed\n")
    git(store, "add", "notes.txt")
    git(store, "commit", "-qm", "temporary")
    other = store.workdir / "other.txt"
    other.write_bytes(b"one\n")
    turn(store)
    git(store, "update-ref", "HEAD", "HEAD^")
    other.write_bytes(b"two\n")
    turn(store)
    prune(store)
    store.undo(require_end=True)
    assert notes.read_bytes() == b"temporarily committed\n"


def test_unreachable_nested_project_trees_are_preserved(store):
    path = store.workdir / "sub" / "file"
    path.parent.mkdir()
    path.write_bytes(b"original\n")
    git(store, "add", "sub/file")
    git(store, "commit", "-qm", "nested")
    path.write_bytes(b"personal edit\n")
    git(store, "add", "sub/file")
    git(store, "write-tree")
    git(store, "restore", "--staged", "sub/file")
    turn(store, **{"sub/file": b"agent\n"})
    prune(store)
    store.undo(require_end=True)
    assert path.read_bytes() == b"personal edit\n"


def test_project_prune_after_preflight_does_not_break_restore(store, monkeypatch):
    path = store.workdir / "code.py"
    turn(store, code_py=b"agent\n", new_txt=b"agent\n")
    git(store, "commit", "-qam", "replace", "--amend")
    check = store._check_saved

    def prune_after_check(sources):
        check(sources)
        prune(store)

    monkeypatch.setattr(store, "_check_saved", prune_after_check)
    store.undo(require_end=True)
    assert path.read_bytes() == b"committed\n"
    assert not (store.workdir / "new.txt").exists()


def test_upgrade_protects_history_from_another_session(store, monkeypatch):
    from fhl import session

    notes = stage_and_unstage(store)
    with monkeypatch.context() as old:
        old.setattr(store, "_protect_objects", lambda *args, **kwargs: set())
        turn(store, notes_txt=b"agent\n")
    assert not marks(store)
    (store.git_dir / "borrowed-history").unlink(missing_ok=True)
    other = Snapshots(session.create(store.workdir, interactive=True), store.workdir)
    other._commit("upgrade")
    prune(store)
    store.undo(require_end=True)
    assert notes.read_bytes() == b"my own notes\n"


def test_clean_committed_checkpoint_missing_tree_reports_gone(store):
    path = store.workdir / "code.py"
    turn(store, code_py=b"agent\n")
    entries = store.entries()
    git(store, "commit", "-qam", "replace", "--amend")
    prune(store)
    with pytest.raises(SnapshotError, match="saved content is gone.*No files were changed"):
        store.undo(require_end=True)
    assert path.read_bytes() == b"agent\n"
    assert store.entries() == entries


def test_walk_tree_batches_paths(store, monkeypatch):
    start = turn(store)
    calls = []
    run = store._git

    def count(*args, **kwargs):
        if args and args[0] == "ls-tree":
            calls.append(args)
        return run(*args, **kwargs)

    monkeypatch.setattr(store, "_git", count)
    trees, blobs = store._walk_tree(start, [f"missing{i}" for i in range(401)])
    assert len(calls) == 3 and trees and not blobs
    assert store._walk_tree(start, []) == (trees, {})


@pytest.mark.parametrize("command", ["rev-parse", "ls-tree"])
def test_walk_tree_translates_os_errors(store, monkeypatch, command):
    start = turn(store)
    run = store._git

    def fail(*args, **kwargs):
        if args and args[0] == command:
            raise OSError("argument list too long")
        return run(*args, **kwargs)

    monkeypatch.setattr(store, "_git", fail)
    with pytest.raises(SnapshotError, match="Cannot read the snapshot"):
        store._walk_tree(start)


def test_gone_check_does_not_hide_snapshot_timeouts(store, monkeypatch):
    def timeout(commits):
        raise snapshots.SnapshotTimeout("snapshot timed out")

    monkeypatch.setattr(store, "_protect_commits", timeout)
    with pytest.raises(snapshots.SnapshotTimeout):
        store._protect_existing({"missing"})


def test_missing_borrowed_blob_with_conflict_reports_gone(store):
    path = store.workdir / "code.py"
    (store.workdir / "mine.txt").write_bytes(b"mine\n")
    turn(store, code_py=b"agent\n")
    git(store, "commit", "-qam", "replace", "--amend")
    path.write_bytes(b"personal edit\n")
    prune(store)
    entries = store.entries()
    with pytest.raises(SnapshotError, match="code.py: the saved content is gone.*No files were changed"):
        store.undo(require_end=True)
    assert path.read_bytes() == b"personal edit\n"
    assert store.entries() == entries


def test_maintenance_skips_gc_when_walking_times_out(store, monkeypatch):
    notes = stage_and_unstage(store)
    start = turn(store, notes_txt=b"agent\n")
    kept = marks(store)
    assert kept

    def timeout(*args, **kwargs):
        raise snapshots.SnapshotTimeout("walk timed out")

    monkeypatch.setattr(snapshots._Store, "_walk_tree", timeout)
    report = snapshot_gc.maintain(store.git_dir)
    assert any("skipped snapshot maintenance" in action and "walk timed out" in action for action in report)
    assert marks(store) == kept and store.entries()[0]["commit"] == start
    assert notes.read_bytes() == b"agent\n"


def test_history_protection_does_not_mark_complete_after_timeout(store, monkeypatch):
    turn(store)
    (store.git_dir / "borrowed-history").unlink(missing_ok=True)

    def timeout(*args, **kwargs):
        raise snapshots.SnapshotTimeout("walk timed out")

    monkeypatch.setattr(store, "_walk_tree", timeout)
    with pytest.raises(snapshots.SnapshotTimeout):
        store._protect_history()
    assert not (store.git_dir / "borrowed-history").exists()


def test_restore_does_not_report_timeout_as_missing_content(store, monkeypatch):
    start = turn(store)

    def timeout(*args, **kwargs):
        raise snapshots.SnapshotTimeout("walk timed out")

    monkeypatch.setattr(store, "_walk_tree", timeout)
    with pytest.raises(snapshots.SnapshotTimeout):
        store._check_saved({start: ["code.py"]})
