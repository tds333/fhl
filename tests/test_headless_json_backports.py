"""Structured results for headless startup errors and interruptions, adapted from FreeHand #1059."""

import io
import json
import sys

import pytest
from fakes import FakeResponses, call

from fhl import cli, session
from fhl import config as fhl_config


@pytest.mark.parametrize(
    "args,code",
    [
        (["run", "-"], "empty_task"),
        (["--resume", "no-such-session", "run", "hi"], "session_not_found"),
        (["--fork", "--resume", "missing", "run", "hi"], "session_not_found"),
    ],
)
def test_json_without_a_session_still_has_one_result(args, code, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert cli.main([*args, "--json"]) == 2
    output = capsys.readouterr()
    assert output.err.strip()
    assert json.loads(output.out) == {
        "type": "result",
        "status": "error",
        "summary": output.err.strip(),
        "error_code": code,
    }


def test_ambiguous_resume_never_starts_a_new_session(capsys):
    session.sessions_dir().mkdir(parents=True, exist_ok=True)
    for name in ("example-1", "example-2"):
        (session.sessions_dir() / name).mkdir()
    assert cli.main(["--resume", "example", "run", "test", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error_code"] == "session_not_unique"
    assert len(list(session.sessions_dir().iterdir())) == 2


@pytest.mark.parametrize("as_json", [True, False])
def test_headless_busy_resume_is_a_startup_error(tmp_path, capsys, as_json):
    from fhl.runtime.agent import Agent

    fhl_config.save_setting("api_base", "http://127.0.0.1:1")
    d = session.create(tmp_path, interactive=True)
    with Agent(d)._session_lock():
        args = ["--resume", d.name, "run", "must not be sent"]
        assert cli.main(args + (["--json"] if as_json else [])) == 2
        assert not (d / "transcript.json").exists()
    output = capsys.readouterr()
    assert "already running" in output.err and "Traceback" not in output.err
    if as_json:
        start, end = map(json.loads, output.out.splitlines())
        assert start["type"] == "session"
        assert end["type"] == "result" and end["status"] == "error"
        assert end["session"] == str(d) and "already running" in end["summary"]
        assert end["error_code"] == "session_busy"
    else:
        assert output.out == ""


def test_headless_interrupt_finishes_the_json_stream(tmp_path, monkeypatch, capsys):
    from fhl.runtime.agent import Agent

    srv = FakeResponses([[call("bash", 1, command="true")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        monkeypatch.chdir(tmp_path)
        observe = Agent.observe

        def interrupt(self, kind, **data):
            observe(self, kind, **data)
            if kind == "tool_start":
                raise KeyboardInterrupt

        monkeypatch.setattr(Agent, "observe", interrupt)
        assert cli.main(["run", "run it", "--json"]) == 130
    finally:
        srv.close()
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [e["type"] for e in events][-2:] == ["tool_start", "result"]
    assert events[-1]["status"] == "interrupted" and events[-1]["summary"]
    assert events[-1]["session"] == events[0]["path"]


def test_headless_missing_api_base_finishes_with_a_typed_result(capsys):
    assert cli.main(["--api-format", "openai-chat", "run", "task", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error_code"] == "invalid_request"


def test_headless_login_hint_does_not_echo_custom_configuration(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    name = "EXAMPLE_UNCONFIGURED_NAME"
    monkeypatch.delenv(name, raising=False)
    assert cli.main(["--api-format", "anthropic", "--api-key-env", name, "run", "hi", "--json"]) == 2
    out, err = capsys.readouterr()
    assert name not in err and name not in out
    assert "fhl login anthropic" in err
    assert json.loads(out)["error_code"] == "credentials"
