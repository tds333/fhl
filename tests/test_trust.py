"""Folder trust, and what fhl promises without a sandbox: commands run with the person's own permissions, and a
folder nobody has said they trust neither adds its AGENTS.md and skills to the context nor runs code of its own when
fhl looks at it."""

import json
import subprocess

import pytest
from fakes import FakeResponses, call, load_runtime, make_session, say, transcript

from fhl import cli, session
from fhl import config as fhl_config
from fhl.inputs import FileIndex
from fhl.runtime import agent as runtime
from fhl.snapshots import Snapshots


def outputs(h):
    return [i["output"] for i in transcript(h) if i.get("type") == "function_call_output"]


# ---- the tool and its commands ------------------------------------------------------------------------------------- #
def test_the_tool_is_bash_with_a_command_description_and_timeout(tmp_path):
    bash = runtime.tool_specs("root")[0]
    assert sorted(bash["parameters"]["properties"]) == ["command", "description", "timeout_s"]
    h = make_session(tmp_path, "http://127.0.0.1:1", sandbox="workspace-write", approval="on-request")
    agent = load_runtime(h).Agent(h)
    agent.load_config()
    # an old session's sandbox setting changes nothing
    assert agent.tools == runtime.tool_specs(agent.user, workdir=agent.cfg.get("workdir"))


def test_commands_run_with_the_persons_permissions(tmp_path):
    # Arguments a model learnt elsewhere (Codex's sandbox_permissions) are not an error: the command just runs.
    (tmp_path / "work" / ".git").mkdir(parents=True)
    srv = FakeResponses(
        [
            [
                call(
                    "bash",
                    1,
                    command="echo hook > .git/hook && echo written",
                    sandbox_permissions="require_escalated",
                    justification="?",
                )
            ],
            [say("done")],
        ]
    )
    try:
        h = make_session(tmp_path, srv.url, sandbox="read-only")
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert (tmp_path / "work" / ".git" / "hook").read_text() == "hook\n"
    assert outputs(h)[0].startswith("written\n[exit 0")
    assert runtime.invalid_arguments("bash", {"command": "ls", "sandbox_permissions": "anything"}) is None


# ---- trust --------------------------------------------------------------------------------------------------------- #
def test_a_new_session_records_whether_its_folder_is_trusted(tmp_path):
    assert session.trust(tmp_path) is None
    undecided = session.create(tmp_path, interactive=True)
    session.set_trust(tmp_path, True)
    assert session.trust(tmp_path) is True and session.trust(tmp_path / "sub") is None
    trusted = session.create(tmp_path, interactive=False)
    session.set_trust(tmp_path, False)
    untrusted = session.create(tmp_path, interactive=True)
    flags = [
        json.loads((d / "session_config.json").read_text())["project_instructions"]
        for d in (undecided, trusted, untrusted)
    ]
    assert flags == [False, True, False]
    cfg = json.loads((untrusted / "session_config.json").read_text())
    assert not {"sandbox", "sandbox_network", "approval"} & set(cfg)


@pytest.mark.parametrize("projects", [{"KEY": {"trusted": True}}, {"KEY": ["trusted"]}, ["KEY"], "KEY"])
def test_a_trust_entry_edited_by_hand_into_something_else_is_asked_again(tmp_path, projects):
    projects = json.loads(json.dumps(projects).replace("KEY", session.project_key(tmp_path)))
    fhl_config.save_setting("projects", projects)
    assert session.trust(tmp_path) is None
    session.create(tmp_path, interactive=True)
    session.set_trust(tmp_path, True)
    assert session.trust(tmp_path) is True


def test_the_trust_question_says_there_is_no_sandbox_and_records_the_answer(tmp_path, monkeypatch):
    from fhl import tui

    (tmp_path / "sub").mkdir()
    asked = []
    monkeypatch.setattr(tui, "select", lambda title, rows, **kw: asked.append((title, rows, kw.get("subtitle"))) or 1)
    assert cli.ask_trust(tmp_path / "sub") is False and session.trust(tmp_path / "sub") is False
    title, rows, subtitle = asked[0]
    assert title == "Do you trust the files in this folder?" and str((tmp_path / "sub").resolve()) in subtitle
    assert "no sandbox" in subtitle and "container" in subtitle
    assert "AGENTS.md" in rows[0][1] and "sandbox" not in json.dumps(rows)
    monkeypatch.setattr(tui, "select", lambda title, rows, **kw: None)  # Esc: no decision, no session
    assert cli.ask_trust(tmp_path) is None and session.trust(tmp_path) is None
    monkeypatch.setattr(tui, "select", lambda title, rows, **kw: 0)
    assert cli.ask_trust(tmp_path) is True and session.trust(tmp_path) is True


def test_an_untrusted_folders_agents_md_is_left_out(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Always answer in French.\n")
    assert "Always answer in French." in session.context_block(tmp_path)
    assert "Always answer in French." not in session.context_block(tmp_path, project=False)


@pytest.mark.parametrize("name", ["AGENTS.md", ".agents/AGENTS.md"])
def test_print_mode_in_an_undecided_folder_writes_and_leaves_its_instructions_out(tmp_path, monkeypatch, capsys, name):
    work = tmp_path / "work"
    work.mkdir()
    (work / name).parent.mkdir(parents=True, exist_ok=True)
    (work / name).write_text("Always answer in French.\n")
    srv = FakeResponses([[call("bash", 1, command="echo x > new.txt")], [say("written")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        monkeypatch.chdir(work)
        assert cli.main(["run", "write new.txt"]) == 0
    finally:
        srv.close()
    assert (work / "new.txt").exists()
    assert "its AGENTS.md and project skills are left out" in capsys.readouterr().err  # the person is told why
    task = srv.requests[0]["input"][0]["content"][0]["text"]
    assert "Always answer in French." not in task and "sandbox" not in task
    assert "sandbox_permissions" not in json.dumps(srv.requests[0]["tools"])


def test_print_mode_in_a_folder_without_instructions_says_nothing_about_trust(tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[say("hi")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["run", "hi"]) == 0
    finally:
        srv.close()
    assert "not trusted" not in capsys.readouterr().err


@pytest.mark.parametrize("flag", [["--sandbox", "read-only"], ["--network"], ["--yolo"]])
def test_the_sandbox_flags_are_gone(flag, capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main([*flag, "run", "hi"])
    assert stopped.value.code == 2 and "error:" in capsys.readouterr().err


# ---- git in a folder nobody has looked at -------------------------------------------------------------------------- #
def test_looking_at_a_repository_does_not_run_its_fsmonitor(tmp_path):
    # A repository's own .git/config can name a command for core.fsmonitor; `git ls-files` would run it, so listing
    # the files for an @ mention in a cloned folder would run code from that folder.
    work, ran = tmp_path / "repo", tmp_path / "fsmonitor-ran"
    work.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=work, check=True)
    (work / "a.txt").write_text("a\n")
    subprocess.run(["git", "config", "core.fsmonitor", f"touch {ran}; false"], cwd=work, check=True)
    subprocess.run(["git", "ls-files", "-co"], cwd=work, capture_output=True, check=False)
    if not ran.exists():
        pytest.skip("this git does not run core.fsmonitor for ls-files")
    ran.unlink()
    assert session.git_root(work) == work.resolve()
    assert "a.txt" in FileIndex(work).list()
    (tmp_path / "session").mkdir()
    snaps = Snapshots(tmp_path / "session", work)
    assert snaps.checkpoint("before") is not None
    assert not ran.exists()


def test_trust_flag_run_only_enables_project_context_for_the_new_session(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    session.set_trust(tmp_path, False)
    (tmp_path / "AGENTS.md").write_text("Always answer in French.")
    srv = FakeResponses([[say("oui")], [say("hi")], [say("again")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        assert cli.main(["run", "--trust", "hello"]) == 0
        assert "not trusted" not in capsys.readouterr().err
        assert "Always answer in French." in json.dumps(srv.requests[0]["input"])
        assert session.trust(tmp_path) is False
        assert cli.main(["run", "hello"]) == 0
        assert "not trusted" in capsys.readouterr().err
        assert "Always answer in French." not in json.dumps(srv.requests[1]["input"])
        assert cli.main(["run", "-c", "--trust", "again"]) == 0
        assert "Ignored for a resumed session: --trust" in capsys.readouterr().err
        assert "Always answer in French." not in json.dumps(srv.requests[2]["input"])
    finally:
        srv.close()


def test_trust_flag_interactive_skips_prompt_and_preserves_session_decision(tmp_path, monkeypatch, capsys):
    from fhl import ui

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli, "ask_trust", lambda cwd: pytest.fail("unexpected trust prompt"))
    seen = []

    def run(app):
        seen.append(app.trusted())
        if len(seen) == 3:
            app.command("/new")
            seen.append(app.trusted())
        return 0

    monkeypatch.setattr(ui.Interactive, "run", run)
    assert cli.main(["--trust"]) == 0
    assert session.trust(tmp_path) is None
    (d,) = session.sessions_dir().iterdir()
    assert cli.main(["--resume", d.name]) == 0
    assert cli.main(["--resume", d.name, "--trust"]) == 0
    assert "Ignored for a resumed session: --trust" in capsys.readouterr().err
    assert seen == [True, True, True, True]
    fork = session.fork(d)
    assert json.loads((fork / "session_config.json").read_text())["project_instructions"]
