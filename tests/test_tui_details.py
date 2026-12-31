"""Small things on the screen that read wrong: a stopped command still "Running…", a paste's line count, a question
hidden behind a long paste, cache files offered for @, and your own command's output folded like the model's."""

import json
import subprocess
import time
from typing import Any, cast

from fakes import FakeResponses, call, say
from prompt_toolkit.output import DummyOutput
from repl_driver import Driver, wait_question, wait_until
from rich.console import Console
from rich.text import Text

from fhl import config as fhl_config
from fhl import session, tui, ui
from fhl.inputs import FileIndex


def screen(width=100, height=40):
    log = tui.ScreenLog()
    console = Console(file=log, force_terminal=True, width=width, height=height, highlight=False, color_system=None)  # ty: ignore[invalid-argument-type]
    logc = tui.LogConsole(console, log)
    r = ui.Renderer(console, live=True, draw_spinner=False)
    r.logc, r.live_blocks = logc, True
    return r, log


def shown(log):
    return "\n".join(log.lines)


def test_a_command_stopped_with_esc_reads_as_ran_and_stopped():
    r, log = screen()
    r("model_call", {"turn": 1})
    r("tool_start", {"name": "bash", "args": {"command": "sleep 30; echo done"}})
    assert "Running 1 shell command…" in shown(log)
    r.interrupted()
    text = shown(log)
    assert "Ran 1 shell command · stopped" in text and "Running" not in text and "Interrupted" in text


def test_a_paste_counts_its_lines_as_an_editor_does():
    assert ui.paste_lines("a\nb\n") == 2 and ui.paste_lines("a\nb") == 2 and ui.paste_lines("one") == 1
    assert ui.paste_lines("a\n\n") == 2 and ui.paste_lines("\n" * 25) == 25


def test_a_long_message_keeps_its_end_in_sight():
    r, log = screen()
    r.user("\n".join(f"log line {i}" for i in range(1, 1001)) + "\nHow many lines did I paste?")
    text = shown(log)
    assert "log line 1" in text and "How many lines did I paste?" in text and "… 992 more lines" in text


def test_at_suggestions_leave_out_what_tools_wrote(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "calc.cpython-312.pyc").write_bytes(b"\0")
    (tmp_path / "calc.py").write_text("x = 1\n")
    (tmp_path / "old.pyc").write_bytes(b"\0")
    assert FileIndex(tmp_path).list() == ["calc.py"]
    (tmp_path / ".git").rename(tmp_path / "not-git")  # the walk without git leaves them out too
    assert "calc.py" in FileIndex(tmp_path).list() and not any(".pyc" in f for f in FileIndex(tmp_path).list())


def test_your_own_command_shows_most_of_its_output():
    r, log = screen(height=40)
    r.shell("ls -la", 0, "\n".join(f"file {i}" for i in range(8)))
    text = shown(log)
    assert all(f"file {i}" in text for i in range(8)) and "+" not in text.split("ls -la", 1)[1]
    r.shell("seq 1 500", 0, "\n".join(str(i) for i in range(1, 501)))
    assert "… +473 lines" in shown(log)  # a screen's worth (40 - 12 = 28 lines), then folded


def test_context_says_whether_it_was_edited(tmp_path, monkeypatch):
    srv = FakeResponses([[say("Hi.")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        drv.turn("hello")
        monkeypatch.setenv("VISUAL", "true")  # an editor left without a change
        drv.send("/context\r")
        wait_until(lambda: "The context is unchanged." in drv.out, what="the unchanged note")
        assert "Your edits are sent" not in drv.out
        monkeypatch.setenv("VISUAL", """sh -c 'printf " " >> "$0"'""")  # an edit (still valid JSON)
        drv.send("/context\r")
        wait_until(lambda: "Your edits are sent" in drv.out, what="the edited note")
        drv.quit()
    finally:
        srv.close()


def test_a_command_typed_while_a_command_runs_leaves_its_line_to_finish():
    r, log = screen()
    r("model_call", {"turn": 1})
    r("tool_start", {"name": "bash", "args": {"command": "sleep 15; echo step1"}})
    r.command("/model")
    r.info(Text("/model runs once the model is done", style="dim"))
    r("tool_end", {"name": "bash", "args": {"command": "sleep 15; echo step1"}, "result": "step1\n[exit 0 · 15.2s]"})
    r.close_turn(Text("Worked for 25s"))
    text = shown(log)
    assert "Running" not in text and text.count("Ran 1 shell command") == 1
    assert text.count("sleep 15") <= 1  # not printed again under the command


def test_usage_tells_this_sessions_use_and_names_the_chatgpt_page_only_with_that_sign_in(tmp_path):
    srv = FakeResponses([[say("Hi.")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        drv.turn("hello")
        drv.send("/usage\r")
        wait_until(lambda: "This session: 1 model call ·" in drv.out, what="the usage line")
        assert "chatgpt.com" not in drv.out  # signed in with a key, not with ChatGPT
        drv.quit()
    finally:
        srv.close()


def test_esc_esc_clears_the_input_and_up_brings_it_back(tmp_path):
    srv = FakeResponses([])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        buffer = drv.prompt.buffer
        drv.send("half a thought")
        wait_until(lambda: buffer.text == "half a thought", what="the typing")
        drv.send("\x1b")
        time.sleep(0.3)
        drv.send("\x1b")
        wait_until(lambda: buffer.text == "", what="the input to clear")
        drv.send("\x1b[A")  # ↑
        wait_until(lambda: buffer.text == "half a thought", what="the cleared text to come back")
        drv.send("\x1b")  # Ctrl-D quits only an empty input
        time.sleep(0.3)
        drv.send("\x1b")
        wait_until(lambda: buffer.text == "", what="the input to clear")
        drv.quit()
    finally:
        srv.close()


def test_messages_a_stop_left_unsent_go_back_into_the_input_before_what_is_typed(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="echo $$ > pid; sleep 30")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        buffer = drv.prompt.buffer
        drv.send("run the long job\r")
        wait_until(lambda: (tmp_path / "pid").exists() and (tmp_path / "pid").read_text().strip(), what="the command")
        drv.send("and then this\r")
        wait_until(lambda: drv.app.queued == ["and then this"], what="the message to queue")
        drv.send("typed meanwhile")
        wait_until(lambda: buffer.text == "typed meanwhile", what="the typing")
        drv.send("\x1b")
        drv.wait_idle()
        wait_until(lambda: buffer.text == "and then this\n\ntyped meanwhile", what="the message to come back")
        assert "back in the input" in drv.out
        drv.send("\x1b")  # Ctrl-D quits only an empty input
        time.sleep(0.3)
        drv.send("\x1b")
        wait_until(lambda: buffer.text == "", what="the input to clear")
        drv.quit()
    finally:
        srv.close()


def test_up_on_an_empty_input_takes_back_a_queued_message_before_the_model_reads_it(tmp_path):
    srv = FakeResponses(
        [[call("bash", 1, command="echo $$ > pid; while [ ! -f go ]; do sleep .02; done")], [say("done")]]
    )
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        buffer = drv.prompt.buffer
        drv.send("run the job\r")
        wait_until(lambda: (tmp_path / "pid").exists() and (tmp_path / "pid").read_text().strip(), what="the command")
        drv.send("oops, not this\r")
        wait_until(lambda: drv.app.queued == ["oops, not this"], what="the message to queue")
        drv.send("\x1b[A")  # ↑ on the empty input
        wait_until(lambda: buffer.text == "oops, not this", what="the message to come back")
        assert drv.app.queued == []
        (tmp_path / "go").write_text("", encoding="utf-8")
        drv.wait_idle()
        drv.send("\x1b")
        time.sleep(0.3)
        drv.send("\x1b")
        wait_until(lambda: buffer.text == "", what="the input to clear")
        drv.quit()
    finally:
        srv.close()
    assert len(srv.requests) == 2 and "oops, not this" not in json.dumps(srv.requests[1]["input"])


def test_ctrl_r_searches_what_was_sent_and_puts_the_pick_in_the_input(tmp_path):
    srv = FakeResponses([[say("one")], [say("two")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        buffer = drv.prompt.buffer
        drv.turn("fix the parser")
        drv.turn("write the docs")
        drv.send("half typed")
        wait_until(lambda: buffer.text == "half typed", what="the typing")
        drv.send("\x12")  # Ctrl-R
        wait_question("the picker")
        drv.send("pars\r")  # filter, pick
        wait_until(lambda: drv.prompt.app.is_running and buffer.text == "fix the parser", what="the pick")
        assert "half typed" in buffer.history.get_strings()  # replaced, not lost
        drv.send("\x12")
        wait_question("the second picker")
        drv.send("\x1b")  # cancelled: what was typed comes back
        wait_until(lambda: drv.prompt.app.is_running and buffer.text == "fix the parser", what="the input back")
        drv.send("\x1b")
        time.sleep(0.3)
        drv.send("\x1b")
        wait_until(lambda: buffer.text == "", what="the input to clear")
        drv.quit()
    finally:
        srv.close()


def test_ctrl_g_writes_the_message_in_the_editor_and_shift_enter_is_a_new_line(tmp_path, monkeypatch):
    editor = tmp_path / "editor.sh"
    editor.write_text('#!/bin/sh\nprintf "first line\\nwritten in the editor\\n" > "$1"\n')
    editor.chmod(0o755)
    monkeypatch.setenv("VISUAL", str(editor))
    srv = FakeResponses([])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        buffer = drv.prompt.buffer
        drv.send("draft")
        wait_until(lambda: buffer.text == "draft", what="the typing")
        drv.send("\x07")  # Ctrl-G
        wait_until(lambda: buffer.text == "first line\nwritten in the editor", what="the editor's text")
        assert drv.app.turns_started == 0  # back to read over, not sent
        drv.send("\x1b\x1b")
        wait_until(lambda: buffer.text == "", what="the input to clear")
        for shift_enter in ("\x1b[13;2u", "\x1b[27;2;13~"):  # CSI u, and xterm's modifyOtherKeys
            drv.send("a" + shift_enter + "b")
            wait_until(lambda: buffer.text == "a\nb", what="a new line, not a send")
            drv.send("\x1b\x1b")
            wait_until(lambda: buffer.text == "", what="the input to clear")
        assert drv.app.turns_started == 0
        drv.quit()
    finally:
        srv.close()


def test_a_failing_command_is_said_and_a_typo_is_not_turned_into_another_command(tmp_path, monkeypatch):
    monkeypatch.setenv("EDITOR", "no-such-editor-anywhere")
    monkeypatch.delenv("VISUAL", raising=False)
    srv = FakeResponses([[say("hi")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        drv.turn("hello")
        for broken in ("/export /no/such/dir/x.html", f"/export {tmp_path}", "/context"):
            failures = drv.out.count("failed,")
            drv.send(broken + "\r")
            wait_until(lambda failures=failures: drv.out.count("failed,") > failures, what=f"{broken} to fail")
            drv.wait_idle()  # The error can appear before the prompt restarts.
        drv.send("/qiut\r")
        wait_until(lambda: "No command /qiut" in drv.out, what="the typo")
        wait_until(lambda: drv.prompt.buffer.text == "/qiut", what="the typo back to correct")
        drv.send("\x1b\x1b")
        wait_until(lambda: drv.prompt.buffer.text == "", what="the input to clear")
        before = drv.app.agent
        drv.send("/new\r")
        wait_until(lambda: drv.app.agent is not before, what="a new session")
        drv.quit()
    finally:
        srv.close()


def test_a_model_name_the_service_does_not_list_is_asked_about_not_saved(tmp_path):
    srv = FakeResponses([])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        drv = Driver(session.create(tmp_path, interactive=True), tmp_path)
        drv.app.models = lambda: ["gpt-5", "gpt-5-mini"]
        before = drv.app.agent.cfg["model"]
        drv.send("/model gpt-5-mnii\r")
        wait_until(lambda: not drv.prompt.app.is_running, what="the question")  # a picker, over the input
        wait_question("the model picker")
        drv.send("\r")  # the closest name
        wait_until(lambda: drv.app.agent.cfg["model"] == "gpt-5-mini", what="the name meant")
        wait_until(lambda: drv.prompt.app.is_running, what="the prompt")
        drv.send("/model bogus-xyz\r")
        wait_until(lambda: not drv.prompt.app.is_running, what="the second question")
        wait_question("the second model picker")
        drv.send("\x1b")  # Esc: as it was
        wait_until(lambda: drv.prompt.app.is_running, what="the prompt")
        assert drv.app.agent.cfg["model"] == "gpt-5-mini" and fhl_config.load_settings().get("model") != "bogus-xyz"
        assert before != "bogus-xyz"
        drv.quit()
    finally:
        srv.close()


def test_a_failed_command_is_not_drawn_again_on_every_later_command(monkeypatch):
    r, log = screen()
    drawn = []
    for name in ("write", "replace", "splice"):
        real = getattr(log, name)

        def record(*args, _real=real, **kwargs):
            drawn.append(str(args[-1]))
            return _real(*args, **kwargs)

        monkeypatch.setattr(log, name, record)
    r("model_call", {"turn": 1})
    r("tool_start", {"name": "bash", "args": {"command": "make bad"}})
    assert "Running 0 shell commands" not in shown(log)
    r("tool_end", {"name": "bash", "args": {"command": "make bad"}, "result": "boom\n[exit 2, 0.1s]"})
    assert "Ran 1 shell command · 1 failed" in shown(log)
    r("tool_start", {"name": "bash", "args": {"command": "make good"}})
    r("tool_end", {"name": "bash", "args": {"command": "make good"}, "result": "ok\n[exit 0, 0.1s]"})
    r.gap("reply")
    assert sum("boom" in text for text in drawn) == 1
    text = shown(log)
    assert "Ran 2 shell commands · 1 failed" in text
    assert "$ make bad" in text and "boom" in text and "ok" not in text


def test_expanded_mode_updates_only_the_running_command_block(monkeypatch):
    r, log = screen()
    r.expanded = True
    drawn = []
    for name in ("write", "replace", "splice"):
        real = getattr(log, name)

        def record(*args, _real=real, **kwargs):
            drawn.append(str(args[-1]))
            return _real(*args, **kwargs)

        monkeypatch.setattr(log, name, record)
    r("model_call", {"turn": 1})
    r("tool_start", {"name": "bash", "args": {"command": "make one"}})
    r("tool_end", {"name": "bash", "args": {"command": "make one"}, "result": "first\n[exit 0, 1.0s]"})
    assert "first" in shown(log)
    before = len(drawn)
    r("tool_start", {"name": "bash", "args": {"command": "make two"}})
    r("tool_end", {"name": "bash", "args": {"command": "make two"}, "result": "second\n[exit 0, 1.0s]"})
    r.gap("reply")
    assert not any("first" in text for text in drawn[before:])  # the earlier command stays as drawn
    assert sum("second" in text for text in drawn[before:]) == 1
    assert "first" in shown(log) and "second" in shown(log)


def test_ctrl_o_toggles_the_whole_command_output_in_and_out():
    r, log = screen()
    r("model_call", {"turn": 1})
    r("tool_start", {"name": "bash", "args": {"command": "make one"}})
    r("tool_end", {"name": "bash", "args": {"command": "make one"}, "result": "first line\n[exit 0, 1.0s]"})
    r.gap("reply")
    assert "first line" not in shown(log)
    r.expanded = True
    r.logc.reflow(100, force=True)
    assert "first line" in shown(log) and "$ make one" in shown(log)
    r.expanded = False
    r.logc.reflow(100, force=True)
    assert "first line" not in shown(log) and "Ran 1 shell command" in shown(log)


def test_a_model_call_while_a_command_is_still_running_keeps_the_group():
    r, log = screen()
    r("model_call", {"turn": 1})
    r("tool_start", {"name": "bash", "args": {"command": "make bad"}})
    r("model_call", {"turn": 2})  # early: the command has not reported its end yet
    r("tool_end", {"name": "bash", "args": {"command": "make bad"}, "result": "boom\n[exit 2, 1.0s]"})
    r.gap("reply")
    text = shown(log)
    assert "Ran 1 shell command · 1 failed" in text and text.count("$ make bad") == 1 and "boom" in text


def test_an_interrupted_command_stops_reading_as_running_when_expanded():
    r, log = screen()
    r.expanded = True
    r("model_call", {"turn": 1})
    r("tool_start", {"name": "bash", "args": {"command": "sleep 30"}})
    assert "running" in shown(log)
    r.interrupted()
    text = shown(log)
    assert "running" not in text and "stopped" in text and "Ran 1 shell command · stopped" in text


def test_more_than_three_failures_show_an_overflow_line_and_fold_with_ctrl_o():
    r, log = screen()
    r("model_call", {"turn": 1})
    for n in range(5):
        r("tool_start", {"name": "bash", "args": {"command": f"make bad{n}"}})
        r("tool_end", {"name": "bash", "args": {"command": f"make bad{n}"}, "result": f"boom{n}\n[exit 2, 0.1s]"})
    r.gap("reply")
    text = shown(log)
    assert "Ran 5 shell commands · 5 failed" in text
    assert "boom0" in text and "boom2" in text and "boom3" not in text and "boom4" not in text
    assert "… and 2 more failed (ctrl+o for every command)" in text
    r.expanded = True
    r.logc.reflow(100, force=True)
    text = shown(log)
    assert "boom4" in text and "more failed" not in text
    r.expanded = False
    r.logc.reflow(100, force=True)
    text = shown(log)
    assert "… and 2 more failed" in text and "boom4" not in text


def test_a_successful_folded_command_detail_is_not_redrawn(monkeypatch):
    r, _ = screen()
    r("model_call", {"turn": 1})
    calls = []
    real = r.command_text

    def counting(g, c, i):
        calls.append(i)
        return real(g, c, i)

    monkeypatch.setattr(r, "command_text", counting)
    r("tool_start", {"name": "bash", "args": {"command": "make good"}})
    assert len(calls) == 1  # drawn once (empty) when the command starts
    r("tool_end", {"name": "bash", "args": {"command": "make good"}, "result": "ok\n[exit 0, 0.1s]"})
    assert len(calls) == 1  # folded success has nothing to draw: no redraw


def test_expanded_output_follows_the_running_command_only_when_it_grows(tmp_path, monkeypatch):
    log = tui.ScreenLog()
    app = ui.Interactive(
        session.create(tmp_path, interactive=True),
        tmp_path,
        console=Console(file=log, force_terminal=True, width=100, color_system=None),  # ty: ignore[invalid-argument-type]
        pt_output=DummyOutput(),
    )
    app.log, app.logc = log, tui.LogConsole(app.c, log)
    app.renderer.logc, app.renderer.live_blocks = app.logc, True
    app.renderer.expanded = True
    out = tmp_path / "cmd.out"
    out.write_text("$ echo one\none\n")
    app.renderer("model_call", {"turn": 1})
    app.renderer("tool_start", {"name": "bash", "args": {"command": "echo one"}, "output": str(out)})
    assert "one" in "\n".join(log.lines)
    calls = []
    real = app.logc.redraw_at
    monkeypatch.setattr(app.logc, "redraw_at", lambda n: (calls.append(n), real(n))[1])
    out.write_text("$ echo one\none\ntwo\n")  # written before the first tick: must not be swallowed
    app.follow_running()
    assert calls and "two" in "\n".join(log.lines)
    calls.clear()
    app.follow_running()
    assert calls == []  # nothing new written: no redraw


def test_ctrl_o_toggled_on_mid_command_does_not_swallow_later_growth(tmp_path, monkeypatch):
    log = tui.ScreenLog()
    app = ui.Interactive(
        session.create(tmp_path, interactive=True),
        tmp_path,
        console=Console(file=log, force_terminal=True, width=100, color_system=None),  # ty: ignore[invalid-argument-type]
        pt_output=DummyOutput(),
    )
    app.log, app.logc = log, tui.LogConsole(app.c, log)
    app.renderer.logc, app.renderer.live_blocks = app.logc, True
    out = tmp_path / "cmd.out"
    out.write_text("$ echo one\none\n")
    app.renderer("model_call", {"turn": 1})
    app.renderer("tool_start", {"name": "bash", "args": {"command": "echo one"}, "output": str(out)})
    out.write_text("$ echo one\none\ntwo\n")
    app.expand_last()  # expanded now: draws what the file holds ("two")
    assert "two" in "\n".join(log.lines)
    out.write_text("$ echo one\none\ntwo\nthree\n")
    app.follow_running()
    assert "three" in "\n".join(log.lines)  # growth after the toggle is drawn


def test_ctrl_o_expands_and_folds_the_commands_of_a_full_screen_session(tmp_path):
    log = tui.ScreenLog()
    app = ui.Interactive(
        session.create(tmp_path, interactive=True),
        tmp_path,
        console=Console(file=log, force_terminal=True, width=100, color_system=None),  # ty: ignore[invalid-argument-type]
        pt_output=DummyOutput(),
    )
    app.log, app.logc = log, tui.LogConsole(app.c, log)
    app.renderer.logc, app.renderer.live_blocks = app.logc, True
    app.renderer("model_call", {"turn": 1})
    app.renderer("tool_start", {"name": "bash", "args": {"command": "make one"}})
    app.renderer("tool_end", {"name": "bash", "args": {"command": "make one"}, "result": "first line\n[exit 0, 1.0s]"})
    app.renderer.gap("reply")
    assert "first line" not in "\n".join(log.lines)
    app.expand_last()
    assert app.renderer.expanded and "first line" in "\n".join(log.lines)
    app.expand_last()
    assert not app.renderer.expanded and "first line" not in "\n".join(log.lines)


def test_clear_input_stores_the_expanded_history_form():
    from types import SimpleNamespace

    added = []

    class History:
        def append_string(self, text):
            added.append(text)

    obj = SimpleNamespace(
        buffer=SimpleNamespace(history=History(), text="[Pasted text #1 +2 lines]", reset=lambda: None),
        flash=lambda *a: None,
        host=SimpleNamespace(for_history=lambda text: "the pasted words"),
    )
    tui.InputArea.clear_input(cast(Any, obj))
    assert added == ["the pasted words"]


def test_an_interrupted_command_no_longer_reads_as_running_afterwards():
    r, _log = screen()
    r("model_call", {"turn": 1})
    r("tool_start", {"name": "bash", "args": {"command": "sleep 30"}})
    assert r.doing() == "Running"
    r.interrupted()
    assert r.tool is None and r.doing() != "Running"


def test_clear_is_not_a_new_session_alias(tmp_path):
    from fhl import ui

    source = session.create(tmp_path, interactive=True)
    app = ui.Interactive(source, tmp_path)
    app.handle("/clear .")
    assert app.dir == source
    assert app.prefill == "/clear ."
