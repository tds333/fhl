"""Built-in slash commands that are messages: /init and /review only."""
from __future__ import annotations

import io
from rich.console import Console

from fhl import config as fhl_config
from fhl import commands, hooks, session, ui
from fhl.runtime import agent as rt, auth


def test_only_builtin_message_commands_remain(tmp_path, isolated_home):
    mine = auth.config_home() / "commands"
    mine.mkdir(parents=True)
    (mine / "fix-issue.md").write_text("Fix issue $ARGUMENTS, with a test.")
    project = tmp_path / "proj"
    (project / ".fhl" / "commands").mkdir(parents=True)
    (project / ".fhl" / "commands" / "fix-issue.md").write_text("Fix it the project's way.")
    (project / ".agents" / "skills" / "deploy").mkdir(parents=True)
    (project / ".agents" / "skills" / "deploy" / "SKILL.md").write_text(
        "---\nname: deploy\ndescription: ship it\n---\nsteps")

    assert [c["name"] for c in commands.available(project)] == ["init", "review"]
    names = {c["name"]: c for c in commands.available(project, project=True, taken=["/review"])}
    assert set(names) == {"init"} and names["init"]["kind"] == "builtin"
    assert commands.expand(project, "/fix-issue 42", project=True) is None
    assert commands.expand(project, "/deploy staging", project=True) is None
    assert commands.expand(project, "/init", project=False).startswith("Look through this repository")
    assert "Do not change any file." in commands.expand(project, "/review", project=False)
    assert commands.expand(project, "/init custom", project=False).endswith("\n\ncustom")
    assert commands.expand(project, "/nothing here", project=False) is None


def test_run_headless_uses_session_workdir_for_hooks_renderer_and_commands(tmp_path, isolated_home, monkeypatch):
    project = tmp_path / "proj"
    project.mkdir()
    session.set_trust(project, True)
    session_dir = session.create(project, interactive=False)
    seen: dict[str, object] = {}
    monkeypatch.setattr(hooks, "attach", lambda ag, sdir, wd: seen.setdefault("hook_cwd", wd))
    monkeypatch.setattr(fhl_config, "credentials_problem", lambda cfg: None)
    monkeypatch.setattr(
        rt.Agent,
        "submit",
        lambda self, text, images=None, **_: (seen.setdefault("submitted", text), ("replied", "ok"))[1],
    )
    rc, summary = ui.run_headless(session_dir, console=Console(file=io.StringIO()), message="/review")
    assert rc == 0 and summary == "ok"
    assert seen["hook_cwd"] == project
    assert str(seen["submitted"]).startswith("Review my uncommitted changes")
