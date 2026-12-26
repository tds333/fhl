"""Skills named in config.json's `disabled_skills` are hidden from the model and from slash commands."""

import json

import pytest

from fhl import commands, config, session


def _skill(root, dirname, front):
    d = root / dirname
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text("---\n" + front + "\n---\n# body\n", encoding="utf-8")


def _settings(data):
    path = config.settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_disabled_skill_is_hidden_from_context_commands_and_expansion(tmp_path):
    _skill(tmp_path / "home" / ".agents" / "skills", "deploy", "name: deploy\ndescription: ship it")
    _skill(tmp_path / "home" / ".agents" / "skills", "review-it", "name: review-it\ndescription: check it")
    _settings({"disabled_skills": ["deploy"]})
    block = session.context_block(tmp_path)
    assert "review-it: check it" in block
    assert "deploy: ship it" not in block
    assert [s["name"] for s in session.skills(tmp_path)] == ["review-it"]
    assert "deploy" not in [c["name"] for c in commands.available(tmp_path)]
    assert commands.expand(tmp_path, "/deploy") is None
    assert commands.expand(tmp_path, "please see /deploy") is None
    expanded = commands.expand(tmp_path, "/review-it")
    assert expanded is not None and "Use the `review-it` skill" in expanded


def test_disabled_names_match_case_insensitively_and_the_directory_name_fallback(tmp_path):
    _skill(tmp_path / "home" / ".agents" / "skills", "Release", "description: no name key")
    _settings({"disabled_skills": ["RELEASE"]})
    assert session.skills(tmp_path) == []


def test_missing_empty_or_null_disabled_skills_changes_nothing(tmp_path):
    _skill(tmp_path / "home" / ".agents" / "skills", "deploy", "name: deploy\ndescription: ship it")
    assert [s["name"] for s in session.skills(tmp_path)] == ["deploy"]
    _settings({})
    assert [s["name"] for s in session.skills(tmp_path)] == ["deploy"]
    _settings({"disabled_skills": []})
    assert [s["name"] for s in session.skills(tmp_path)] == ["deploy"]
    _settings({"disabled_skills": None})
    assert [s["name"] for s in session.skills(tmp_path)] == ["deploy"]


def test_a_project_skill_can_be_disabled(tmp_path):
    _skill(tmp_path / ".agents" / "skills", "deploy", "name: deploy\ndescription: ship it")
    _settings({"disabled_skills": ["deploy"]})
    assert session.skills(tmp_path, project=True) == []
    block = session.context_block(tmp_path, project=True)
    assert "deploy: ship it" not in block


@pytest.mark.parametrize("value", ["deploy", [1], {"deploy": True}])
def test_an_invalid_disabled_skills_value_is_a_settings_error(tmp_path, value):
    _settings({"disabled_skills": value})
    with pytest.raises(config.SettingsError, match="disabled_skills"):
        config.read_settings()
