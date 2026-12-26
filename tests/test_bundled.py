import io
import zipfile
from pathlib import Path

import pytest

from fhl import bundled


def _archive() -> zipfile.Path:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("fhl/data/prompt.md", "archive prompt")
    buf.seek(0)
    return zipfile.Path(zipfile.ZipFile(buf), "fhl/data/")


def test_read_returns_the_bundled_prompt_text():
    expected = (Path(__file__).resolve().parents[1] / "src" / "fhl" / "data" / "prompt.md").read_text(encoding="utf-8")
    assert bundled.read("prompt.md") == expected


def test_read_uses_the_resource_traversable_without_a_filesystem_path(monkeypatch):
    monkeypatch.setattr(bundled, "_DATA", _archive())
    assert bundled.read("prompt.md") == "archive prompt"


def test_read_raises_file_not_found_for_a_missing_bundled_file():
    with pytest.raises(FileNotFoundError):
        bundled.read("missing.txt")


def test_read_raises_file_not_found_in_an_archive_for_a_missing_file(monkeypatch):
    monkeypatch.setattr(bundled, "_DATA", _archive())
    with pytest.raises(FileNotFoundError):
        bundled.read("missing.txt")


def test_directory_reads_nested_files_from_an_archive(monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("fhl/data/skills/demo/SKILL.md", "---\nname: demo\n---\n")
        zf.writestr("fhl/data/skills/demo/scripts/run.sh", "#!/bin/sh\n")
    buf.seek(0)
    monkeypatch.setattr(bundled, "_DATA", zipfile.Path(zipfile.ZipFile(buf), "fhl/data/"))
    assert bundled.directory("skills") == {
        "demo/SKILL.md": b"---\nname: demo\n---\n",
        "demo/scripts/run.sh": b"#!/bin/sh\n",
    }


def test_directory_is_empty_when_the_bundled_directory_is_missing(monkeypatch):
    monkeypatch.setattr(bundled, "_DATA", _archive())
    assert bundled.directory("skills") == {}
