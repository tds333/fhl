"""Removing fhl-managed paths without following links or escaping the trusted root."""

import os
import stat
from types import SimpleNamespace
from typing import Any, cast

import pytest

from fhl import safepath


def test_check_within_validates_root_relative_paths_and_links(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "dir").mkdir()
    (root / "file.txt").write_text("x", encoding="utf-8")
    assert safepath.check_within(root, root / "file.txt") == (root / "file.txt").resolve()
    assert safepath.check_within(root, root, allow_root=True) == root.resolve()
    with pytest.raises(safepath.OutsideRoot, match="root itself"):
        safepath.check_within(root, root)
    with pytest.raises(safepath.OutsideRoot, match="outside"):
        safepath.check_within(root, tmp_path / "elsewhere")
    missing = safepath.check_within(root, root / "new" / "file")
    assert missing == root.resolve() / "new" / "file"

    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(safepath.OutsideRoot, match="link or not a directory"):
        safepath.check_within(root, root / "link" / "file")
    (root / "file-link").symlink_to(root / "file.txt")
    # The final name may be a symlink; it is not followed by check_within itself.
    assert safepath.check_within(root, root / "file-link") == root.resolve() / "file-link"

    not_dir = tmp_path / "not-dir"
    not_dir.write_text("x", encoding="utf-8")
    with pytest.raises(safepath.OutsideRoot, match="not a directory"):
        safepath.check_within(not_dir, not_dir / "x", allow_root=True)


def test_is_link_honours_reparse_tag():
    assert safepath._is_link(cast(Any, SimpleNamespace(st_mode=0, st_reparse_tag=1)))
    assert not safepath._is_link(cast(Any, SimpleNamespace(st_mode=0)))
    assert safepath._is_link(cast(Any, SimpleNamespace(st_mode=stat.S_IFLNK)))


def test_make_parents_creates_directories_and_rejects_file_or_link(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    target = root / "a" / "b" / "file"
    safepath.make_parents(root, target)
    assert (root / "a" / "b").is_dir()
    (root / "blocked").write_text("x", encoding="utf-8")
    with pytest.raises(safepath.OutsideRoot, match="link or not a directory"):
        safepath.make_parents(root, root / "blocked" / "file")
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "linked").symlink_to(outside, target_is_directory=True)
    with pytest.raises(safepath.OutsideRoot):
        safepath.make_parents(root, root / "linked" / "file")


def test_write_bytes_replaces_links_and_directories_without_touching_targets(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    target = root / "sub" / "file.txt"
    safepath.write_bytes(root, target, b"one")
    assert target.read_bytes() == b"one"
    safepath.write_bytes(root, target, b"two")
    assert target.read_bytes() == b"two"

    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"keep")
    link = root / "link.txt"
    link.symlink_to(outside)
    safepath.write_bytes(root, link, b"new")
    assert link.read_bytes() == b"new" and not link.is_symlink()
    assert outside.read_bytes() == b"keep"

    folder = root / "as-file"
    folder.mkdir()
    (folder / "inner").write_text("x", encoding="utf-8")
    safepath.write_bytes(root, folder, b"now a file")
    assert folder.read_bytes() == b"now a file"

    with pytest.raises(safepath.OutsideRoot):
        safepath.write_bytes(root, tmp_path / "escape", b"x")


def test_remove_handles_missing_files_links_and_directories(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    safepath.remove(root, root / "missing")  # no-op
    file = root / "file.txt"
    file.write_text("x", encoding="utf-8")
    safepath.remove(root, file)
    assert not file.exists()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("x", encoding="utf-8")
    link = root / "link"
    link.symlink_to(outside, target_is_directory=True)
    safepath.remove(root, link)
    assert not link.exists() and (outside / "keep").is_file()
    folder = root / "folder"
    (folder / "deep").mkdir(parents=True)
    (folder / "deep" / "inner").write_text("x", encoding="utf-8")
    safepath.remove(root, folder)
    assert not folder.exists()


def test_check_within_rejects_unplain_relative_parts(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    fake_os = SimpleNamespace(
        path=SimpleNamespace(abspath=lambda p: str(root) if safepath.Path(p) == root else str(root / "a" / ".." / "b"))
    )
    monkeypatch.setattr(safepath, "os", fake_os)
    with pytest.raises(safepath.OutsideRoot, match="not a plain path"):
        safepath.check_within(root, root / "b")


def test_make_parents_rejects_a_file_created_after_the_check(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()

    def racing_mkdir(path):
        safepath.Path(path).write_text("x", encoding="utf-8")
        raise FileExistsError

    monkeypatch.setattr(safepath, "os", SimpleNamespace(path=os.path, mkdir=racing_mkdir, lstat=os.lstat))
    with pytest.raises(safepath.OutsideRoot, match="not a directory"):
        safepath.make_parents(root, root / "new" / "file")
