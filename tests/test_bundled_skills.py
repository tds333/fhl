"""Bundled skills are copied to $FHL_DATA_HOME/skills when a session is created, and refreshed when they change."""

import json
import os

from fhl import bundled, session
from fhl.runtime import auth


def _bundled(monkeypatch, files):
    monkeypatch.setattr(bundled, "directory", lambda name: dict(files) if name == "skills" else {})


def test_create_copies_bundled_skills_to_the_shared_dir(tmp_path, monkeypatch):
    _bundled(
        monkeypatch,
        {
            "demo/SKILL.md": b"---\nname: demo\ndescription: bundled demo\n---\n# demo\n",
            "demo/scripts/run.sh": b"#!/bin/sh\n",
        },
    )
    session.create(tmp_path, interactive=True)
    shared = auth.data_home() / "skills" / "demo"
    assert (shared / "SKILL.md").read_bytes().startswith(b"---\nname: demo")
    assert (shared / "scripts" / "run.sh").read_bytes() == b"#!/bin/sh\n"
    found = {s["name"]: s for s in session.skills(tmp_path)}
    assert found["demo"]["path"] == str(shared / "SKILL.md")
    block = session.context_block(tmp_path)
    assert "demo: bundled demo" in block
    assert "init: write an AGENTS.md" not in block
    assert "review: " not in block and "subagent: " not in block and "fhl-config: " not in block


def test_create_updates_changed_bundled_files_and_leaves_unchanged_ones_alone(tmp_path, monkeypatch):
    _bundled(monkeypatch, {"demo/SKILL.md": b"---\nname: demo\ndescription: old\n---\n", "demo/keep.txt": b"same"})
    session.create(tmp_path, interactive=True)
    root = auth.data_home() / "skills" / "demo"
    old = 1_000_000_000
    os.utime(root / "keep.txt", (old, old))
    _bundled(monkeypatch, {"demo/SKILL.md": b"---\nname: demo\ndescription: new\n---\n", "demo/keep.txt": b"same"})
    session.create(tmp_path, interactive=True)
    assert b"description: new" in (root / "SKILL.md").read_bytes()
    assert (root / "keep.txt").stat().st_mtime == old


def test_a_user_skill_overrides_a_bundled_skill_of_the_same_name(tmp_path, monkeypatch):
    _bundled(monkeypatch, {"deploy/SKILL.md": b"---\nname: deploy\ndescription: bundled\n---\n"})
    session.create(tmp_path, interactive=True)
    user = tmp_path / "home" / ".agents" / "skills" / "deploy"
    user.mkdir(parents=True)
    (user / "SKILL.md").write_text("---\nname: deploy\ndescription: mine\n---\n", encoding="utf-8")
    found = session.skills(tmp_path)
    assert [(s["name"], s["description"], s["path"]) for s in found] == [("deploy", "mine", str(user / "SKILL.md"))]


def test_create_without_bundled_skills_creates_no_shared_dir(tmp_path, monkeypatch):
    _bundled(monkeypatch, {})
    session.create(tmp_path, interactive=True)
    assert not (auth.data_home() / "skills").exists()


def test_create_prunes_stale_bundled_files_and_keeps_files_it_did_not_copy(tmp_path, monkeypatch):
    _bundled(monkeypatch, {"old/SKILL.md": b"---\nname: old\ndescription: gone\n---\n", "old/extra.txt": b"x"})
    session.create(tmp_path, interactive=True)
    root = auth.data_home() / "skills"
    (root / "mine.txt").write_text("keep", encoding="utf-8")
    _bundled(monkeypatch, {"new/SKILL.md": b"---\nname: new\ndescription: here\n---\n"})
    session.create(tmp_path, interactive=True)
    assert not (root / "old").exists()
    assert (root / "new" / "SKILL.md").read_bytes().startswith(b"---\nname: new")
    assert (root / "mine.txt").read_text(encoding="utf-8") == "keep"
    assert [s["name"] for s in session.skills(tmp_path)] == ["new"]


def test_a_failed_sync_does_not_stop_the_session(tmp_path, monkeypatch):
    _bundled(monkeypatch, {"demo/SKILL.md": b"---\nname: demo\ndescription: one\n---\n"})

    def fail(*args, **kwargs):
        raise OSError("read-only")

    monkeypatch.setattr(session, "_write_atomic", fail)
    session.create(tmp_path, interactive=True)
    assert session.skills(tmp_path) == []


def test_a_manifest_that_is_not_a_list_is_ignored_and_rewritten(tmp_path, monkeypatch):
    _bundled(monkeypatch, {"demo/SKILL.md": b"---\nname: demo\ndescription: one\n---\n"})
    root = auth.data_home() / "skills"
    root.mkdir(parents=True)
    manifest = root / session.BUNDLED_SKILLS_MANIFEST
    manifest.write_text("{}", encoding="utf-8")
    assert session.sync_bundled_skills() == []
    assert manifest.read_text(encoding="utf-8") == '["demo/SKILL.md"]'


def test_sync_ignores_a_stale_manifest_entry_whose_file_is_gone(tmp_path, monkeypatch):
    root = auth.data_home() / "skills"
    root.mkdir(parents=True)
    (root / session.BUNDLED_SKILLS_MANIFEST).write_text('["gone/SKILL.md"]', encoding="utf-8")
    _bundled(monkeypatch, {"new/SKILL.md": b"---\nname: new\ndescription: one\n---\n"})
    assert session.sync_bundled_skills() == []
    assert (root / "new" / "SKILL.md").is_file()
    assert (root / session.BUNDLED_SKILLS_MANIFEST).read_text(encoding="utf-8") == '["new/SKILL.md"]'


def test_sync_reports_a_stale_file_it_cannot_remove(tmp_path, monkeypatch):
    root = auth.data_home() / "skills"
    blocked = root / "stale" / "SKILL.md"
    blocked.mkdir(parents=True)
    (root / session.BUNDLED_SKILLS_MANIFEST).write_text('["stale/SKILL.md"]', encoding="utf-8")
    _bundled(monkeypatch, {})
    assert session.sync_bundled_skills() == ["stale/SKILL.md"]


def test_sync_reports_a_manifest_it_cannot_write(tmp_path, monkeypatch):
    _bundled(monkeypatch, {"demo/SKILL.md": b"---\nname: demo\ndescription: one\n---\n"})
    write = session._write_atomic

    def fail_manifest(target, data):
        if target.name == session.BUNDLED_SKILLS_MANIFEST:
            raise OSError("read-only")
        write(target, data)

    monkeypatch.setattr(session, "_write_atomic", fail_manifest)
    result = session.sync_bundled_skills()
    assert result == [session.BUNDLED_SKILLS_MANIFEST]
    assert (auth.data_home() / "skills" / "demo" / "SKILL.md").is_file()


def test_sync_remembers_a_stale_file_it_could_not_remove(tmp_path, monkeypatch):
    root = auth.data_home() / "skills"
    blocked = root / "stale" / "SKILL.md"
    blocked.mkdir(parents=True)
    manifest = root / session.BUNDLED_SKILLS_MANIFEST
    manifest.write_text('["stale/SKILL.md"]', encoding="utf-8")
    _bundled(monkeypatch, {})
    assert session.sync_bundled_skills() == ["stale/SKILL.md"]
    assert session.sync_bundled_skills() == ["stale/SKILL.md"]
    assert json.loads(manifest.read_text(encoding="utf-8")) == ["stale/SKILL.md"]
