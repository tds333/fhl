"""A skill marked `user-invocable: false` is still offered to the model but is not a slash command."""

import pytest

from fhl import commands, session


def _skill(root, name, front):
    d = root / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\n" + front + "\n---\n# body\n", encoding="utf-8")
    return d


def test_user_invocable_defaults_to_true(tmp_path):
    _skill(tmp_path / "home" / ".agents" / "skills", "deploy", "name: deploy\ndescription: ship it")
    assert [s["user_invocable"] for s in session.skills(tmp_path)] == [True]
    assert "deploy" in [c["name"] for c in commands.available(tmp_path)]
    expanded = commands.expand(tmp_path, "/deploy")
    assert expanded is not None and "Use the `deploy` skill" in expanded


def test_user_invocable_false_hides_the_slash_command_but_not_the_model_skill(tmp_path):
    _skill(
        tmp_path / "home" / ".agents" / "skills",
        "background",
        "name: background\ndescription: reference only\nuser-invocable: false",
    )
    block = session.context_block(tmp_path)
    assert "background: reference only" in block  # the model is still told about it
    assert [s["user_invocable"] for s in session.skills(tmp_path)] == [False]
    assert "background" not in [c["name"] for c in commands.available(tmp_path)]
    assert commands.expand(tmp_path, "/background") is None
    assert commands.expand(tmp_path, "please see /background") is None


@pytest.mark.parametrize("value", ["false", "no", "off", "0", "FALSE"])
def test_user_invocable_accepts_false_values(tmp_path, value):
    _skill(tmp_path / "home" / ".agents" / "skills", "s", f"name: s\ndescription: one\nuser-invocable: {value}")
    assert commands.expand(tmp_path, "/s") is None


def test_user_invocable_true_and_both_flags_false(tmp_path):
    _skill(tmp_path / "home" / ".agents" / "skills", "visible", "name: visible\ndescription: one\nuser-invocable: true")
    _skill(
        tmp_path / "home" / ".agents" / "skills",
        "hidden",
        "name: hidden\ndescription: two\nuser-invocable: false\ndisable-model-invocation: true",
    )
    block = session.context_block(tmp_path)
    assert "visible" in block and "hidden" not in block
    names = [c["name"] for c in commands.available(tmp_path)]
    assert "visible" in names and "hidden" not in names
