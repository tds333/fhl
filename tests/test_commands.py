"""Message commands (skills and built-ins) and the `python -m fhl` entry point."""

import runpy
import sys
from types import SimpleNamespace

import pytest

from fhl import cli, commands, session


def test_available_lists_bundled_skills_and_hides_taken_names(tmp_path):
    session.sync_bundled_skills()
    items = commands.available(tmp_path, taken={"/review"})
    assert [i["name"] for i in items] == ["fhl-config", "init", "subagent"]
    init = next(i for i in items if i["name"] == "init")
    assert init["kind"] == "skill" and init["path"].endswith("/skills/init/SKILL.md")
    assert init["description"] == "write an AGENTS.md for this repository"
    assert [i["name"] for i in commands.available(tmp_path)] == ["fhl-config", "init", "review", "subagent"]
    assert commands.available() == []


def test_expand_sends_a_skill_note_and_respects_taken_names(tmp_path):
    session.sync_bundled_skills()
    text = commands.expand(tmp_path, "/INIT fix the tests")
    assert text is not None and text.startswith("Use the `init` skill: read ")
    assert text.endswith("fix the tests") and "$ARGUMENTS" not in text
    review = commands.expand(tmp_path, "/review", project=False)
    assert review is not None and "Use the `review` skill" in review
    assert commands.expand(tmp_path, "plain text") is None
    assert commands.expand(tmp_path, "/unknown") is None
    assert commands.expand(tmp_path, "/init", taken={"/init"}) is None


def test_skills_are_slash_commands_by_name_and_read_first(tmp_path):
    skill = tmp_path / "home" / ".agents" / "skills" / "deploy"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: Deploy\ndescription: ship it\n---\nSteps\n")

    items = {c["name"]: c for c in commands.available(tmp_path)}
    assert items["deploy"]["kind"] == "skill" and items["deploy"]["path"] == str(skill / "SKILL.md")
    assert items["deploy"]["description"] == "ship it"

    text = commands.expand(tmp_path, "/deploy staging")
    assert text is not None
    assert text.startswith(f"Use the `deploy` skill: read {skill / 'SKILL.md'} first and follow it.")
    assert text.endswith("staging")
    assert commands.expand(tmp_path, "/deploy", taken={"/deploy"}) is None
    assert commands.expand(tmp_path, "/nope") is None


def test_project_skills_as_commands_need_trust(tmp_path, isolated_home):
    skill = tmp_path / ".agents" / "skills" / "deploy"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: deploy\ndescription: ship it\n---\nSteps\n")

    assert commands.expand(tmp_path, "/deploy", project=False) is None
    trusted = commands.expand(tmp_path, "/deploy", project=True)
    assert trusted is not None and "Use the `deploy` skill" in trusted


def test_a_skill_named_in_the_middle_of_a_message_is_expanded(tmp_path):
    skill = tmp_path / "home" / ".agents" / "skills" / "deploy"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: deploy\ndescription: ship it\n---\nSteps\n")

    out = commands.expand(tmp_path, "please /deploy staging")
    assert out is not None and out.startswith("please /deploy staging") and "Use the `deploy` skill" in out
    assert commands.expand(tmp_path, "show `run /deploy now`") is None
    assert commands.expand(tmp_path, "see /usr/bin and /nothing") is None
    assert commands.inline_names("a /deploy /Deploy\n`b` /x-y") == ["deploy", "x-y"]


def test_inline_skill_claims_an_existing_path_only_when_the_skill_is_available(tmp_path):
    assert commands.expand(tmp_path, "see /tmp") is None

    skill = tmp_path / "home" / ".agents" / "skills" / "tmp"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: tmp\ndescription: temporary files\n---\nSteps\n", encoding="utf-8")

    expanded = commands.expand(tmp_path, "see /tmp")
    assert expanded is not None and "Use the `tmp` skill" in expanded
    assert "Use the `tmp` skill" in (commands.expand(tmp_path, "/tmp") or "")


def test_module_entry_point_calls_cli_main(monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "main", lambda: calls.append(True) or 7)
    with pytest.raises(SystemExit) as got:
        runpy.run_module("fhl", run_name="__main__")
    assert got.value.code == 7 and calls == [True]


def test_the_acp_command_is_not_listed_and_falls_back_to_a_message(capsys, monkeypatch):
    with pytest.raises(SystemExit) as got:
        cli.main(["--help"])
    assert got.value.code == 0 and "acp" not in capsys.readouterr().out
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert cli.main(["acp"]) == 2
    assert "needs a terminal" in capsys.readouterr().err


def test_unknown_leading_slash_word_still_expands_inline_skills(tmp_path, monkeypatch):
    from fhl import commands

    monkeypatch.setattr(
        commands,
        "available",
        lambda *a, **k: [{"name": "deploy", "description": "d", "kind": "skill", "path": "/skills/deploy/SKILL.md"}],
    )
    expanded = commands.expand(tmp_path, "/tmp thing /deploy")
    assert expanded is not None and "/tmp thing /deploy" in expanded and "/skills/deploy/SKILL.md" in expanded
