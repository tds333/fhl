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


def test_create_snapshots_global_disabled_skills_into_session_config(tmp_path):
    _settings({"disabled_skills": ["deploy"]})
    d = session.create(tmp_path, interactive=True)
    saved = json.loads((d / "session_config.json").read_text(encoding="utf-8"))
    assert saved["disabled_skills"] == ["deploy"]
    _settings({"disabled_skills": None})
    d = session.create(tmp_path, interactive=True)
    saved = json.loads((d / "session_config.json").read_text(encoding="utf-8"))
    assert saved["disabled_skills"] == []


def test_session_disabled_skills_override_global_config(tmp_path):
    _skill(tmp_path / "home" / ".agents" / "skills", "deploy", "name: deploy\ndescription: ship it")
    _skill(tmp_path / "home" / ".agents" / "skills", "review-it", "name: review-it\ndescription: check it")
    _settings({"disabled_skills": ["deploy", "review-it"]})
    assert [s["name"] for s in session.skills(tmp_path, cfg={"disabled_skills": ["deploy"]})] == ["review-it"]
    assert [s["name"] for s in session.skills(tmp_path, cfg={"disabled_skills": []})] == ["deploy", "review-it"]
    assert [s["name"] for s in session.skills(tmp_path, cfg={"disabled_skills": None})] == ["deploy", "review-it"]
    assert session.skills(tmp_path, cfg={}) == []  # no key in the session config: the global list applies


def test_context_and_commands_use_session_disabled_skills(tmp_path):
    _skill(tmp_path / "home" / ".agents" / "skills", "deploy", "name: deploy\ndescription: ship it")
    _skill(tmp_path / "home" / ".agents" / "skills", "review-it", "name: review-it\ndescription: check it")
    _settings({"disabled_skills": ["deploy", "review-it"]})
    cfg = {"disabled_skills": ["review-it"]}
    block = session.context_block(tmp_path, cfg=cfg)
    assert "deploy: ship it" in block and "review-it: check it" not in block
    assert "review-it" not in [c["name"] for c in commands.available(tmp_path, cfg=cfg)]
    assert commands.expand(tmp_path, "/deploy", cfg=cfg) is not None
    assert commands.expand(tmp_path, "/review-it", cfg=cfg) is None


def test_a_sessions_disabled_skills_must_be_a_list_of_names(tmp_path):
    from fhl.runtime.agent import Agent

    d = session.create(tmp_path, interactive=True)
    path = d / "session_config.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["disabled_skills"] = "deploy"
    path.write_text(json.dumps(data), encoding="utf-8")
    agent = Agent(d)
    agent.cfg = {"keep": True}
    agent.load_config()
    assert any("disabled_skills must be a list of skill names" in note for note in agent.notes)
    assert agent.cfg == {"keep": True}

    data["disabled_skills"] = ["deploy"]
    path.write_text(json.dumps(data), encoding="utf-8")
    agent.load_config()
    assert agent.cfg["disabled_skills"] == ["deploy"]


def test_manual_skills_hide_from_model_but_keep_allowed_commands(tmp_path):
    root = tmp_path / "home" / ".agents" / "skills"
    _skill(root, "deploy", "name: deploy\ndescription: ship it")
    _skill(root, "hidden", "name: hidden\ndescription: hidden\nuser-invocable: false")
    _skill(root, "disabled", "name: disabled\ndescription: disabled")
    _settings({"manual_skills": ["DEPLOY", "hidden", "disabled"], "disabled_skills": ["disabled"]})
    skills = {s["name"]: s for s in session.skills(tmp_path)}
    assert set(skills) == {"deploy", "hidden"}
    assert not skills["deploy"]["model_invocation"] and not skills["hidden"]["model_invocation"]
    assert "deploy: ship it" not in session.context_block(tmp_path)
    assert commands.expand(tmp_path, "/deploy") is not None
    assert commands.expand(tmp_path, "/hidden") is None
    assert commands.expand(tmp_path, "/disabled") is None
    assert session.skills(tmp_path, cfg={"manual_skills": []})[0]["model_invocation"]


@pytest.mark.parametrize("value", ["deploy", [1], {"deploy": True}])
def test_invalid_manual_skills_settings(tmp_path, value):
    _settings({"manual_skills": value})
    with pytest.raises(config.SettingsError, match="manual_skills"):
        config.read_settings()


def test_manual_skills_snapshots_and_session_validation(tmp_path):
    from fhl.runtime.agent import Agent

    _settings({"manual_skills": ["deploy"]})
    d = session.create(tmp_path, interactive=True)
    path = d / "session_config.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["manual_skills"] == ["deploy"]
    data["manual_skills"] = "deploy"
    path.write_text(json.dumps(data), encoding="utf-8")
    agent = Agent(d)
    agent.cfg = {"keep": True}
    agent.load_config()
    assert agent.cfg == {"keep": True}
    assert any("manual_skills must be a list of skill names" in n for n in agent.notes)


def test_manual_skills_use_supplied_snapshot_and_session_override(tmp_path):
    root = tmp_path / "home" / ".agents" / "skills"
    _skill(root, "deploy", "name: deploy\ndescription: ship it")
    _settings({"manual_skills": []})
    d = session.create(tmp_path, interactive=True, settings={"manual_skills": ["deploy"]})
    data = json.loads((d / "session_config.json").read_text(encoding="utf-8"))
    assert data["manual_skills"] == ["deploy"]
    _settings({"manual_skills": []})
    assert "deploy: ship it" not in session.context_block(tmp_path, cfg=data)
    data["manual_skills"] = []
    assert "deploy: ship it" in session.context_block(tmp_path, cfg=data)
