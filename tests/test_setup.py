"""Getting set up and scripting: settings that cannot be read, credentials (none, saved keys), headless sessions."""

import io
import json
import stat
import subprocess
import sys

import pytest
from fakes import FakeResponses, call, meta, say, signed_in_store
from repl_driver import Driver, wait_until

from fhl import cli, session
from fhl import config as fhl_config
from fhl.runtime import auth, providers


# ---- settings ------------------------------------------------------------------------------------------------------ #
def test_settings_that_are_not_valid_json_stop_the_command_line_and_are_never_written_over(isolated_home, capsys):
    isolated_home.mkdir(parents=True)
    broken = '{"model": "gpt-6-astra", "gateway": {"api_base": "http://127.0.0.1:4000/v1"},\n "theme": "dark",}\n'
    (isolated_home / "config.json").write_text(broken)

    assert cli.main(["sessions"]) == 2
    err = capsys.readouterr().err
    assert "config.json is not valid JSON (line 2, column " in err and "Fix it" in err
    with pytest.raises(fhl_config.SettingsError):
        fhl_config.save_setting("theme", "light")  # e.g. /theme in a session that was already open
    assert (isolated_home / "config.json").read_text() == broken
    assert fhl_config.load_settings() == {}


def test_settings_must_be_a_json_object(isolated_home, capsys):
    isolated_home.mkdir(parents=True)
    (isolated_home / "config.json").write_text('["model"]\n')
    assert cli.main(["status"]) == 2
    assert "must hold a JSON object" in capsys.readouterr().err


def test_a_setting_is_saved_next_to_the_others(isolated_home):
    fhl_config.save_setting("model", "gpt-6-astra")
    fhl_config.save_setting("theme", "light")
    assert json.loads((isolated_home / "config.json").read_text()) == {"model": "gpt-6-astra", "theme": "light"}
    names = sorted(p.name for p in isolated_home.iterdir())
    assert "config.json" in names and not any(n.endswith(".tmp") for n in names)  # no temporary file is left


# ---- credentials --------------------------------------------------------------------------------------------------- #
def test_print_mode_without_credentials_says_how_to_get_them_and_sends_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["run", "say hi"]) == 2
    err = capsys.readouterr().err
    assert "fhl login " in err and "fhl login openai" in err and "fhl login anthropic" in err
    assert cli.main(["--api-format", "anthropic", "run", "say hi"]) == 2
    assert "fhl login anthropic" in capsys.readouterr().err
    assert not list(session.sessions_dir().iterdir())  # no session is left behind


def test_a_chatgpt_sign_in_covers_the_openai_preset_without_an_api_key(isolated_home):
    problem = fhl_config.credentials_problem({"api_format": "openai-responses", "auth": "chatgpt"})
    assert problem is not None and "Not signed in with ChatGPT" in problem
    signed_in_store(isolated_home)
    assert fhl_config.credentials_problem({"api_format": "openai-responses", "auth": "chatgpt"}) is None
    assert fhl_config.credentials_problem({"api_format": "openai-responses"}) is None
    assert fhl_config.credentials_problem({"api_format": "openai-responses", "auth": "auto"}) is None
    # an API-key session still asks for its key, even while a sign-in exists
    problem = fhl_config.credentials_problem({"api_format": "openai-responses", "auth": "api_key"})
    assert problem is not None and "OPENAI_API_KEY" in problem


def test_a_gateway_or_a_local_server_needs_no_credentials():
    assert (
        fhl_config.credentials_problem({"api_format": "openai-responses", "api_base": "http://127.0.0.1:4000/v1"})
        is None
    )
    assert (
        fhl_config.credentials_problem({"api_format": "openai-chat", "api_base": "http://127.0.0.1:11434/v1"}) is None
    )
    assert fhl_config.credentials_problem({"api_format": "openai-responses", "auth": "none"}) is None
    problem = fhl_config.credentials_problem({"api_format": "openai-responses"})
    assert problem is not None and "fhl login" in problem


def test_a_saved_api_key_signs_requests_and_is_never_printed(tmp_path, monkeypatch, capsys, isolated_home):
    monkeypatch.setattr(sys, "stdin", io.StringIO("sk-saved-key\n"))
    assert cli.main(["login", "openai"]) == 0
    assert stat.S_IMODE((isolated_home / "auth.json").stat().st_mode) == 0o600
    assert providers.api_key("OPENAI_API_KEY") == "sk-saved-key"
    assert fhl_config.credentials_problem({"api_format": "openai-responses"}) is None
    assert cli.main(["status"]) == 0
    out = capsys.readouterr()
    assert "API key OPENAI_API_KEY: saved" in out.out and "sk-saved-key" not in out.out + out.err

    srv = FakeResponses([[say("hi")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        fhl_config.save_setting("api_key_env", "OPENAI_API_KEY")  # named: another address is not sent it otherwise
        monkeypatch.chdir(tmp_path)
        assert cli.main(["run", "say hi"]) == 0
        assert srv.headers[0]["Authorization"] == "Bearer sk-saved-key"
        monkeypatch.setenv("OPENAI_API_KEY", "sk-from-env")  # the environment comes first
        assert cli.main(["run", "say hi"]) == 0
        assert srv.headers[1]["Authorization"] == "Bearer sk-from-env"
    finally:
        srv.close()

    assert "openai" in fhl_config.load_settings()["connections"]
    assert cli.main(["logout", "openai"]) == 0 and "Removed" in capsys.readouterr().out
    assert auth.Store().api_keys() == {}
    assert "openai" not in fhl_config.load_settings()["connections"]


def test_the_only_credential_decides_the_provider_of_new_sessions(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    fhl_config.save_setting("model", "gpt-6-astra")  # set for the provider before it
    monkeypatch.setattr(sys, "stdin", io.StringIO("sk-ant-saved\n"))
    assert cli.main(["login", "anthropic"]) == 0
    assert "New sessions use Anthropic" in capsys.readouterr().out
    settings = fhl_config.load_settings()
    assert settings["api_format"] == "anthropic" and "model" not in settings
    assert settings["connections"]["current"]["config"]["model"] == "gpt-6-astra"
    cfg = json.loads((session.create(tmp_path, interactive=True) / "session_config.json").read_text())
    assert cfg["api_format"] == "anthropic" and cfg["model"] == "claude-opus-5-5"

    monkeypatch.setattr(sys, "stdin", io.StringIO("sk-openai\n"))  # a second login creates its own connection
    assert cli.main(["login", "openai"]) == 0
    assert "New sessions use OpenAI" in capsys.readouterr().out
    settings = fhl_config.load_settings()
    assert settings["api_format"] == "openai-responses"
    assert settings["connections"]["current"]["config"]["model"] == "gpt-6-astra"
    assert any(p["name"] == "Anthropic" for p in settings["connections"].values())
    assert any(p["name"] == "OpenAI" for p in settings["connections"].values())


def test_a_key_for_another_service_is_saved_under_the_name_config_json_uses(monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("gw-key\n"))
    assert cli.main(["login", "--api-key-env", "GATEWAY_API_KEY"]) == 0
    assert providers.api_key("GATEWAY_API_KEY") == "gw-key"
    assert '"api_key_env": "GATEWAY_API_KEY"' in capsys.readouterr().out
    assert (
        cli.main(["logout", "--api-key-env", "GATEWAY_API_KEY"]) == 0 and providers.api_key("GATEWAY_API_KEY") is None
    )


def test_a_message_without_credentials_is_kept_in_the_input_and_nothing_is_sent(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.delenv("OPENCODE_ZEN_API_KEY", raising=False)
    auth.Store().set_api_key("OPENCODE_API_KEY", "sk-about-to-go")  # so the session starts at the input
    d = session.create(tmp_path, interactive=True)
    drv = Driver(d, tmp_path)
    auth.Store().set_api_key("OPENCODE_API_KEY", None)
    drv.send("hello there\r")
    wait_until(lambda: drv.app.asking == "Set up fhl", what="the ways to sign in")
    drv.send("\x1b")  # not now
    wait_until(
        lambda: drv.prompt.app.is_running and drv.prompt.buffer.text == "hello there",
        what="the message back in the input",
    )
    assert not drv.app.busy and drv.app.prefill == "" and drv.app.turns_started == 0
    assert "Nothing to sign requests with yet: /login brings the choices back." in drv.out
    drv.send("\x15")  # ctrl+u: clear the input, then leave
    drv.quit()


# ---- what the first message carries -------------------------------------------------------------------------------- #
def test_the_persons_own_instructions_come_before_the_projects(tmp_path, isolated_home):
    (tmp_path / "AGENTS.md").write_text("project rules")
    plain = session.context_block(tmp_path)
    assert "user_instructions" not in plain and "<skills>" not in plain  # nothing there, nothing added
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "AGENTS.md").write_text("not read: fhl's config dir\n")
    assert "not read" not in session.context_block(tmp_path)
    mine = tmp_path / "home" / ".agents" / "AGENTS.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("always answer in French\n")
    block = session.context_block(tmp_path)
    assert f'<user_instructions path="{mine}">\nalways answer in French\n</user_instructions>' in block
    assert block.index("always answer in French") < block.index("project rules")
    assert "always answer in French" in session.context_block(tmp_path, project=False)  # theirs, whatever the folder


def test_skills_in_the_fhl_config_home_are_not_read(tmp_path, isolated_home, monkeypatch):
    monkeypatch.setenv("FHL_DATA_HOME", str(tmp_path / "data-home"))
    skill = isolated_home / "skills" / "old-place"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: old-place\ndescription: not read\n---\n")
    assert session.skills(tmp_path) == []
    assert "old-place" not in session.context_block(tmp_path)


def test_skills_are_named_with_their_description_and_the_projects_only_in_a_trusted_folder(
    tmp_path, capsys, monkeypatch
):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    mine = tmp_path / "home" / ".agents" / "skills" / "release"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text(
        "---\nname: release\ndescription: >\n  Cut a release:\n  tag, build, publish.\n---\n# Steps\n"
    )
    shared = tmp_path / "home" / ".agents" / "skills" / "shared"
    shared.mkdir(parents=True)
    (shared / "SKILL.md").write_text("---\nname: shared\ndescription: from the shared folder\n---\n")
    theirs = tmp_path / ".agents" / "skills" / "db-migrations"
    theirs.mkdir(parents=True)
    (theirs / "SKILL.md").write_text('---\ndescription: "Write and test a schema migration"\n---\nbody\n')
    (tmp_path / ".agents" / "skills" / "not-a-skill").mkdir()

    found = session.skills(tmp_path)
    assert [(s["name"], s["description"]) for s in found] == [
        ("release", "Cut a release: tag, build, publish."),
        ("shared", "from the shared folder"),
        ("db-migrations", "Write and test a schema migration"),
    ]
    ignored = tmp_path / ".fhl" / "skills" / "project-only"
    ignored.mkdir(parents=True)
    (ignored / "SKILL.md").write_text("---\nname: project-only\ndescription: not read\n---\n")
    found = session.skills(tmp_path)
    assert [s["name"] for s in found] == ["release", "shared", "db-migrations"]  # .fhl/skills is not a skill dir
    block = session.context_block(tmp_path)
    assert f"- shared: from the shared folder ({shared / 'SKILL.md'})" in block
    assert f"- release: Cut a release: tag, build, publish. ({mine / 'SKILL.md'})" in block
    assert f"- db-migrations: Write and test a schema migration ({theirs / 'SKILL.md'})" in block
    assert "# Steps" not in block  # the model reads a skill when it wants it
    untrusted = session.context_block(tmp_path, project=False)
    assert "release" in untrusted and "db-migrations" not in untrusted

    monkeypatch.chdir(tmp_path)
    assert cli.main(["skills"]) == 0
    out = capsys.readouterr().out
    assert "release" in out and "shared" in out and "db-migrations" not in out  # undecided: project skills omitted
    session.set_trust(tmp_path, True)
    assert cli.main(["skills"]) == 0
    out = capsys.readouterr().out
    assert "release" in out and "db-migrations" in out and str(theirs / "SKILL.md") in out


def test_project_skills_follow_the_agents_md_directories(tmp_path):
    home = tmp_path / "home"
    repo = home / "code" / "repo"
    sub = repo / "pkg" / "mod"
    sub.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for base, body in [
        (home, "home"),
        (home / "code", "code"),
        (repo, "root"),
        (repo / "pkg", "pkg"),
        (sub, "mod"),
    ]:
        skill = base / ".agents" / "skills" / "shared"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(f"---\nname: shared\ndescription: {body}\n---\n")
    assert [(s["name"], s["description"]) for s in session.skills(sub)] == [("shared", "mod")]
    assert [(s["name"], s["description"]) for s in session.skills(repo)] == [("shared", "root")]
    assert [(s["name"], s["description"]) for s in session.skills(home)] == [("shared", "home")]
    assert session.skill_dirs(sub) == [
        tmp_path / "fhl-home" / "skills",
        home / ".agents" / "skills",
        home / "code" / ".agents" / "skills",
        repo / ".agents" / "skills",
        repo / "pkg" / ".agents" / "skills",
        sub / ".agents" / "skills",
    ]
    outside = tmp_path / "outside" / "project"
    deep = outside / "pkg" / "mod"
    deep.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(outside)], check=True)
    for base, body in [(tmp_path / "outside", "above"), (outside, "root"), (outside / "pkg", "pkg"), (deep, "mod")]:
        skill = base / ".agents" / "skills" / "shared"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(f"---\nname: shared\ndescription: {body}\n---\n")
    assert session.skill_dirs(deep) == [
        tmp_path / "fhl-home" / "skills",
        home / ".agents" / "skills",
        outside / ".agents" / "skills",
        outside / "pkg" / ".agents" / "skills",
        deep / ".agents" / "skills",
    ]
    assert [(s["name"], s["description"]) for s in session.skills(deep)] == [("shared", "mod")]


def test_skill_dirs_deduplicates_symlinked_directories(tmp_path, monkeypatch):
    home = tmp_path / "real-home"
    shared = home / ".agents" / "skills"
    shared.mkdir(parents=True)
    link = tmp_path / "home"
    link.symlink_to(home)
    monkeypatch.setenv("HOME", str(link))
    repo = home / "code" / "repo"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".agents").mkdir()
    (repo / ".agents" / "skills").symlink_to(shared)
    assert session.skill_dirs(repo) == [
        tmp_path / "fhl-home" / "skills",
        link / ".agents" / "skills",
        home / "code" / ".agents" / "skills",
    ]


# ---- headless ------------------------------------------------------------------------------------------------------ #
def test_print_mode_expands_bundled_message_skills(tmp_path, monkeypatch):
    srv = FakeResponses([[say("one")], [say("two")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["run", "/review"]) == 0
        assert cli.main(["-c", "run", "/init"]) == 0
    finally:
        srv.close()
    users = [i["content"][0]["text"] for i in srv.requests[1]["input"] if i.get("role") == "user"]
    assert users[0].startswith("<context>") and "Use the `review` skill: read " in users[0]
    assert "Use the `init` skill: read " in users[1] and "$ARGUMENTS" not in users[1]


def test_print_mode_expands_skill_slash_commands(tmp_path, monkeypatch):
    skill = tmp_path / "home" / ".agents" / "skills" / "deploy"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: deploy\ndescription: ship it\n---\nSteps\n")
    srv = FakeResponses([[say("deployed")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["run", "/deploy prod"]) == 0
    finally:
        srv.close()
    task = srv.requests[0]["input"][0]["content"][0]["text"]
    assert "Use the `deploy` skill" in task and str(skill / "SKILL.md") in task and task.rstrip().endswith("prod")


def test_print_mode_uses_a_sessions_disabled_skills_override(tmp_path, monkeypatch):
    skill = tmp_path / "home" / ".agents" / "skills" / "deploy"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: deploy\ndescription: ship it\n---\nSteps\n")
    srv = FakeResponses([[say("one")], [say("two")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        fhl_config.save_setting("disabled_skills", ["deploy"])
        monkeypatch.chdir(tmp_path)
        assert cli.main(["run", "/deploy prod"]) == 0
        first = srv.requests[0]["input"][0]["content"][0]["text"]
        assert "Use the `deploy` skill" not in first and first.rstrip().endswith("/deploy prod")
        d = next(p for p in (tmp_path / "fhl-home" / "sessions").iterdir() if p.is_dir())
        path = d / "session_config.json"
        saved = json.loads(path.read_text(encoding="utf-8"))
        saved["disabled_skills"] = []
        path.write_text(json.dumps(saved), encoding="utf-8")
        assert cli.main(["-c", "run", "/deploy prod"]) == 0
    finally:
        srv.close()
    users = [i["content"][0]["text"] for i in srv.requests[1]["input"] if i.get("role") == "user"]
    assert "Use the `deploy` skill: read " in users[-1] and users[-1].rstrip().endswith("prod")


def test_command_files_are_not_loaded(tmp_path, monkeypatch):
    (tmp_path / ".fhl" / "commands").mkdir(parents=True)
    (tmp_path / ".fhl" / "commands" / "theirs.md").write_text("The project's own way.")
    (auth.config_home() / "commands").mkdir(parents=True)
    (auth.config_home() / "commands" / "mine.md").write_text("My command.")
    session.set_trust(tmp_path, True)
    srv = FakeResponses([[say("done")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["run", "/theirs now"]) == 0
    finally:
        srv.close()
    task = srv.requests[0]["input"][0]["content"][0]["text"]
    assert task.endswith("/theirs now\n") and "project's own way" not in task


def test_print_mode_continues_the_last_session_of_the_directory(tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[say("first done")], [say("The second answer.")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["run", "first task"]) == 0
        assert cli.main(["-c", "--model", "other-model", "run", "and now this"]) == 0
    finally:
        srv.close()
    assert capsys.readouterr().out == "first done\nThe second answer.\n"
    users = [i["content"][0]["text"] for i in srv.requests[1]["input"] if i.get("role") == "user"]
    assert users[0].endswith("first task\n") and users[1] == "and now this"
    assert srv.requests[1]["model"] == "other-model"
    found = session.for_cwd(tmp_path, interactive_only=False)
    assert len(found) == 1 and found[0]["meta"]["status"] == "idle"

    assert cli.main(["--resume", "no-such-session", "run", "x"]) == 2


@pytest.mark.parametrize("previous_calls", [1, 2, 3])
def test_print_mode_resume_gets_a_full_max_turns_budget(tmp_path, monkeypatch, capsys, previous_calls):
    script = [[call("bash", k, command="true")] for k in range(1, previous_calls)]
    script += [[say("first done")], [call("bash", previous_calls, command="true")], [say("second done")]]
    srv = FakeResponses(script)
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["run", "first task", "--json"]) == 0
        first = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        d = session.find(first[0]["id"])
        assert d is not None and meta(d)["turn"] == previous_calls
        config_path = d / "session_config.json"
        config = json.loads(config_path.read_text())
        config["max_turns"] = 2
        config_path.write_text(json.dumps(config))

        monkeypatch.setattr(sys, "stdin", io.StringIO("second task\n"))
        assert cli.main(["run", "--resume", d.name, "-", "--json"]) == 0
        second = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    finally:
        srv.close()
    assert first[-1]["status"] == "done"
    assert second[0]["id"] == first[0]["id"] and second[0]["resumed"] is True
    assert second[-1]["status"] == "replied" and second[-1]["summary"] == "second done"
    assert second[-1]["usage"]["model_calls"] == previous_calls + 2
    assert meta(d)["turn"] == len(srv.requests) == previous_calls + 2
    assert meta(d)["status"] == "idle"
    users = [i["content"][0]["text"] for i in srv.requests[previous_calls]["input"] if i.get("role") == "user"]
    assert len(users) == 2 and users[0].endswith("first task\n") and users[1] == "second task"
    assert any(
        i.get("role") == "assistant" and i["content"][0]["text"] == "first done"
        for i in srv.requests[previous_calls]["input"]
    )


def test_print_mode_reads_the_task_from_standard_input(tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[say("read it")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, "stdin", io.StringIO("explain this failure:\nTraceback ...\n"))
        assert cli.main(["run", "-"]) == 0
        monkeypatch.setattr(sys, "stdin", io.StringIO(""))
        assert cli.main(["run", "-"]) == 2
    finally:
        srv.close()
    assert srv.requests[0]["input"][0]["content"][0]["text"].endswith("explain this failure:\nTraceback ...\n")
    assert len(srv.requests) == 1


def test_the_json_stream_opens_with_the_session_and_closes_with_the_result(tmp_path, monkeypatch, capsys):
    srv = FakeResponses([[call("bash", 1, command="echo hi")], [say("said hi")], [say("Again.")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        assert cli.main(["run", "say hi", "--json"]) == 0
        first = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert cli.main(["-c", "run", "again", "--json"]) == 0
        second = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    finally:
        srv.close()
    assert first[0]["type"] == "session" and first[0]["schema"] == 1 and first[0]["resumed"] is False
    assert [e["type"] for e in first if e["type"] in ("tool_start", "tool_end")] == ["tool_start", "tool_end"]
    assert first[-1]["type"] == "result" and first[-1]["status"] == "done" and first[-1]["summary"] == "said hi"
    assert second[0]["id"] == first[0]["id"] and second[0]["resumed"] is True
    assert second[-1]["status"] == "replied" and second[-1]["summary"] == "Again."


def test_signing_in_over_ssh_says_how_the_browser_gets_back_and_opens_none(monkeypatch, capsys):
    # The sign-in ends at 127.0.0.1 on the machine fhl runs on; a browser on another computer cannot reach it.
    from fhl.runtime import auth

    seen = {}

    def fake_login(store, **kw):
        seen.update(kw)
        raise auth.AuthError("stopped by the test")

    monkeypatch.setattr(auth, "login", fake_login)
    monkeypatch.setenv("SSH_CONNECTION", "10.0.0.2 50000 10.0.0.3 22")
    assert cli.main(["login", "chatgpt"]) == 1
    err = capsys.readouterr().err
    assert "ssh -L 1455:127.0.0.1:1455" in err
    opened = []
    seen["open_browser"]("https://example.invalid/") if seen["open_browser"] else opened.append(1)
    assert not opened  # nothing tries to open a browser on the remote machine
    monkeypatch.delenv("SSH_CONNECTION")
    monkeypatch.delenv("SSH_TTY", raising=False)
    sign_in = cli.remote_sign_in()
    assert sign_in is None or "container" in sign_in


@pytest.mark.parametrize(
    "fields, expected",
    [
        ({"provider": "anthropic"}, "anthropic"),
        ({"api_format": "openai-chat"}, "openai-chat"),
        ({"provider": "anthropic", "api_format": "openai-responses"}, "openai-responses"),
    ],
)
def test_api_format_config_round_trip(isolated_home, fields, expected):
    isolated_home.mkdir(exist_ok=True)
    path = isolated_home / "config.json"
    data = {**fields, "connections": {"one": {"config": fields}}, "request_extra": {"provider": "unchanged"}}
    path.write_text(json.dumps(data))
    settings = fhl_config.read_settings()
    assert settings["api_format"] == settings["connections"]["one"]["config"]["api_format"] == expected
    assert "provider" not in settings and "provider" not in settings["connections"]["one"]["config"]
    assert json.loads(path.read_text()) == data
    fhl_config.save_setting("theme", "light")
    saved = json.loads(path.read_text())
    for config in (saved, saved["connections"]["one"]["config"]):
        assert config["api_format"] == expected
        assert "provider" not in config
    assert saved["request_extra"] == data["request_extra"]
