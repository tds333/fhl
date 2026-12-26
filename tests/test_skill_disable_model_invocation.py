"""A skill marked `disable-model-invocation: true` stays available to the person but is not put in the model's
context, the same way Claude Code and Pi treat that frontmatter field."""

from fhl import commands, session


def _skill(root, name, front):
    d = root / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\n" + front + "\n---\n# body\n", encoding="utf-8")
    return d


def test_disable_model_invocation_keeps_skill_out_of_context(tmp_path):
    _skill(
        tmp_path / "home" / ".agents" / "skills",
        "manual-skill",
        "name: manual-skill\ndescription: only run by hand\ndisable-model-invocation: true",
    )
    _skill(tmp_path / "home" / ".agents" / "skills", "normal-skill", "name: normal-skill\ndescription: for the model")

    session.sync_bundled_skills()
    block = session.context_block(tmp_path)

    names = [c["name"] for c in commands.available(tmp_path)]
    assert names == ["fhl-config", "init", "manual-skill", "normal-skill", "review", "subagent"]
    bundled = {s["name"]: s for s in session.skills(tmp_path)}
    assert bundled["fhl-config"]["model_invocation"] is True
    for name in ("init", "review", "subagent"):
        assert bundled[name]["model_invocation"] is False
    assert "fhl-config: Help with fhl settings" in block
    for name in ("init", "review", "subagent"):
        assert f"{name}: " not in block
    assert "normal-skill" in block
    assert "manual-skill" not in block, "disable-model-invocation: true skill leaked into the model context"
    assert "only run by hand" not in block
    expanded = commands.expand(tmp_path, "/manual-skill")
    assert expanded is not None and "Use the `manual-skill` skill" in expanded


def test_disable_model_invocation_accepts_yes_and_case(tmp_path):
    _skill(tmp_path / "home" / ".agents" / "skills", "s1", "description: one\ndisable-model-invocation: yes")
    _skill(tmp_path / "home" / ".agents" / "skills", "s2", "description: two\ndisable-model-invocation: TRUE")
    block = session.context_block(tmp_path)
    assert "s1" not in block and "s2" not in block
