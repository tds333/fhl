"""The arrow-key picker, pasted text and images, the clipboard, Markdown without padding, and the HTML export."""

import io
import re
import subprocess
import sys

from fakes import FakeResponses, call, say
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from fhl import config as fhl_config
from fhl import export, inputs, session, style, tui, ui

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
STYLE = style.pt_style(style.PALETTES["dark"])


def pick(keys, rows, **kw):
    with create_pipe_input() as inp:
        inp.send_text(keys)
        return tui.select("Pick", rows, style=STYLE, input=inp, output=DummyOutput(), **kw)


def test_select_moves_with_arrows_filters_by_typing_and_cancels():
    rows = [("one", "a"), ("two", "b"), ("three", "c")]
    assert pick("\x1b[B\r", rows) == 1
    assert pick("\x1b[B\x1b[B\x1b[B\x1b[A\r", rows) == 1
    assert pick("thr\r", rows) == 2
    assert pick("\x1b", rows) is None
    assert pick("\r", rows, initial=2) == 2
    # A label match wins over an earlier row whose detail matches: "deepseek" picks the DeepSeek service.
    services = [("OpenCode Go", "deepseek-v4.1-flash"), ("DeepSeek", "deepseek-v4-pro")]
    assert pick("deepseek\r", services) == 1


def test_pasted_text_and_images_become_placeholders_that_expand_when_sent(tmp_path):
    (tmp_path / "shot.png").write_bytes(PNG)
    app = ui.Interactive(session.create(tmp_path, interactive=True), tmp_path, pt_output=DummyOutput())
    long = "\n".join(f"line {i}" for i in range(30))
    token = app.on_paste(long)
    assert token == "[Pasted text #1 +30 lines] "
    assert app.on_paste("short paste") == "short paste"
    assert app.on_paste(f"'{tmp_path / 'shot.png'}'") == "[Image #1] "  # a dragged file
    app.images[2] = ("clipboard", PNG)
    text, images, labels, problems = app.compose(f"look {token}and [Image #1] [Image #2] [Image #9]")
    assert text.startswith("look line 0\n") and "line 29" in text and "[Image #1]" in text
    assert [label for label, _ in images] == ["shot.png", "clipboard"] and not problems
    assert labels[0].startswith("[Image #1] shot.png")


def test_clipboard_image_on_macos(monkeypatch):
    def fake_run(args, **kw):
        if args[0] == "osascript" and "PNGf" in args[2]:
            match = re.search(r'POSIX file "(.*?)"', args[2])
            assert match is not None
            path = match.group(1)
            with open(path, "wb") as stream:
                stream.write(PNG)
        return subprocess.CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert inputs.clipboard_image() == PNG
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 0, b"", b""))
    assert inputs.clipboard_image() is None


def test_replies_have_no_padding_around_them():
    buf = io.StringIO()
    r = ui.Renderer(Console(file=buf, force_terminal=False, width=60))
    r.write("Intro.\n\n- a\n- b\n\n| x | y |\n|---|---|\n| 1 | 2 |\n", "text")
    r.close_line()
    lines = buf.getvalue().split("\n")
    assert lines[0] == " ├─ Intro." and all(line == line.rstrip() for line in lines)
    assert "\n\n\n" not in buf.getvalue()


def test_html_export_has_messages_commands_output_and_images(tmp_path):
    srv = FakeResponses(
        [[say("Let me check."), call("bash", 1, command="echo from-the-command")], [say("All **good**.")]]
    )
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        d = session.create(tmp_path, interactive=True)
        app = ui.Interactive(d, tmp_path, pt_output=DummyOutput())
        app.send("what is <here>?", [("clipboard", PNG)])
    finally:
        srv.close()
    page = export.export_html(d)
    assert page.startswith("<!doctype html>") and "what is &lt;here&gt;?" in page
    assert "Let me check." in page and "<strong>good</strong>" in page
    assert "echo from-the-command" in page and "from-the-command\n" not in page.split("<code>")[0]
    assert re.search(r"<pre class=\"out\">from-the-command</pre>", page)
    assert "data:image/png;base64," in page and "Model calls" in page


def test_replay_keeps_long_replies_and_pasted_context_tags(tmp_path):
    import json

    long_reply = "很长的回答。" * 400  # far past the old 3000-character cut
    pasted = '这啥\n{"input": "<context>x</context>\\n\\n本机有个项目"}'
    from fhl.runtime.agent import Agent

    srv = FakeResponses([[say(long_reply)], [say("ok")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        d = session.create(tmp_path, interactive=True)
        agent = Agent(d)
        agent.start()
        agent.submit("first")
        agent.submit(pasted)
    finally:
        srv.close()
    entries = list(export.timeline(d))
    assert next(e["text"] for e in entries if e["kind"] == "assistant") == long_reply
    assert [e["text"] for e in entries if e["kind"] == "user"][-1] == pasted  # not cut at its </context>
    # a journal written before this version: the arguments' JSON cut at 3000 characters, Chinese escaped
    old = json.dumps(
        {"kind": "tool_call", "tool": "finish", "args": json.dumps({"summary": long_reply})[:3000], "ts": 0, "turn": 1}
    )
    (d / "log" / "journal.jsonl").write_text(old + "\n", encoding="utf-8")
    (d / "transcript.json").write_text(
        json.dumps(
            {
                "items": [
                    {
                        "type": "function_call",
                        "call_id": "c1",
                        "name": "finish",
                        "arguments": json.dumps({"summary": long_reply}),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    restored = next(e for e in export.timeline(d) if e["kind"] == "finish")  # still whole in transcript.json
    assert restored["summary"] == long_reply and not restored["partial"]
    (d / "transcript.json").write_text('{"items": []}', encoding="utf-8")  # edited away by the model
    cut = next(e for e in export.timeline(d) if e["kind"] == "finish")
    assert cut["partial"] and long_reply.startswith(cut["summary"]) and len(cut["summary"]) > 400
    buf = io.StringIO()
    r = ui.Renderer(Console(file=buf, width=100))
    r.replay(cut)
    assert "not kept in the log" in buf.getvalue()


def test_new_directory_menu_browses_with_tab_and_submits_with_enter(tmp_path):
    parent = tmp_path / "my project"
    (parent / "nested").mkdir(parents=True)
    (parent / "note.txt").touch()
    with create_pipe_input() as inp:
        app = ui.Interactive(
            session.create(tmp_path, interactive=True), tmp_path, pt_input=inp, pt_output=DummyOutput()
        )
        area = app.make_prompt()
        assert area._suggest("/new @my project/") == [("@my project/nested/", "my project/nested/", "folder")]
        assert area._suggest("/fork @my project/") == [("@my project/nested/", "my project/nested/", "folder")]
        inp.send_text("/new @my\t\rX\r")
        assert area.read() == "/new @my project/nested/"
