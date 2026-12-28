"""Git's path quoting must not become part of a file-completion suggestion."""

import subprocess

import pytest

from fhl.inputs import FileIndex


@pytest.mark.parametrize("name", ['quoted"name.py', "back\\slash.py", "tab\tname.py", "line\nname.py", "中文.py"])
@pytest.mark.parametrize("tracked", [False, True])
def test_git_file_completion_preserves_the_actual_filename(tmp_path, name, tracked):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / name).write_text("content")
    if tracked:
        subprocess.run(["git", "add", "--", name], cwd=tmp_path, check=True)
    index = FileIndex(tmp_path)
    assert index.list() == [name]
    assert index.matches(".py") == [name]


def test_explicit_parent_and_absolute_paths_browse_the_requested_directory(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "local.txt").write_text("")
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "nested.txt").write_text("")
    (tmp_path / "other.txt").write_text("")
    index = FileIndex(project)

    assert index.matches("../") == ["../outside/", "../project/", "../other.txt"]
    assert index.matches("../out") == ["../outside/"]
    assert index.matches("../outside/") == ["../outside/nested.txt"]
    assert index.matches(f"{tmp_path}/out") == [f"{tmp_path}/outside/"]
    assert index.matches("../missing/") == []
    assert index.matches("../", 1) == ["../outside/"]
    assert index.matches("local") == ["local.txt"]


def test_explicit_paths_include_empty_directories_and_hidden_entries_when_requested(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (tmp_path / "empty").mkdir()
    (tmp_path / ".hidden").write_text("")
    index = FileIndex(project)

    assert "../empty/" in index.matches("../")
    assert "../.hidden" not in index.matches("../")
    assert index.matches("../.h") == ["../.hidden"]
