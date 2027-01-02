"""Side questions are isolated, temporary, and never run tools."""

import json

import pytest
from fake_providers import FakeAnthropic, FakeChat, text
from fakes import FakeResponses, call, say

from fhl import btw
from fhl.runtime import providers
from fhl.runtime.agent import Agent


@pytest.mark.parametrize("api_format", [providers.RESPONSES, providers.CHAT, providers.ANTHROPIC])
def test_side_question_snapshots_context_and_streams_without_changing_parent(tmp_path, monkeypatch, api_format):
    monkeypatch.setattr(Agent, "credentials", lambda self, *args, **kwargs: ("test-key", "api_key"))
    factory, script = {
        providers.RESPONSES: (FakeResponses, [[say("Side answer")]]),
        providers.CHAT: (FakeChat, [{"content": "Side answer"}]),
        providers.ANTHROPIC: (FakeAnthropic, [[text("Side answer")]]),
    }[api_format]
    server = factory(script)
    try:
        parent = Agent(tmp_path / "parent")
        parent.cfg.update(api_format=api_format, api_base=server.url, model="fake")
        parent.provider = providers.get(api_format)
        parent.prompt = "Original instruction"
        parent.items = [parent.provider.user([{"type": "input_text", "text": "Original message"}])]
        side = btw.Question(parent, "Why?")
        parent.items[0].clear()
        chunks = []
        assert side.answer(chunks.append) == "Side answer"
        assert "".join(chunks) == "Side answer"
        wire = json.dumps(server.requests[0])
        assert all(value in wire for value in ("Original instruction", "Original message", "Why?"))
        assert parent.items == [{}]
    finally:
        server.close()


def test_side_question_never_executes_a_model_tool_call(tmp_path, monkeypatch):
    monkeypatch.setattr(Agent, "credentials", lambda self, *args, **kwargs: ("test-key", "api_key"))
    marker = tmp_path / "not-created"
    server = FakeResponses([[call("bash", 1, command=f"touch {marker}")]])
    try:
        parent = Agent(tmp_path / "parent")
        parent.cfg.update(api_base=server.url)
        side = btw.Question(parent, "Run this")
        assert side.answer() == ""
        assert side.note == btw.TOOL_CALL
        assert not marker.exists()
    finally:
        server.close()


def test_terminal_routes_side_question_while_busy_without_logging_it(monkeypatch):
    from types import SimpleNamespace

    from fhl import ui

    sent = []
    obj = ui.Interactive.__new__(ui.Interactive)
    obj.busy = True
    obj.pastes = {}
    obj.renderer = SimpleNamespace(command=lambda text: pytest.fail("side question entered conversation"))  # ty: ignore[invalid-assignment]
    monkeypatch.setattr(obj, "side_question", sent.append, raising=False)
    assert obj.handle("/btw Why?") is None
    assert sent == ["Why?"]
    assert obj.busy


def test_terminal_side_question_renders_and_cancels_independently(tmp_path, monkeypatch):
    from fhl import session, tui, ui

    app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path)
    asked = []

    def show(question, work, render, after, activity, **kwargs):
        asked.append(question)
        assert render("**answer**", 60)
        assert after() == ""
        assert activity() == []

    monkeypatch.setattr(tui, "side_answer", show)
    app.side_question("Why?")
    assert asked == ["Why?"]
    assert app.asking is None


def test_pending_tool_is_paired_only_in_the_copied_context(tmp_path, monkeypatch):
    monkeypatch.setattr(Agent, "credentials", lambda self, *args, **kwargs: ("test-key", "api_key"))
    server = FakeResponses([[say("Still running")]])
    try:
        parent = Agent(tmp_path / "parent")
        parent.cfg.update(api_base=server.url)
        parent.items = [call("bash", 1, command="long task")]
        before = json.dumps(parent.items)
        assert btw.Question(parent, "Done?").answer() == "Still running"
        assert "still pending" in json.dumps(server.requests[0])
        assert json.dumps(parent.items) == before
    finally:
        server.close()


def test_interrupted_side_question_preserves_streamed_text(tmp_path, monkeypatch):
    def interrupted(agent, token, kind):
        agent._on_stream("response.output_text.delta", {"delta": "Partial answer"})
        raise providers.StreamInterrupted("connection lost")

    monkeypatch.setattr(Agent, "credentials", lambda self, *args, **kwargs: ("test-key", "api_key"))
    monkeypatch.setattr(Agent, "_send_once", interrupted)
    side = btw.Question(Agent(tmp_path / "parent"), "Why?")
    assert side.answer() == "Partial answer"
    assert side.note == btw.CUT_OFF


def test_terminal_side_question_during_turn_does_not_stop_or_record_it(tmp_path, monkeypatch):
    import threading

    from repl_driver import Driver, wait_until

    from fhl import config, session

    monkeypatch.setattr(Agent, "credentials", lambda self, *args, **kwargs: ("test-key", "api_key"))
    release = threading.Event()

    def main(body):
        release.wait(10)
        return [say("Main answer")]

    server = FakeResponses([main, [say("Side answer")], [say("Next answer")]])
    config.save_setting("api_format", "openai-responses")
    config.save_setting("api_base", server.url)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    driver = Driver(session.create(tmp_path, interactive=True), tmp_path)
    try:
        driver.send("Main task\r")
        wait_until(lambda: len(server.requests) == 1)
        driver.send("/btw Why?\r")
        wait_until(lambda: len(server.requests) == 2)
        wait_until(lambda: driver.app.asking == "Side question")
        assert driver.app.busy
        driver.send("\x1b")
        wait_until(lambda: driver.app.asking is None)
        release.set()
        driver.wait_idle()
        driver.turn("Next task")
        assert "Why?" not in json.dumps(server.requests[2])
        assert "Side answer" not in json.dumps(server.requests[2])
    finally:
        release.set()
        driver.quit()
        server.close()


def test_cancelling_side_question_does_not_cancel_parent(tmp_path, monkeypatch):
    import threading

    started = threading.Event()

    def blocked(agent, token, kind):
        started.set()
        agent._cancel.wait(5)
        agent._check_cancel()
        raise AssertionError("cancellation did not interrupt request")

    monkeypatch.setattr(Agent, "credentials", lambda self, *args, **kwargs: ("test-key", "api_key"))
    monkeypatch.setattr(Agent, "_send_once", blocked)
    parent = Agent(tmp_path / "parent")
    side = btw.Question(parent, "Why?")
    worker = threading.Thread(target=side.answer)
    worker.start()
    try:
        assert started.wait(5)
        side.cancel()
        worker.join(5)
        assert not worker.is_alive()
        assert not parent._cancel.is_set()
        assert side.note == btw.CUT_OFF
    finally:
        side.cancel()
        worker.join(5)


def test_request_extra_keeps_gateway_privacy_fields_but_not_tool_overrides(tmp_path):
    parent = Agent(tmp_path / "parent")
    parent.cfg.update(
        api_format=providers.CHAT,
        model="fake",
        request_extra={
            "provider": {"data_collection": "deny"},
            "tools": [{"name": "unwanted"}],
            "tool_choice": "required",
        },
    )
    side = btw.Question(parent, "Why?")
    assert side.extra() == {"provider": {"data_collection": "deny"}, "tool_choice": "none"}


def test_unsupported_provider_and_empty_side_question(tmp_path):
    parent = Agent(tmp_path / "parent")
    parent.cfg["api_format"] = "unsupported"
    side = btw.Question(parent, "Why?")
    assert side.answer() == "" and side.note == btw.UNSUPPORTED
    from fhl import session, ui

    app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path)
    app.side_question("")
    assert app.prefill == "/btw "


def test_claude_tool_call_is_retried_without_executing_tools(tmp_path, monkeypatch):
    from fake_providers import tool_use

    monkeypatch.setattr(Agent, "credentials", lambda self, *args, **kwargs: ("test-key", "api_key"))
    server = FakeAnthropic([[text("Checking"), tool_use("bash", 1, command="exit 99")], [text("Answer")]])
    try:
        parent = Agent(tmp_path / "parent")
        parent.cfg.update(api_format=providers.ANTHROPIC, api_base=server.url, model="claude-test")
        parent.provider = providers.get(providers.ANTHROPIC)
        side = btw.Question(parent, "Why?")
        assert side.answer() == "Answer"
        assert "tool_choice" not in server.requests[0]
        assert server.requests[1]["tool_choice"] == {"type": "none"}
    finally:
        server.close()


@pytest.mark.parametrize("error", ["http", "stream", "auth", "incomplete", "timeout"])
def test_side_question_reports_failures(tmp_path, monkeypatch, error):
    from fhl.runtime import auth

    def respond(agent, token, kind):
        if error == "http":
            raise providers.HTTPStatusError(401, "bad key")
        if error == "stream":
            raise providers.StreamFailure("bad", "bad response", None)
        if error == "auth":
            raise auth.AuthError("sign in required")
        if error == "timeout":
            agent._cancel.wait(5)
            agent._check_cancel()
        return {"status": "incomplete", "output": [say("partial")]}

    monkeypatch.setattr(Agent, "credentials", lambda self, *args, **kwargs: ("test-key", "api_key"))
    monkeypatch.setattr(Agent, "_send_once", respond)
    monkeypatch.setattr(btw, "TIMEOUT", 0.02 if error == "timeout" else 30)
    side = btw.Question(Agent(tmp_path / "parent"), "Why?")
    side.answer()
    assert side.note
    if error == "timeout":
        assert side.note == btw.TIMED_OUT
    if error == "incomplete":
        assert side.note == btw.CUT_OFF


def test_persistent_effort_is_bounded_and_cancel_before_answer_skips_request(tmp_path):
    parent = Agent(tmp_path / "parent")
    parent.cfg["reasoning_effort"] = "persistent"
    side = btw.Question(parent, "Why?")
    disposable = Agent(tmp_path / "disposable")
    side.prepare(disposable, btw.PROMPT)
    assert disposable._summary_request.cfg["reasoning_effort"] == "low"
    side.cancel()
    assert side.answer() == "" and side.note == btw.CUT_OFF


def test_side_answer_modal_can_copy_and_scroll(monkeypatch):
    import threading
    import time

    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    from repl_driver import wait_question, wait_until

    from fhl import style, tui

    copied = []
    release = threading.Event()

    def work(add):
        release.wait(5)
        return "answer"

    monkeypatch.setattr(tui, "copy_to_clipboard", lambda text, output: copied.append(text))
    with create_pipe_input() as inp:
        worker = threading.Thread(
            target=tui.side_answer,
            args=(
                "Why?",
                work,
                lambda text, width: [[("", text)] for _ in range(50)],
                lambda: "",
                list,
            ),
            kwargs={
                "style": style.pt_style(style.PALETTES["dark"]),
                "input": inp,
                "output": DummyOutput(),
                "log": None,
            },
        )
        worker.start()
        try:
            wait_question()
            inp.send_text("c")
            time.sleep(0.2)
            assert not copied
            release.set()
            inp.send_text("\x1b[B\x1b[6~\x1b[A\x1b[5~c")
            wait_until(lambda: copied == ["answer"])
        finally:
            release.set()
            inp.send_text("\x1b")
            worker.join(5)
        assert not worker.is_alive()


def test_side_question_reports_usage_for_each_attempt(tmp_path, monkeypatch):
    from fake_providers import tool_use

    monkeypatch.setattr(Agent, "credentials", lambda self, *args, **kwargs: ("test-key", "api_key"))
    server = FakeAnthropic([[tool_use("bash", 1, command="exit 99")], [text("Answer")]])
    try:
        parent = Agent(tmp_path / "parent")
        parent.cfg.update(api_format=providers.ANTHROPIC, api_base=server.url, model="claude-test")
        parent.provider = providers.get(providers.ANTHROPIC)
        side = btw.Question(parent, "Why?")
        assert side.answer() == "Answer"
        assert side.usage["calls"] == 2
        assert side.usage["input_tokens"] > 0
        assert side.usage["output_tokens"] > 0
    finally:
        server.close()


def test_retry_clears_streamed_text_from_first_attempt(tmp_path, monkeypatch):
    from fake_providers import tool_use

    monkeypatch.setattr(Agent, "credentials", lambda self, *args, **kwargs: ("test-key", "api_key"))
    server = FakeAnthropic([[text("Checking"), tool_use("bash", 1, command="exit 99")], [text("Answer")]])
    try:
        parent = Agent(tmp_path / "parent")
        parent.cfg.update(api_format=providers.ANTHROPIC, api_base=server.url, model="claude-test")
        parent.provider = providers.get(providers.ANTHROPIC)
        chunks = []
        assert btw.Question(parent, "Why?").answer(chunks.append) == "Answer"
        assert "" in chunks and chunks.index("") < chunks.index("Answer")
    finally:
        server.close()


@pytest.mark.parametrize("known", [True, False])
def test_terminal_shows_separate_side_usage(tmp_path, monkeypatch, known):
    from fhl import session, tui, ui

    class FakeQuestion:
        def __init__(self, agent, text):
            self.note = ""
            self.usage = {"calls": 2, "input_tokens": 30, "output_tokens": 10, "cost_usd": 0.125, "cost_known": known}

        def answer(self, delta):
            return "answer"

        def cancel(self):
            pass

    monkeypatch.setattr(btw, "Question", FakeQuestion)
    app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path)

    def show(question, work, render, after, activity, **kwargs):
        details = after()
        assert "2 call(s)" in details and "in 30" in details and "out 10" in details
        assert ("$0.125000" if known else "cost unknown") in details
        assert "not in /usage" in details

    monkeypatch.setattr(tui, "side_answer", show)
    app.side_question("Why?")
