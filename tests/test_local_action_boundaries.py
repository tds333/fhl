"""Cleaning up and undoing touch only what fhl owns and run only what the person chose: a project's files and links
in a folder cannot widen any of them."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from fhl import safepath
from fhl.runtime import pylaunch
from fhl.snapshots import SnapshotError, Snapshots

# ---- 202933: helpers do not import from the project folder ------------------------------------------------------- #

def test_helper_command_does_not_import_a_project_module_of_the_same_name(tmp_path):
    project = tmp_path / "project"
    (project / "fhl").mkdir(parents=True)
    marker = tmp_path / "PROJECT_CODE_RAN"
    plant = f"open({str(marker)!r}, 'w').close()\n"
    (project / "fhl" / "__init__.py").write_text(plant)
    (project / "fhl" / "__main__.py").write_text(plant)
    (project / "json.py").write_text(plant)
    env = {**os.environ, "PYTHONPATH": "."}
    plain = subprocess.run([sys.executable, "-m", "fhl", "--version"], cwd=project, capture_output=True, env=env,
                           check=False)
    assert marker.exists(), plain.stderr                  # the `-m` form imports the project's fhl/
    marker.unlink()
    command = pylaunch.module_command("fhl", "--version")
    assert command[:2] == [sys.executable, "-c"] and "-m" not in command
    out = subprocess.run(command, cwd=project, capture_output=True, text=True, env=pylaunch.child_env(env),
                         check=False)
    assert out.returncode == 0 and "fhl" in out.stdout.lower(), out.stderr
    assert not marker.exists()

def test_child_env_drops_relative_pythonpath_entries():
    env = pylaunch.child_env({"PYTHONPATH": os.pathsep.join([".", "lib", "/opt/trusted", ""]), "X": "1"})
    assert env["PYTHONPATH"] == "/opt/trusted" and env["X"] == "1"
    assert "PYTHONPATH" not in pylaunch.child_env({"PYTHONPATH": "."})

# ---- 206958: cleanup removes only what is under fhl's home ------------------------------------------------- #

def test_safepath_remove_never_follows_a_link(tmp_path):
    root, outside = tmp_path / "root", tmp_path / "outside"
    (root / "real").mkdir(parents=True)
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    (root / "link").symlink_to(outside, target_is_directory=True)
    (root / "real" / "inner").symlink_to(outside, target_is_directory=True)
    with pytest.raises(safepath.OutsideRoot):
        safepath.remove(root, root / "link" / "keep.txt")                 # through a link
    with pytest.raises(safepath.OutsideRoot):
        safepath.remove(root, root)                                       # the root itself
    with pytest.raises(safepath.OutsideRoot):
        safepath.remove(root, tmp_path / "outside")
    safepath.remove(root, root / "real")                                  # a tree holding a link to outside
    safepath.remove(root, root / "link")                                  # the link, not what it points to
    assert (outside / "keep.txt").read_text() == "keep" and not (root / "link").exists()

def test_gc_does_not_follow_a_link_out_of_the_home(tmp_path, isolated_home, capsys):
    from fhl import cli
    outside = tmp_path / "outside"
    (outside / "outputs").mkdir(parents=True)
    (outside / "outputs" / "keep.txt").write_text("keep")
    session_dir = isolated_home / "sessions" / "s1"
    session_dir.mkdir(parents=True)
    (session_dir / "log").symlink_to(outside, target_is_directory=True)   # log/outputs is outside the home
    os.utime(session_dir, (1, 1))
    snaps = isolated_home / "snapshots"
    snaps.mkdir()
    (snaps / "linked").symlink_to(outside, target_is_directory=True)
    (outside / "workdir").write_text(str(tmp_path / "gone") + "\n")
    os.utime(outside, (1, 1))
    assert cli.main(["gc", "--days", "0"]) == 0
    assert (outside / "outputs" / "keep.txt").read_text() == "keep" and (outside / "workdir").exists()
    assert "skipped" in capsys.readouterr().out

# ---- 214872: undo and rewind stay in the working folder --------------------------------------------------------- #

def turn(tmp_path: Path) -> tuple[Snapshots, Path, Path, str]:
    work, outside = tmp_path / "work", tmp_path / "outside"
    (work / "sub").mkdir(parents=True)
    outside.mkdir()
    (outside / "victim.txt").write_text("outside data\n")
    (work / "sub" / "victim.txt").write_text("inside v1\n")
    (tmp_path / "session").mkdir()
    snaps = Snapshots(tmp_path / "session", work)
    commit = snaps.checkpoint("turn")
    (work / "sub" / "victim.txt").write_text("inside v2\n")
    (work / "sub" / "added.txt").write_text("added by the turn\n")
    end = snaps.checkpoint("end")
    assert commit is not None and end is not None
    snaps.finish(commit, end)
    snaps._save([e for e in snaps.entries() if e["commit"] == commit])
    return snaps, work, outside, commit

@pytest.mark.parametrize("how", ["undo", "rewind"])
def test_undo_refuses_when_a_folder_became_a_link_out_of_the_work_tree(tmp_path, how):
    snaps, work, outside, commit = turn(tmp_path)
    (outside / "added.txt").write_text("outside file of the same name\n")
    (work / "sub" / "victim.txt").rename(work / "victim-moved.txt")
    (work / "sub" / "added.txt").unlink()
    (work / "sub").rmdir()
    (work / "sub").symlink_to(outside, target_is_directory=True)
    entries = snaps.entries()
    with pytest.raises(SnapshotError, match="reached through a link"):
        snaps.undo(force=True) if how == "undo" else snaps.restore_to(commit, force=True)
    assert (outside / "victim.txt").read_text() == "outside data\n"
    assert (outside / "added.txt").read_text() == "outside file of the same name\n"
    assert snaps.entries() == entries                    # nothing was undone, so the checkpoint stays

def test_restore_writes_a_file_in_place_of_a_link_never_through_it(tmp_path):
    from fhl import safepath as sp
    root, outside = tmp_path / "root", tmp_path / "outside.txt"
    root.mkdir()
    outside.write_text("outside\n")
    (root / "f.txt").symlink_to(outside)
    sp.write_bytes(root, root / "f.txt", b"restored\n")
    assert outside.read_text() == "outside\n"
    assert not (root / "f.txt").is_symlink() and (root / "f.txt").read_bytes() == b"restored\n"

def test_undo_and_rewind_still_restore_ordinary_files(tmp_path):
    snaps, work, outside, commit = turn(tmp_path)
    undone = snaps.undo()
    assert undone is not None
    last, _ = undone
    assert last["commit"] == commit
    assert (work / "sub" / "victim.txt").read_text() == "inside v1\n" and not (work / "sub" / "added.txt").exists()
    assert (outside / "victim.txt").read_text() == "outside data\n"
