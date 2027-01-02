"""Focused branch coverage for the terminal renderer, shell stream and interactive UI helpers."""

import contextlib
import io
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from rich.console import Console, Text

from fhl import session, tui, ui
from fhl.runtime import providers


def make_renderer(tmp_path, live=False, logc=None):
    buf = io.StringIO()
    console = Console(file=buf, width=80, force_terminal=False, color_system=None, highlight=False)
    r = ui.Renderer(console, thinking="full", draw_spinner=False, live=live, workdir=tmp_path, theme="dark")
    r.logc = logc
    return r, buf


def test_markdown_table_rule_and_plain_code_block():
    buf = io.StringIO()
    console = Console(file=buf, width=60, color_system=None)
    console.print(
        ui.Md("# Title\n\n---\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n```\nplain code\n```\n\n```python\nx=1\n```\n")
    )
    out = buf.getvalue()
    assert "Title" in out and "---" in out and "A" in out and "plain code" in out and "x=1" in out

    table: Any = object.__new__(ui._Table)
    table.header = None
    table.body = None
    assert list(table.__rich_console__(console, console.options))
    table.header = SimpleNamespace(row=None)
    table.body = SimpleNamespace(rows=[SimpleNamespace(cells=[SimpleNamespace(content=Text("x"))])])
    assert list(table.__rich_console__(console, console.options))


def test_deferred_changed_wrap_and_gutter_edges(monkeypatch):
    calls = []
    d = ui.Deferred(lambda: Text("x"))
    d.changed()
    d.bind(lambda: calls.append(True))
    d.changed()
    assert calls == [True]

    log = tui.ScreenLog()
    console = Console(file=cast(Any, log), width=20, force_terminal=True, color_system=None)
    text = Text("one\n\ntwo three four five six seven")
    lines = text.wrap(console, 10)
    assert lines
    from rich.containers import Lines

    with monkeypatch.context() as patch:
        patch.setattr(ui, "_rich_wrap", lambda self, console, width, **kw: Lines([Text("   "), Text("next")]))
        assert Text("target").wrap(console, 10)

    buf = io.StringIO()
    plain = Console(file=buf, width=30, color_system=None)
    rendered = ui.gutter(plain, Text(">"), Text("line\n\n\n"))
    assert "line" in rendered.plain


def test_output_head_drain_header_errors_and_short_lines(tmp_path):
    r, _buf = make_renderer(tmp_path)
    out = tmp_path / "cmd.out"
    r.tool_file = str(out)
    out.write_text("$ echo\n" + "x" * (ui.LINE_CHARS * 2 + 5) + "\nafter\n", encoding="utf-8")
    lines, _more = r.output_head(10)
    assert len(lines) >= 2

    out.write_text("one\ntwo\n", encoding="utf-8")
    assert r.output_head(5)[0] == ["one", "two"]
    out.write_text("$ echo\nshort", encoding="utf-8")
    assert r.output_head(5)[0] == ["short"]
    out.write_text("$ " + "y" * (ui.LINE_CHARS * 2) + "\n", encoding="utf-8")
    assert r.output_head(5)[0] == []
    r.tool = ("bash", {"command": "echo one\necho two"})
    out.write_text("$ echo one\n", encoding="utf-8")
    assert r.output_head(5) == ([], 0)
    r.tool = None
    r.tool_file = str(tmp_path)
    assert r.output_head(5) == ([], 0)


def test_renderer_misc_branches(tmp_path, monkeypatch):
    r, _buf = make_renderer(tmp_path)
    r.tool_file = str(tmp_path / "missing")
    r.mark_followed()
    assert r.followed is None
    r.set_theme("dark")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "is_relative_to", lambda self, other: True)
        patch.setattr(Path, "relative_to", lambda self, other: (_ for _ in ()).throw(ValueError()))
        got = r.rel("/absolute")
    assert got == "/absolute"

    stops = []
    r.spinner = SimpleNamespace(enabled=True, stop=lambda: stops.append(True), label="", start=lambda label: None)
    r.open = "text"
    r.partial = "x"
    r.md = []
    r.spinner.label = ""
    r.close_line()
    assert stops

    calls = []
    r.spinner = SimpleNamespace(enabled=True, stop=lambda: calls.append("stop"), label="")
    r.open = None
    r.md = []
    r.partial = ""
    r.emit = lambda line, kind: calls.append((line, kind))
    r.write("a", "text")
    r.write("b", "reasoning")
    assert "stop" in calls

    printed = []
    r.c = SimpleNamespace(print=lambda *a, **k: printed.append(a))
    r.threaded = lambda *a, **k: "threaded"
    r.emit = ui.Renderer.emit.__get__(r, ui.Renderer)
    r.emit("   ", "reasoning")
    r.emit("thinking", "reasoning")
    assert printed

    r2, _ = make_renderer(tmp_path)
    r2.find_title = lambda final=False: None
    r2.title = "T"
    r2.thinking = "full"
    r2.summary = "\nline1\n\nline2"
    r2.summary_shown = 0
    r2.close_line = lambda: None
    r2.gap = lambda *a, **k: None
    r2.spinner = SimpleNamespace(start=lambda label: None)
    r2.settle(finished=True)
    assert r2.title is None

    r3, _ = make_renderer(tmp_path, live=True)
    r3.tool_start("read", {"path": "x"})
    r3, _buf3 = make_renderer(tmp_path, live=False)
    r3.spinner = SimpleNamespace(start=lambda label: None, stop=lambda: None)
    r3.tool_start("bash", {"command": "x"})
    r3.tool_start("read", {"path": "x"})

    r4, buf4 = make_renderer(tmp_path, live=True)
    r4.live_print(ui.Deferred(lambda: Text("block")))
    r4.result("tool", {}, True, ["line"])
    assert "block" in buf4.getvalue()


def test_renderer_tool_end_paths(tmp_path):
    r, buf = make_renderer(tmp_path, live=True)
    r.spinner = SimpleNamespace(stop=lambda: None, start=lambda label: None)
    r.expanded = True
    changes = []
    g: Any = ui.Commands()
    g.block = SimpleNamespace(changed=lambda: changes.append("block"))
    g.printed = True
    g.calls = [{"command": "x", "args": {}, "result": None}]
    g.details = [SimpleNamespace(changed=lambda: changes.append("detail"))]
    r.group = g
    r.tool_end("bash", {"command": "x"}, "out\n[exit 0, 1.0s]")
    assert "block" in changes and "detail" in changes
    assert g.calls[0]["result"] is not None

    # More failures than shown refreshes the overflow detail when the count moves.
    changes.clear()
    g2: Any = ui.Commands()
    g2.block = SimpleNamespace(changed=lambda: changes.append("block"))
    g2.printed = True
    failed = {"command": "bad", "args": {"command": "bad"}, "result": "boom\n[exit 2, 0.1s]"}
    running = {"command": "run", "args": {"command": "run"}, "result": None}
    g2.calls = [dict(failed) for _ in range(3)] + [running]
    g2.details = [SimpleNamespace(changed=lambda: changes.append("d")) for _ in range(4)]
    r.group = g2
    r.tool_end("bash", {"command": "run"}, "boom\n[exit 2, 0.1s]")
    assert "d" in changes

    # bash outside a live group (live and inline), and a non-bash tool.
    r.live = True
    r.group = None
    r.tool_end("bash", {"command": "x"}, "out\n[exit 0, 1.0s]")
    r.live = False
    r.tool_end("bash", {"command": "x"}, "out\n[exit 0, 1.0s]")
    r.tool_end("read", {"path": "x"}, "contents")
    assert "out" in buf.getvalue()

    g3 = ui.Commands()
    g3.block = SimpleNamespace(changed=lambda: None)
    g3.printed = True
    g3.calls = [{"command": "done", "args": {"command": "done"}, "result": "out\n[exit 0, 1.0s]"}]
    g3.details = []
    r.live = True
    r.group = g3
    r.tool_end("bash", {"command": "done"}, "out\n[exit 0, 1.0s]")

    g4 = ui.Commands()
    g4.block = SimpleNamespace(changed=lambda: None)
    g4.printed = True
    g4.calls = [{"command": "run", "args": {"command": "run"}, "result": None}]
    g4.details = []
    r.group = g4
    r.tool_end("bash", {"command": "run"}, "out\n[exit 0, 1.0s]")

    g5 = ui.Commands()
    g5.block = SimpleNamespace(changed=lambda: None)
    g5.printed = True
    bad = {"command": "bad", "args": {"command": "bad"}, "result": "boom\n[exit 2, 0.1s]"}
    g5.calls = [dict(bad) for _ in range(3)] + [{"command": "run", "args": {"command": "run"}, "result": None}]
    g5.details = []
    r.group = g5
    r.tool_end("bash", {"command": "run"}, "boom\n[exit 2, 0.1s]")

    r5, _ = make_renderer(tmp_path, live=True)
    r5.replay({"kind": "unknown"})


def test_shell_stream_inline_and_block_edges(tmp_path):
    r, buf = make_renderer(tmp_path, live=False)
    r.live_blocks = False
    s = ui.ShellStream(r, "echo", "  ", 5)
    s.feed([])
    s.feed([b"line1\n"])
    s.feed(b"part")
    s.inline_partial = "longer"
    s._show_inline("x", False)
    s.out.lines = ["a", "b"]
    s.printed = 0
    s.inline_partial = "partial"
    s._print_complete()
    s.stop()

    s2 = ui.ShellStream(r, "echo", "  ", 5)
    s2.feed(b"line\npartial")
    s2.stop()
    s2.feed(b"tail\n")
    s2.inline_partial = "old"
    s2.out.partial = ""
    s2.finish("", "exit 2")

    s3 = ui.ShellStream(r, "echo", "  ", 5)
    s3.finish("direct output\nsecond\n", "exit 3")
    s4 = ui.ShellStream(r, "echo", "  ", 5)
    s4.finish("", "")
    assert "direct output" in buf.getvalue()

    s3b = ui.ShellStream(r, "echo", "  ", 5)
    s3b.printed = 0
    s3b.out.lines = ["one"]
    s3b.inline_partial = "partial"
    s3b._print_complete()

    s_partial = ui.ShellStream(r, "echo", "  ", 5)
    s_partial.feed(b"partial")
    s_partial.finish("ignored", "")

    s_stop = ui.ShellStream(r, "echo", "  ", 5)
    s_stop.printed = 1
    s_stop.out.lines = ["a"]
    s_stop.inline_partial = "draft"
    s_stop.stop()

    r.live_blocks = True
    s5 = ui.ShellStream(r, "echo", "  ", 5)
    s5.finish("output", "")
    s5.stop()
    r.live_blocks = False
    s_empty = ui.ShellStream(r, "echo", "  ", 5)
    s_empty.stop()


def test_interactive_full_screen_init_and_run(tmp_path, monkeypatch):
    h = session.create(tmp_path, interactive=True)

    class TTY(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr(ui.sys, "stdout", TTY())
    monkeypatch.setattr(ui.sys, "stdin", TTY())
    app = ui.Interactive(h, tmp_path, first="task")
    assert app.log is not None and app.logc is not None
    assert app.prefill == "task"

    monkeypatch.setattr(ui.sys, "stdout", TTY())
    monkeypatch.setattr(ui.connections, "saved_models", lambda cfg: None)
    warmed = []
    monkeypatch.setattr(ui, "warm_models", lambda cfg: warmed.append(cfg))
    monkeypatch.setattr(app, "banner", lambda: None)
    monkeypatch.setattr(app, "refresh_models_later", lambda: None)
    fake_prompt = SimpleNamespace(
        app=SimpleNamespace(
            input=SimpleNamespace(raw_mode=lambda: contextlib.nullcontext()),
            output=object(),
        )
    )
    monkeypatch.setattr(app, "make_prompt", lambda: fake_prompt)
    monkeypatch.setattr(
        ui,
        "TerminalTheme",
        lambda *a: SimpleNamespace(set_auto=lambda on: None, refresh=lambda: None, close=lambda: None),
    )
    monkeypatch.setattr(ui.threading, "Thread", lambda *a, **k: SimpleNamespace(start=lambda: None))
    monkeypatch.setattr(app, "loop", lambda patch_stdout: 0)
    app.log.lines = ["\x1b[31mred\x1b[0m"]
    assert app.run() == 0
    assert warmed
    warmed.clear()
    monkeypatch.setattr(ui.connections, "saved_models", lambda cfg: ["kept"])
    assert app.run() == 0 and not warmed


def test_interactive_observe_context_theme_activity_and_paste(tmp_path, monkeypatch):
    obj: Any = object.__new__(ui.Interactive)
    obj.queue_lock = threading.RLock()
    obj.queued = []
    obj.agent = SimpleNamespace(items=["x"], meta={})
    obj.held = None
    obj.hold_lock = threading.RLock()
    seen = []
    obj.renderer = lambda kind, data: seen.append((kind, data))
    obj._said = "old"
    obj._said_at = 0
    obj.observe("delivered", {})
    obj.observe("retry", {})
    assert obj._said == ""

    obj.agent.cfg = {"context_window": None}
    assert obj.context_edited({"tokens_after_est": 10}) is False

    obj.held = []
    obj.prompt = None
    obj.stage_closed = threading.Event()
    obj.stage_closed.set()
    ui.Interactive.wait_stage(obj, cut=True)

    r = SimpleNamespace(
        theme="dark",
        p=ui.style.PALETTES["dark"],
        set_theme=lambda name: setattr(r, "theme", name),
        mark_followed=lambda: None,
    )
    obj = object.__new__(ui.Interactive)
    obj.renderer = r
    obj.logc = None
    obj.prompt = None
    obj.pt_input = object()
    obj.refresh = lambda: None
    ui.Interactive.apply_theme(obj, "light")
    obj.theme_setting = "dark"
    ui.Interactive.terminal_appearance(obj, "light")

    questions = [SimpleNamespace(input=object(), style=None), SimpleNamespace(input=obj.pt_input, style=None)]
    monkeypatch.setattr(ui.tui, "_questions", questions)
    obj.prompt = SimpleNamespace(app=SimpleNamespace(style="old"))
    ui.Interactive.apply_theme(obj, "dark")
    assert obj.prompt.app.style is not None and questions[1].style is not None

    obj.renderer = SimpleNamespace(
        p=ui.style.PALETTES["dark"],
        stream_chars=0,
        theme="dark",
        doing=lambda: "Writing",
        group=SimpleNamespace(shown=True),
        tool=None,
        phase_t0=time.time(),
        shown_header=None,
    )
    obj.c = SimpleNamespace(width=80)
    obj.turn_t0 = time.time()
    obj.stopping = False
    obj.asking = None
    obj.queued = ["followup"]
    assert ui.Interactive.activity(obj)

    obj.busy = False
    ui.Interactive.interrupt(obj)

    monkeypatch.setattr(ui.inputs, "image_path", lambda data, cwd: Path("/x.png"))
    monkeypatch.setattr(ui.attachments, "read", lambda p: b"x")
    obj.cwd = tmp_path
    obj.add_image = lambda data, label: ""
    obj.pastes = {}
    assert ui.Interactive.on_paste(obj, "hello") == "hello"

    flashes = []
    obj.prompt = SimpleNamespace(flash=lambda text: flashes.append(text))
    ui.Interactive.flash(obj, "note")
    assert flashes == ["note"]

    buf = io.StringIO()
    obj.log = None
    obj.c = SimpleNamespace(
        is_terminal=True, file=buf, width=80, print=lambda *a, **k: None, options=SimpleNamespace(ascii_only=False)
    )
    obj.print_banner = lambda c: None
    obj.renderer = SimpleNamespace(printed=False, last_kind=None)
    obj.resumed = False
    ui.Interactive.banner(obj)
    assert "\x1b[2J" in buf.getvalue()


def test_interactive_replay_hides_steps_from_a_turn_start_and_models_branches(tmp_path, monkeypatch):
    obj: Any = object.__new__(ui.Interactive)
    obj.dir = tmp_path
    obj.agent = SimpleNamespace(meta={"turn": 1})
    calls = []
    obj.renderer = SimpleNamespace(
        notice=lambda text: calls.append(("notice", text)),
        replay=lambda e: calls.append(("replay", e["kind"])),
        end_group=lambda: calls.append(("end",)),
        in_turn=False,
    )
    monkeypatch.setattr(ui, "REPLAY_STEPS", 2)
    monkeypatch.setattr(
        ui.export, "timeline", lambda d: [{"kind": "assistant"}, {"kind": "assistant"}, {"kind": "assistant"}]
    )
    ui.Interactive.replay(obj, resumed=False)
    assert obj.hidden_steps >= 3

    saved = []
    obj.agent = SimpleNamespace(
        cfg={
            "api_format": "openai-responses",
            "api_base": providers.Responses.api_base,
            "model": "m",
            "context_window": 100,
        }
    )

    class InlineThread:
        def __init__(self, target, name, daemon):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(ui.threading, "Thread", InlineThread)
    monkeypatch.setattr(ui.fhl_config, "models_stale", lambda: True)
    monkeypatch.setattr(ui.auth, "Store", lambda: SimpleNamespace(has_login=lambda: True, access_token=lambda: "t"))
    monkeypatch.setattr(ui.fhl_config, "refresh_models", lambda *a, **k: None)
    monkeypatch.setattr(ui.fhl_config, "context_window", lambda model, api_base=None: 100)
    obj.set_session_config = lambda key, value: saved.append((key, value))
    ui.Interactive.refresh_models_later(obj)


def test_interactive_run_loop_and_handle_branches(tmp_path, monkeypatch):
    obj: Any = object.__new__(ui.Interactive)
    obj.log = None
    obj.setup_due = False
    obj.prefill = ""
    obj.first = None
    obj.prompt = SimpleNamespace(read=None, commands={}, skills=[])
    obj.prompt_commands = lambda: (_ for _ in ()).throw(RuntimeError("skills unreadable"))
    reads = iter([KeyboardInterrupt(), "", "hello", "quit"])

    def read(prefill):
        value = next(reads)
        if isinstance(value, BaseException):
            raise value
        return value

    obj.prompt.read = read

    def fake_handle(text):
        if text == "hello":
            raise KeyboardInterrupt()
        return "quit"

    obj.handle = fake_handle
    joined = []
    obj.busy = True
    obj.worker = SimpleNamespace(join=lambda timeout: joined.append(timeout))
    obj.interrupt = lambda: None
    obj.wait_stage = lambda cut=False: None
    obj.release = lambda: None
    notices = []
    obj.renderer = SimpleNamespace(notice=lambda text, style_="": notices.append(text))
    assert ui.Interactive.loop(obj, lambda **k: contextlib.nullcontext()) == 0
    assert joined == [30] and notices

    # Busy with no worker and a non-None log skips the inline notice.
    obj.prompt_commands = lambda: ({}, [])
    obj.prompt.commands, obj.prompt.skills = {}, []
    obj.prompt.read = lambda prefill: (_ for _ in ()).throw(EOFError())
    obj.worker = None
    obj.log = object()
    notices.clear()
    assert ui.Interactive.loop(obj, lambda **k: contextlib.nullcontext()) == 0
    assert not notices

    # handle: busy command deferred, settings error, credentials problem and busy images.
    obj = object.__new__(ui.Interactive)
    obj.renderer = SimpleNamespace(
        command=lambda text: None,
        info=lambda *a, **k: None,
        notice=lambda text, style_="": None,
        user=lambda *a, **k: None,
    )
    obj.busy = True
    obj.prefill = None
    assert ui.Interactive.handle(obj, "/model") is None
    assert obj.prefill == "/model"
    obj.busy = False
    obj.command = lambda text: (_ for _ in ()).throw(ui.fhl_config.SettingsError("broken"))
    obj.say = lambda *a, **k: None
    ui.Interactive.handle(obj, "/help")

    obj.command = lambda text: None
    obj.agent = SimpleNamespace(cfg={})
    obj.cwd = tmp_path
    monkeypatch.setattr(ui.fhl_config, "credentials_problem", lambda cfg: "need credentials")
    monkeypatch.setattr(ui.commands, "expand", lambda *a, **k: None)
    obj.login = lambda: True
    said = []
    obj.say = lambda text, style_="": said.append(text)
    ui.Interactive.handle(obj, "hello")
    assert any("back in the input" in text for text in said)

    monkeypatch.setattr(ui.fhl_config, "credentials_problem", lambda cfg: None)
    obj.busy = True
    obj.compose = lambda text: ("hi", [("img", b"x")], ["label"], [])
    obj.queue_lock = threading.RLock()
    obj.prefill = None
    ui.Interactive.handle(obj, "hello")
    assert obj.prefill == "hello"

    obj.busy = False
    obj.agent = SimpleNamespace(cfg={})
    obj.compose = lambda text: ("hi", [], [], ["problem one"])
    started = []
    obj.start_turn = lambda text, images: started.append((text, images))
    obj.renderer.info = lambda text: started.append(("info", text.plain))
    ui.Interactive.handle(obj, "hello")
    assert started and any(isinstance(item[0], str) and item[0] == "info" for item in started)


def test_interactive_shell_paths(tmp_path, monkeypatch):
    def make_obj():
        obj: Any = object.__new__(ui.Interactive)
        obj.cwd = tmp_path
        obj.prompt = None
        obj.busy = False
        obj.renderer = SimpleNamespace(
            shell=lambda *a: calls.append(("shell",) + a),
            shell_stream=lambda command: stream,
            notice=lambda *a, **k: calls.append(("notice",) + a),
            info=lambda *a, **k: calls.append(("info", a[0].plain)),
        )
        obj.agent = SimpleNamespace(
            cfg={"tool_output_max_chars": 1000},
            queue_message=lambda text: calls.append(("queued", text)),
        )
        obj.agent.add_user_context = lambda text: calls.append(("shared", text))
        obj.wait = lambda label, work, tail=None: (True, work())
        return obj

    calls = []
    stream = SimpleNamespace(
        feed=lambda chunks: None,
        stop=lambda: calls.append(("stream-stop",)),
        finish=lambda output, status: calls.append(("stream-finish", output, status)),
    )

    def fake_run(command, cwd, limit, started=None, output=None):
        if started is not None:
            started(SimpleNamespace(pid=1))
        return 0, "out"

    monkeypatch.setattr(ui.inputs, "run_shell", fake_run)
    monkeypatch.setattr(ui.inputs, "stop_shell", lambda proc: calls.append(("stop-shell", proc)))
    obj = make_obj()
    ui.Interactive.shell(obj, "!")
    ui.Interactive.shell(obj, "!echo hi")
    assert any(c[0] == "shell" for c in calls) and any(c[0] == "shared" for c in calls)

    # SessionBusy when sharing.
    calls.clear()
    obj = make_obj()
    obj.agent.add_user_context = lambda text: (_ for _ in ()).throw(ui.SessionBusy("busy"))
    ui.Interactive.shell(obj, "!echo hi")
    assert any(c[0] == "notice" and "not shared" in c[1] for c in calls)

    # Busy mode queues the shared output.
    calls.clear()
    obj = make_obj()
    obj.busy = True
    ui.Interactive.shell(obj, "!echo hi")
    assert any(c[0] == "queued" for c in calls)

    # Screen path: stopped, interrupted, successful and follow failure.
    obj = make_obj()
    obj.prompt = SimpleNamespace()
    calls.clear()
    stream.feed = lambda chunks: None

    def stopped_wait(label, work, tail=None):
        work()
        return False, None

    obj.wait = stopped_wait
    ui.Interactive.shell(obj, "!echo hi")
    assert any(c[0] == "notice" and "stopped:" in c[1] for c in calls)

    obj = make_obj()
    obj.prompt = SimpleNamespace()

    def interrupted_wait(label, work, tail=None):
        work()
        raise KeyboardInterrupt()

    obj.wait = interrupted_wait
    ui.Interactive.shell(obj, "!echo hi")
    assert any(c[0] == "notice" and c[1] == "stopped" for c in calls)

    # Interrupted/stopped before the process started: no process to stop.
    obj = make_obj()
    obj.prompt = SimpleNamespace()
    obj.wait = lambda label, work, tail=None: (_ for _ in ()).throw(KeyboardInterrupt())
    ui.Interactive.shell(obj, "!never")
    obj = make_obj()
    obj.prompt = SimpleNamespace()
    obj.wait = lambda label, work, tail=None: (False, None)
    ui.Interactive.shell(obj, "!never")

    # A feed failure in the follower thread is ignored.
    obj = make_obj()
    obj.prompt = SimpleNamespace()
    first = [True]

    def flaky_feed(chunks):
        if first[0]:
            first[0] = False
            raise RuntimeError("display glitch")

    stream.feed = flaky_feed

    def slow_wait(label, work, tail=None):
        time.sleep(0.1)
        return True, work()

    obj.wait = slow_wait
    ui.Interactive.shell(obj, "!echo hi")
    assert any(c[0] == "stream-finish" for c in calls)


def test_interactive_start_turn_leftovers_search_takeback_notify_and_config(tmp_path, monkeypatch):
    obj: Any = object.__new__(ui.Interactive)
    obj.agent = SimpleNamespace(reset_cancel=lambda: None, take_inbox=lambda: inbox.pop(0) if inbox else [])
    inbox = [["leftover"]]
    obj.queue_lock = threading.RLock()
    obj.queued = ["queued"]
    obj.turns_started = 0
    obj.turn_t0 = 0.0
    obj.stopping = False
    obj.busy = False
    obj.renderer = SimpleNamespace(
        stream_chars=0,
        user=lambda text: calls.append(("user", text)),
        close_line=lambda: None,
    )
    calls = []
    obj.send = lambda message, images: calls.append(("send", message, images)) or True
    obj.return_pending = lambda: None
    obj.refresh = lambda: None

    class InlineThread:
        def __init__(self, target, name, daemon):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(ui.threading, "Thread", InlineThread)
    ui.Interactive.start_turn(obj, "hello", [])
    assert any(c[0] == "user" and c[1] == "leftover" for c in calls)
    assert obj.queued == [] and obj.busy is False

    # search_history with nothing sent and take_back without queued messages.
    obj.prefill = None
    obj.prompt = SimpleNamespace(
        left="draft",
        flash=lambda text, seconds: calls.append(("flash", text)),
        buffer=SimpleNamespace(history=SimpleNamespace(get_strings=list)),
    )
    ui.Interactive.search_history(obj)
    assert obj.prefill == "draft" and any(c[0] == "flash" for c in calls)

    obj.queued = []
    assert ui.Interactive.take_back(obj) is None

    # notify: bell and macOS system notification.
    monkeypatch.setattr(ui.fhl_config, "load_settings", lambda: {"notify": "bell"})
    written = []
    monkeypatch.setattr(ui.sys, "stdout", SimpleNamespace(write=written.append, flush=lambda: None))
    ui.Interactive.notify(obj, 31, "done")
    assert written == ["\a"]
    monkeypatch.setattr(ui.fhl_config, "load_settings", lambda: {"notify": "system"})
    monkeypatch.setattr(ui.sys, "platform", "darwin")
    ran = []
    monkeypatch.setattr(ui.subprocess, "run", lambda cmd, **k: ran.append(cmd))
    ui.Interactive.notify(obj, 31, "error")
    assert ran and "Turn ended: error" in ran[0][-1]

    # set_config keeps an override picked since --model.
    obj.overrides = {"model": "old"}
    obj.agent = SimpleNamespace(cfg={})
    saved = []
    obj.set_session_config = lambda key, value: saved.append((key, value))
    monkeypatch.setattr(ui.fhl_config, "save_session_setting", lambda *a: saved.append(("session", a)))
    ui.Interactive.set_config(obj, "model", "new")
    assert obj.overrides["model"] == "new"

    # cut_point fallback with no match and with a record far from the found item.
    obj.agent = SimpleNamespace(items=[])
    assert ui.Interactive.cut_point(obj, None, "missing", 0) is None
    obj.agent = SimpleNamespace(
        items=[{"role": "user", "content": f"filler {i}"} for i in range(5)] + [{"role": "user", "content": "target"}]
    )
    assert ui.Interactive.cut_point(obj, {"items": 0}, "target", 0) == 5


def test_interactive_follow_running_and_finish_snapshot(tmp_path, monkeypatch):
    obj = SimpleNamespace(
        renderer=SimpleNamespace(
            expanded=True,
            group=SimpleNamespace(block=object(), printed=True, calls=[{"result": None}], details=[object()]),
            tool_file=str(tmp_path / "missing"),
        )
    )
    ui.Interactive.follow_running(cast(Any, obj))

    obj: Any = object.__new__(ui.Interactive)
    obj.snaps = SimpleNamespace(disabled=None, entries=lambda: [{"commit": "c", "end": "e"}])
    ui.Interactive.finish_snapshot(obj)
    obj.snaps = SimpleNamespace(
        disabled=None,
        entries=lambda: [{"commit": "c"}],
        diff=lambda *a, **k: (_ for _ in ()).throw(ui.SnapshotError("bad")),
        finish=lambda *a: None,
    )
    ui.Interactive.finish_snapshot(obj)


def make_send_obj(tmp_path, submit, *, disabled=None, cfg=None, meta=None, items=None):
    obj: Any = object.__new__(ui.Interactive)
    obj.cwd = tmp_path
    obj.dir = tmp_path / "session"
    obj.dir.mkdir(exist_ok=True, parents=True)
    obj.overrides = {}
    obj.fresh = False
    obj._last_snap = None
    obj.snap_warned = False
    obj.snap_lock = threading.RLock()
    obj._said = "partial reply"
    obj._said_at = len(items or [])
    chats = []
    obj.agent = SimpleNamespace(
        cfg={"context_window": None, "model": "m", **(cfg or {})},
        meta={
            "tool_calls": 0,
            "model_calls": 0,
            "last_context_tokens": 0,
            "turn": 1,
            "input_tokens": 0,
            "output_tokens": 0,
            "cost_known": True,
            **(meta or {}),
        },
        items=list(items or []),
        provider=SimpleNamespace(name=providers.RESPONSES),
        sync=lambda: None,
        tools_gate=None,
    )
    obj.agent.journal = lambda *a, **k: chats.append(("journal", a, k))
    obj.agent.interrupted = lambda: chats.append(("interrupted",))
    obj.agent.save_transcript = lambda *a, **k: chats.append(("save-transcript",))
    obj.agent.save_meta = lambda *a, **k: chats.append(("save-meta",))
    obj.agent.submit = submit
    ready = threading.Event()
    ready.set()

    saved_thens = []

    def checkpoint_async(label, then, after=None):
        saved_thens.append(then)
        return ready

    obj.saved_then = saved_thens
    obj.snaps = SimpleNamespace(
        disabled=disabled,
        checkpoint_async=checkpoint_async,
        finish=lambda *a: None,
    )
    calls = []
    obj.renderer = SimpleNamespace(
        interrupted=lambda: calls.append("interrupted"),
        settle=lambda finished=True: calls.append(("settle", finished)),
        close_line=lambda: calls.append("close-line"),
        close_turn=lambda text: calls.append(("close-turn", text.plain)),
        notice=lambda text, style_="": calls.append(("notice", text)),
    )
    obj.wait_stage = lambda cut=False: None
    obj.return_pending = lambda: None
    obj.finish_snapshot = lambda: None
    obj.messages = lambda *a: []
    obj.save_messages = lambda records, *a: chats.append(("messages", records))
    obj.notify = lambda elapsed, status: None
    return obj, chats, calls


def test_send_stopped_session_busy_errors_and_status_branches(tmp_path, monkeypatch):
    monkeypatch.setattr(ui.hooks, "run_event", lambda *a, **k: None)

    def stopped_submit(text, parts, clear_cancel=False, on_cancel=None, on_accepted=None):
        assert on_cancel is not None
        on_cancel()
        raise ui.Cancelled()

    obj, chats, _calls = make_send_obj(tmp_path / "stopped", stopped_submit, items=[{"role": "user"}])
    monkeypatch.setattr(ui.export, "timeline", lambda d: [])
    assert obj.send("hello") is False
    assert any(c[0] == "journal" and c[1][0] == "assistant" for c in chats)
    assert any(c[0] == "save-transcript" for c in chats)

    obj, _chats, calls = make_send_obj(
        tmp_path / "busy",
        lambda *a, **k: (_ for _ in ()).throw(ui.SessionBusy("busy elsewhere")),
    )
    assert obj.send("hello") is False
    assert any(c[0] == "close-turn" and "busy elsewhere" in c[1] for c in calls)

    obj, _chats, calls = make_send_obj(
        tmp_path / "error",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    assert obj.send("hello") is False
    assert any(c[0] == "close-turn" and "boom" in c[1] for c in calls)

    obj, _chats, calls = make_send_obj(
        tmp_path / "done",
        lambda *a, **k: ("done", "reply"),
        disabled="snapshots disabled here",
        cfg={"context_window": 1000},
        meta={"last_context_tokens": 900},
    )
    assert obj.send("hello") is True
    obj.saved_then[0](None)
    assert any(c[0] == "notice" and "snapshots disabled" in c[1] for c in calls)
    assert any(c[0] == "notice" and "90% full" in c[1] for c in calls)
    assert any(c[0] == "close-turn" and "Worked for" in c[1] for c in calls)

    obj, _chats, calls = make_send_obj(
        tmp_path / "full",
        lambda *a, **k: ("context_full", "too much context"),
    )
    assert obj.send("hello") is False
    assert any(c[0] == "close-turn" and "no longer fits" in c[1] for c in calls)


def test_interactive_credentials_command_copy_start_over_fork_adopt(tmp_path, monkeypatch):
    obj: Any = object.__new__(ui.Interactive)
    obj.agent = SimpleNamespace(
        cfg={"api_format": providers.RESPONSES, "api_key_env": "OPENAI_API_KEY"},
        meta={"auth": "api_key"},
    )
    monkeypatch.setattr(
        ui.auth,
        "Store",
        lambda: SimpleNamespace(
            active=lambda: {"email": "a@b", "refresh_token": "r", "plan_usage": False},
            api_keys=dict,
            has_login=lambda: False,
        ),
    )
    assert any("plan usage not enabled" in line for line in ui.Interactive.credentials(obj))

    # /vim without a prompt and an unknown command falling through to return None.
    obj.prompt = None
    obj.pt_output = object()
    obj.say = lambda *a, **k: None
    monkeypatch.setattr(ui.fhl_config, "save_setting", lambda *a: None)
    ui.Interactive.command(obj, "/vim")
    assert ui.Interactive.command(obj, "/nonsense") is None

    # copy: invalid argument, missing code block, cancelled picker and picked block.
    said = []
    copied = []
    obj.say = lambda text, style_="": said.append(text)
    obj.replies = lambda: ["plain reply"]
    obj.select = lambda *a, **k: None
    monkeypatch.setattr(ui.tui, "copy_to_clipboard", lambda text, output: copied.append(text))
    obj.replies = lambda: ["```a\nx\n```"]
    ui.Interactive.copy(obj, "code")
    assert copied == ["x"]
    obj.replies = lambda: ["plain reply"]
    ui.Interactive.copy(obj, "bad")
    ui.Interactive.copy(obj, "code")
    assert any("Use /copy" in text for text in said) and any("No code block" in text for text in said)
    obj.replies = lambda: ["```a\nx\n```\n```b\ny\n```"]
    ui.Interactive.copy(obj, "code")
    obj.select = lambda *a, **k: 1
    ui.Interactive.copy(obj, "code")
    assert copied and "y" in copied[-1]

    # start_over with a full-screen log.
    obj2: Any = object.__new__(ui.Interactive)
    obj2.resumed = False
    obj2.logc = SimpleNamespace(clear=lambda: None)
    obj2.renderer = SimpleNamespace(
        close_line=lambda: None,
        end_group=lambda: None,
        in_turn=True,
        in_reply=True,
        last_output="x",
        printed=True,
        last_kind="x",
    )
    obj2.c = SimpleNamespace(print=lambda *a, **k: None, width=80)
    obj2.print_banner = lambda c: None
    ui.Interactive.start_over(obj2)

    # fork with nothing said yet.
    obj3: Any = object.__new__(ui.Interactive)
    obj3._wait_snapshot = lambda: None
    obj3.agent = SimpleNamespace(items=[])
    obj3.say = lambda text, style_="": said.append(text)
    ui.Interactive.fork(obj3)
    assert any("Nothing to fork" in text for text in said)

    # adopt_credentials: a session with items cannot adopt.
    monkeypatch.setattr(ui.fhl_config, "credentials_problem", lambda cfg: "need")
    obj4 = SimpleNamespace(agent=SimpleNamespace(cfg={}, items=[1]), busy=False)
    assert ui.Interactive.adopt_credentials(cast(Any, obj4)) is False


def test_models_fetch_warm_diff_and_misc_helpers(tmp_path, monkeypatch):
    obj: Any = object.__new__(ui.Interactive)
    obj.agent = SimpleNamespace(cfg={"api_format": providers.RESPONSES, "api_base": "https://x", "model": "m"})
    obj.model_cache = {}
    monkeypatch.setattr(ui.connections, "saved_models", lambda cfg: ["saved"])
    assert ui.Interactive.models(obj) == ["saved"]

    monkeypatch.setattr(ui.connections, "saved_models", lambda cfg: None)
    obj.model_cache[(providers.RESPONSES, "https://x")] = ["cached"]
    assert ui.Interactive.models(obj) == ["cached"]

    obj.model_cache = {}
    key = ui.models_key(obj.agent.cfg)
    monkeypatch.setitem(ui._models_seen, key, (time.time(), ["seen"]))
    monkeypatch.setattr(ui, "models_now", lambda cfg: ["seen"])
    assert ui.Interactive.models(obj) == ["seen"]

    obj.model_cache = {}
    monkeypatch.delitem(ui._models_seen, key, raising=False)
    obj.wait = lambda label, work: (False, None)
    assert ui.Interactive.models(obj) == []
    obj.wait = lambda label, work: (True, work())
    monkeypatch.setattr(ui, "list_models", lambda cfg: ["listed"])
    assert ui.Interactive.models(obj) == ["listed"]

    # warm_models swallows a failed background fetch.
    cfg = {"api_format": providers.RESPONSES, "api_base": "https://warm"}
    monkeypatch.setattr(ui, "WARM", True)
    monkeypatch.setattr(ui.threading, "Thread", lambda target, name, daemon: SimpleNamespace(start=target))
    monkeypatch.setattr(ui, "list_models", lambda c: (_ for _ in ()).throw(RuntimeError("offline")))
    ui.warm_models(cfg)
    assert ui.models_key(cfg) not in ui._models_warming

    # _fetch_models: sign-in list, anthropic guidance and keyed list, generic list.
    monkeypatch.setattr(ui.providers, "get", lambda name: SimpleNamespace(api_base="https://api.openai.com/v1"))
    monkeypatch.setattr(ui, "plan_signs", lambda cfg: True)
    monkeypatch.setattr(ui.auth, "Store", lambda: SimpleNamespace(access_token=lambda: "tok"))
    monkeypatch.setattr(
        ui.fhl_config,
        "refresh_models",
        lambda *a, **k: [{"slug": "a", "visibility": "list"}, {"slug": "b", "visibility": "hidden"}, {"x": 1}],
    )
    signin = {"api_format": "openai-responses", "api_base": "https://api.openai.com/v1"}
    assert ui._fetch_models(signin) == ["a"]

    monkeypatch.setattr(ui.providers, "request_key", lambda env: "")
    with pytest.raises(ui.connections.DiscoveryGuidance):
        ui._fetch_models({"api_format": "anthropic", "api_base": "https://api.anthropic.com", "api_key_env": "K"})
    monkeypatch.setattr(ui.providers, "request_key", lambda env: "key")
    monkeypatch.setattr(ui.fhl_config, "refresh_models", lambda *a, **k: [{"slug": "claude"}])
    assert ui._fetch_models(
        {"api_format": "anthropic", "api_base": "https://api.anthropic.com", "api_key_env": "K"}
    ) == ["claude"]
    monkeypatch.setattr(ui.auth, "list_models", lambda key, base: [{"slug": "generic"}])
    assert ui._fetch_models(
        {"api_format": "openai-chat", "api_base": "https://gw/v1", "api_key_env": "K", "auth": "api_key"}
    ) == ["generic"]
    monkeypatch.setattr(ui.providers, "request_key", lambda env: "")
    assert ui._fetch_models({"api_format": "custom", "api_base": "https://x", "auth": "api_key"}) == []

    # diff_view truncates a long diff and adds the remaining-lines note.
    diff = "diff --git a/f b/f\n" + "".join(f"+line{i}\n" for i in range(ui.DIFF_LINES + 5))
    rendered = ui.diff_view([("M", "f", "3", "1")], diff, "since", 80)
    assert rendered

    rows = ui.session_rows(
        [
            {
                "title": "T",
                "turns": 2,
                "updated": time.time(),
                "cwd": tmp_path,
                "meta": {"cost_usd": 0.5, "cost_known": True, "auth": "chatgpt"},
            }
        ],
        folders=True,
    )
    assert "≈$0.50" in rows[0][1]

    out = io.StringIO()
    events = ui.JsonEvents(out)
    events("transcript_edit", {"when": "mid-turn", "before": 1})
    assert "context_edit" in out.getvalue()

    assert ui._session_workdir(tmp_path / "missing", tmp_path) == tmp_path.resolve()


def _rewind_obj(tmp_path, monkeypatch, *, shown, records, items, snaps, answers, overwrite_ok=False):
    obj: Any = object.__new__(ui.Interactive)
    obj.dir = tmp_path
    agent_items = list(items)
    obj.agent = SimpleNamespace(
        items=agent_items,
        cut_items=lambda cut: agent_items.__delitem__(slice(cut, None)),
        notes=[],
        save_transcript=lambda: calls.append("save-transcript"),
        journal=lambda *a, **k: calls.append(("journal", a)),
        save_meta=lambda: calls.append("save-meta"),
    )
    obj._wait_snapshot = lambda: None
    obj.snaps = snaps
    said = []
    obj.say = lambda text, style_="": said.append((text, style_))
    answers = iter(answers)
    obj.select = lambda *a, **k: next(answers)
    redraw = []
    obj.redraw_conversation = lambda: redraw.append(True)
    obj.messages = lambda: list(records)
    obj.save_messages = lambda recs: calls.append(("messages", recs))
    obj.overwrite_ok = lambda exc: overwrite_ok
    obj.prefill = ""
    obj.fresh = False
    calls = []
    monkeypatch.setattr(ui.export, "timeline", lambda d: shown)
    return obj, said, calls, redraw


def _snaps(changes=(), restore=None, conflict=False):
    calls = []

    def restore_to(commit, require_end=False, force=False):
        calls.append(("restore", commit, force))
        if callable(restore):
            return restore(commit, force)

    def changes_since(commit):
        calls.append(("changes", commit))
        if callable(changes):
            return changes(commit)
        return list(changes)

    obj = SimpleNamespace(
        disabled=None,
        changes_since=changes_since,
        has_checkpoint=lambda commit: True,
        restore_to=restore_to,
        calls=calls,
    )
    return obj


def test_rewind_early_exits_and_cancelled_pickers(tmp_path, monkeypatch):
    snaps = _snaps(changes=[])
    obj, said, _calls, _redraw = _rewind_obj(
        tmp_path, monkeypatch, shown=[], records=[], items=[], snaps=snaps, answers=[]
    )
    ui.Interactive.rewind(obj)
    assert any("Nothing to rewind" in text for text, _ in said)

    shown = [{"kind": "user", "text": "hi"}]
    obj, said, _calls, _redraw = _rewind_obj(
        tmp_path,
        monkeypatch,
        shown=shown,
        records=[],
        items=[{"role": "user", "content": "hi"}],
        snaps=snaps,
        answers=[None],
    )
    ui.Interactive.rewind(obj)

    obj, said, _calls, _redraw = _rewind_obj(
        tmp_path, monkeypatch, shown=[{"kind": "user", "text": "gone"}], records=[], items=[], snaps=snaps, answers=[0]
    )
    ui.Interactive.rewind(obj)
    assert any("Nothing to restore" in text for text, _ in said)

    def changes_fail(commit):
        raise ui.SnapshotError("cannot read")

    snaps2 = _snaps(changes=changes_fail)
    obj, said, _calls, _redraw = _rewind_obj(
        tmp_path,
        monkeypatch,
        shown=[{"kind": "user", "text": "hello"}],
        records=[{"items": 0, "commit": "c", "time": 1}],
        items=[{"role": "user", "content": "hello"}],
        snaps=snaps2,
        answers=[0, 0],
    )
    ui.Interactive.rewind(obj)
    assert snaps2.calls == [("changes", "c")]
    assert any("Rewound to before" in text for text, _ in said)

    # A record without a commit skips the snapshot lookup and offers the conversation only.
    obj, said, _calls, _redraw = _rewind_obj(
        tmp_path,
        monkeypatch,
        shown=[{"kind": "user", "text": "hello"}],
        records=[],
        items=[{"role": "user", "content": "hello"}],
        snaps=_snaps(changes=[]),
        answers=[0, 1],
    )
    ui.Interactive.rewind(obj)


def test_rewind_restores_conversation_code_conflicts_and_errors(tmp_path, monkeypatch):
    shown = [{"kind": "user", "text": "hello"}]
    items = [{"role": "user", "content": "hello"}, {"role": "assistant", "content": "reply"}]
    records = [{"items": 0, "commit": "c", "time": 1}]

    snaps = _snaps(changes=[("M", "f")])
    obj, said, calls, redraw = _rewind_obj(
        tmp_path, monkeypatch, shown=shown, records=records, items=items, snaps=snaps, answers=[0, 1]
    )
    ui.Interactive.rewind(obj)
    assert obj.agent.items == [] and obj.prefill == "hello" and redraw
    assert obj.agent.notes and any("kept the changes" in note for note in obj.agent.notes)
    assert any(c[0] == "journal" for c in calls)

    snaps = _snaps(changes=[("M", "f")])
    obj, _said, _calls, _redraw = _rewind_obj(
        tmp_path, monkeypatch, shown=shown, records=records, items=items, snaps=snaps, answers=[0, 0]
    )
    ui.Interactive.rewind(obj)
    assert ("restore", "c", False) in snaps.calls and not obj.agent.notes

    def conflict_then_ok(commit, force=False):
        if not force:
            raise ui.SnapshotConflict(["f"])
        return []

    snaps = _snaps(changes=[("M", "f")], restore=conflict_then_ok)
    obj, _said, _calls, _redraw = _rewind_obj(
        tmp_path,
        monkeypatch,
        shown=shown,
        records=records,
        items=items,
        snaps=snaps,
        answers=[0, 2],
        overwrite_ok=True,
    )
    ui.Interactive.rewind(obj)
    assert ("restore", "c", True) in snaps.calls and obj.agent.notes
    assert obj.agent.items == items  # code only keeps the conversation

    def conflict_denied(commit, force=False):
        raise ui.SnapshotConflict(["f"])

    snaps = _snaps(changes=[("M", "f")], restore=conflict_denied)
    obj, said, _calls, _redraw = _rewind_obj(
        tmp_path,
        monkeypatch,
        shown=shown,
        records=records,
        items=items,
        snaps=snaps,
        answers=[0, 2],
        overwrite_ok=False,
    )
    ui.Interactive.rewind(obj)

    def fail_restore(commit, force=False):
        raise ui.SnapshotError("restore failed")

    snaps = _snaps(changes=[("M", "f")], restore=fail_restore)
    obj, said, _calls, _redraw = _rewind_obj(
        tmp_path, monkeypatch, shown=shown, records=records, items=items, snaps=snaps, answers=[0, 2]
    )
    ui.Interactive.rewind(obj)
    assert any("could not be restored" in text for text, _ in said)


def test_put_back_and_undo_paths(tmp_path, monkeypatch):
    obj: Any = object.__new__(ui.Interactive)
    obj.snaps = SimpleNamespace(overwritten=None)
    assert ui.Interactive.put_back(obj) is False
    obj.snaps = SimpleNamespace(overwritten=("before", []))
    assert ui.Interactive.put_back(obj) is False and obj.snaps.overwritten is None

    said = []
    obj.say = lambda text, style_="": said.append((text, style_))
    obj.snaps = SimpleNamespace(overwritten=("before", ["a"]))
    obj.select = lambda *a, **k: 0
    assert ui.Interactive.put_back(obj) is False
    obj.select = lambda *a, **k: 1

    def fail_paths(before, paths):
        raise ui.SnapshotError("bad restore")

    obj.snaps = SimpleNamespace(overwritten=("before", ["a"]), restore_paths=fail_paths)
    assert ui.Interactive.put_back(obj) is True
    assert obj.snaps.overwritten == ("before", ["a"])
    assert any("could not be restored" in text for text, _ in said)

    obj.agent = SimpleNamespace(notes=[])
    obj.snaps = SimpleNamespace(overwritten=("before", ["a"]), restore_paths=lambda b, p: [])
    assert ui.Interactive.put_back(obj) is True
    assert any("Put back 0 files" in text for text, _ in said)
    obj.snaps = SimpleNamespace(overwritten=("before", ["a"]), restore_paths=lambda b, p: [("M", "a")])
    assert ui.Interactive.put_back(obj) is True
    assert obj.agent.notes and "put back their own changes" in obj.agent.notes[-1]

    # undo paths
    obj = object.__new__(ui.Interactive)
    obj._wait_snapshot = lambda: None
    obj.say = lambda text, style_="": said.append((text, style_))
    obj.snaps = SimpleNamespace(disabled="undo is off")
    ui.Interactive.undo(obj)
    obj.snaps = SimpleNamespace(disabled=None, overwritten=("b", ["a"]), entries=list)
    obj.put_back = lambda: True
    ui.Interactive.undo(obj)
    obj.put_back = lambda: False
    obj.snaps = SimpleNamespace(disabled=None, overwritten=None, entries=list)
    ui.Interactive.undo(obj)

    dropped = []
    obj.snaps = SimpleNamespace(
        disabled=None,
        overwritten=None,
        entries=lambda: [{"commit": "c", "label": "work"}],
        changes_since=lambda c: [],
        drop=lambda c: dropped.append(c),
    )
    ui.Interactive.undo(obj)
    assert dropped == ["c"]

    obj.snaps = SimpleNamespace(
        disabled=None,
        overwritten=None,
        entries=lambda: [{"commit": "c", "label": "work"}],
        changes_since=lambda c: [("M", str(i)) for i in range(31)],
    )
    listings = []
    obj.renderer = SimpleNamespace(info=listings.append)
    obj.select = lambda *a, **k: 0
    ui.Interactive.undo(obj)
    assert "1 more" in listings[0].plain
    assert any(text == "Kept." for text, _ in said)

    undo_calls = []

    def conflict_undo(force=False):
        undo_calls.append(force)
        if not force:
            raise ui.SnapshotConflict(["f"])
        return "before", [("M", "f")]

    obj.agent = SimpleNamespace(notes=[])
    obj.snaps = SimpleNamespace(
        disabled=None,
        overwritten=None,
        entries=lambda: [{"commit": "c", "label": "work"}],
        changes_since=lambda c: [("M", "f")],
        undo=conflict_undo,
    )
    obj.select = lambda *a, **k: 1
    obj.overwrite_ok = lambda exc: False
    ui.Interactive.undo(obj)
    assert undo_calls == [False]

    obj.overwrite_ok = lambda exc: True
    ui.Interactive.undo(obj)
    assert undo_calls == [False, False, True] and obj.agent.notes

    def fail_undo(force=False):
        raise ui.SnapshotError("boom")

    obj.snaps = SimpleNamespace(
        disabled=None,
        overwritten=None,
        entries=lambda: [{"commit": "c", "label": "work"}],
        changes_since=lambda c: [("M", "f")],
        undo=fail_undo,
    )
    ui.Interactive.undo(obj)
    assert any("could not be restored" in text for text, _ in said)


def test_resume_actions_and_switching_sessions(tmp_path, monkeypatch):
    from fhl import inputs

    current = tmp_path / "current"
    current.mkdir()
    other = tmp_path / "other"
    other.mkdir()

    sessions = [{"path": other, "title": "Other", "meta": {}, "turns": 1, "updated": time.time(), "cwd": other}]
    monkeypatch.setattr(session, "for_cwd", lambda cwd: sessions)
    monkeypatch.setattr(session, "all_sessions", lambda: sessions)
    trash_calls = []
    monkeypatch.setattr(session, "trash", lambda path: (_ for _ in ()).throw(OSError("locked")))
    monkeypatch.setattr(session, "set_title", lambda path, title: trash_calls.append((path, title)))

    obj: Any = object.__new__(ui.Interactive)
    obj.dir = current
    obj.cwd = current
    said = []
    obj.say = lambda text, style_="": said.append(text)
    obj.ask = lambda *a, **k: "Renamed"
    obj.open = lambda path, **kwargs: None
    obj.forget_inputs = lambda: None
    obj.start_over = lambda: None
    answers = [
        ("rename", 0),
        ("delete", 0),
        0,
        ("delete", 0),
        1,
        ("all", None),
        None,
    ]

    def select(*a, **k):
        value = answers.pop(0)
        if value == ("rename", 0) and not obj.ask_text:
            obj.ask_text = True
            return value
        return value

    obj.ask_text = False
    obj.select = select
    # First rename returns the default "Renamed"; second delete prompt is cancelled, then the delete fails.
    ui.Interactive.resume(obj)
    assert trash_calls == [(other, "Renamed")]
    assert any("Not deleted: locked" in text for text in said)

    # A picked session in another folder moves cwd and updates a project history.
    obj2: Any = object.__new__(ui.Interactive)
    obj2.dir = current
    obj2.cwd = current
    obj2.say = lambda text, style_="": said.append(text)
    obj2.select = lambda *a, **k: 0
    opened = []
    obj2.open = lambda path, **kwargs: opened.append(path)
    obj2.forget_inputs = lambda: None
    obj2.start_over = lambda: None
    history = inputs.ProjectHistory(str(tmp_path / "history"), current)
    obj2.prompt = SimpleNamespace(files=None, buffer=SimpleNamespace(history=history))
    ui.Interactive.resume(obj2)
    assert opened == [other] and obj2.cwd == other and history.cwd == str(other)
    assert any("works in" in text for text in said)

    # Same folder, no prompt: only the session switches.
    same = tmp_path / "same"
    same.mkdir()
    sessions[:] = [{"path": same, "title": "Same", "meta": {}, "turns": 0, "updated": time.time(), "cwd": current}]
    obj3: Any = object.__new__(ui.Interactive)
    obj3.dir = current
    obj3.cwd = current
    obj3.say = lambda text, style_="": said.append(text)
    obj3.select = lambda *a, **k: 0
    obj3.open = lambda path, **kwargs: None
    obj3.forget_inputs = lambda: None
    obj3.start_over = lambda: None
    obj3.prompt = None
    ui.Interactive.resume(obj3)
    assert obj3.cwd == current

    # Non-project history is left alone.
    obj4 = SimpleNamespace(**vars(obj3))
    obj4.dir = current
    obj4.cwd = current
    obj4.prompt = SimpleNamespace(files=None, buffer=SimpleNamespace(history=object()))
    obj4.say = lambda text, style_="": None
    obj4.select = lambda *a, **k: 0
    obj4.open = lambda path, **kwargs: None
    obj4.forget_inputs = lambda: None
    obj4.start_over = lambda: None
    ui.Interactive.resume(cast(Any, obj4))


def test_login_chatgpt_branch_variants_and_shared_key_rejected(tmp_path, monkeypatch):
    obj: Any = object.__new__(ui.Interactive)
    obj.prompt = None
    obj.c = SimpleNamespace(print=lambda *a, **k: None)
    said = []
    obj.say = lambda text, style_="": said.append(text)
    obj.wait = lambda label, work: (True, work())
    monkeypatch.setattr(ui.cli, "remote_sign_in", lambda: None)
    monkeypatch.setattr(ui.Interactive, "use_connection", lambda *a, **k: None)

    def fake_login(store, notify, open_browser):
        notify("Open the link:\nhttps://example.com/login")
        return {"subject": "u", "plan_usage": True}, False

    monkeypatch.setattr(ui.auth, "login", fake_login)
    ui.Interactive.login_chatgpt(obj)
    assert any("Signed in with ChatGPT" in text for text in said)
    assert not any("count toward your ChatGPT plan" in text for text in said)

    from test_ui_account_commands import make_ui

    obj, _calls = make_ui(tmp_path, monkeypatch)
    obj.login_key = ui.Interactive.login_key.__get__(obj, type(obj))
    monkeypatch.setattr(ui.cli, "KEY_SERVICES", {"openai": ("OpenAI", providers.RESPONSES, "OPENAI_API_KEY")})
    monkeypatch.setattr(ui.fhl_config, "service_places", lambda service: {})
    monkeypatch.setattr(ui.fhl_config, "SERVICES", {"openai": {}})
    monkeypatch.setattr(ui.fhl_config, "shared_key", lambda service: ("Anthropic", "ANTHROPIC_API_KEY", "existing"))
    monkeypatch.setattr(ui.auth, "Store", lambda: SimpleNamespace(path=tmp_path / "auth.json"))
    obj.ask_places = lambda service, label: {"region": "good"}
    obj.select = lambda *a, **k: 1
    obj.secret = lambda *a, **k: "typed-key"
    saved = []
    monkeypatch.setattr(ui.cli, "save_key", lambda *a, **k: saved.append((a, k)) or (["saved"], False))
    obj.login_key("openai")
    assert saved and "typed-key" in str(saved[0])


def test_choose_provider_updates_overrides(tmp_path, monkeypatch):
    from test_ui_account_commands import make_ui

    from fhl import connections

    obj, _calls = make_ui(tmp_path, monkeypatch)
    items = [{"id": "one", "name": "One", "config": {"api_format": providers.RESPONSES, "model": "m"}}]
    monkeypatch.setattr(connections, "overview", lambda: {"active": "one", "items": items})
    monkeypatch.setattr(connections, "mutate", lambda request: {"ok": True})
    monkeypatch.setattr(connections, "credential", lambda cfg: {"ready": True})
    monkeypatch.setattr(ui.fhl_config, "CONNECTION_SETTINGS", ["connection_id"])
    monkeypatch.setattr(
        ui.fhl_config,
        "new_config",
        lambda cwd, interactive=True: {
            "api_format": providers.RESPONSES,
            "model": "m2",
            "connection_id": "one",
            "connection_settings": None,
        },
    )
    obj.overrides = {"connection_id": "old"}
    obj.choose_provider("one")
    assert obj.overrides["connection_id"] == "one"


def test_run_headless_problem_and_keyboard_interrupt_paths(tmp_path, monkeypatch):
    h = session.create(tmp_path, interactive=False)
    buf = io.StringIO()
    console = Console(file=buf, color_system=None, width=80)
    monkeypatch.setattr(ui.hooks, "attach", lambda *a: None)
    monkeypatch.setattr(ui.fhl_config, "credentials_problem", lambda cfg: "missing credentials")
    out = io.StringIO()
    rc, _summary = ui.run_headless(h, console=console, json_out=out, message="hello")
    assert rc == 2 and "missing credentials" in buf.getvalue()
    events = [json.loads(line) for line in out.getvalue().splitlines()]
    assert events[0]["type"] == "session" and events[-1]["type"] == "result"
    assert events[-1]["status"] == "error"
    buf2 = io.StringIO()
    rc2, _ = ui.run_headless(h, console=Console(file=buf2, color_system=None), message="hello")
    assert rc2 == 2 and "missing credentials" in buf2.getvalue()

    class InterruptedAgent:
        def __init__(self, session_dir):
            self.cfg = {}
            self.meta = {}
            self.observer = None
            self.log_to_stderr = True

        def start(self):
            pass

        def interrupted(self):
            pass

        def finish(self, status, summary):
            self.status = status

        def submit(self, message, **kwargs):
            raise KeyboardInterrupt()

    monkeypatch.setattr(ui, "Agent", InterruptedAgent)
    monkeypatch.setattr(ui.fhl_config, "credentials_problem", lambda cfg: None)
    monkeypatch.setattr(ui.commands, "expand", lambda *a, **k: None)
    rc, _summary = ui.run_headless(h, console=Console(file=io.StringIO(), color_system=None), message="hello")
    assert rc == 130


def test_command_model_route_without_existing_items(tmp_path, monkeypatch):
    from test_ui_commands import make_interactive

    obj, state, calls = make_interactive(tmp_path, monkeypatch)
    from fhl import config

    monkeypatch.setattr(config, "model_changes", lambda cfg, model: {})
    monkeypatch.setattr(config, "model_efforts", lambda cfg: [])
    monkeypatch.setattr(
        config, "gateway_route", lambda model, gw: {"api_format": providers.CHAT, "api_base": "https://x"}
    )
    state.cfg["gateway"] = {"api_base": "https://gw"}
    state.items = []
    state.switch_api = lambda *a, **k: calls.append(("switch-api", a, k))
    obj.command("/model next")
    assert any(c[0] == "switch-api" for c in calls)
    assert not any(c[0] == "say" and "Switched to" in c[1] for c in calls)


def test_resume_branch_variants(tmp_path, monkeypatch):

    current = tmp_path / "current"
    current.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    sessions = [{"path": other, "title": "Other", "meta": {}, "turns": 1, "updated": time.time(), "cwd": other}]
    monkeypatch.setattr(session, "for_cwd", lambda cwd: sessions)
    monkeypatch.setattr(session, "all_sessions", lambda: sessions)

    obj: Any = object.__new__(ui.Interactive)
    obj.dir = current
    obj.cwd = current
    obj.say = lambda text, style_="": None
    obj.ask = lambda *a, **k: ""
    answers = iter([("rename", 0), ("delete", None), None])
    obj.select = lambda *a, **k: next(answers)
    obj.open = lambda path, **kwargs: None
    obj.forget_inputs = lambda: None
    obj.start_over = lambda: None
    ui.Interactive.resume(obj)

    # Moved folder without a prompt: no files/history to update.
    obj2: Any = object.__new__(ui.Interactive)
    obj2.dir = current
    obj2.cwd = current
    obj2.say = lambda text, style_="": None
    obj2.select = lambda *a, **k: 0
    obj2.open = lambda path, **kwargs: None
    obj2.forget_inputs = lambda: None
    obj2.start_over = lambda: None
    obj2.prompt = None
    ui.Interactive.resume(obj2)
    assert obj2.cwd == other

    # Moved folder with a plain history object stays untouched.
    obj3: Any = object.__new__(ui.Interactive)
    obj3.dir = current
    obj3.cwd = current
    obj3.say = lambda text, style_="": None
    obj3.select = lambda *a, **k: 0
    obj3.open = lambda path, **kwargs: None
    obj3.forget_inputs = lambda: None
    obj3.start_over = lambda: None
    history = object()
    obj3.prompt = SimpleNamespace(files=None, buffer=SimpleNamespace(history=history))
    ui.Interactive.resume(obj3)
    assert history is not None


def test_a_first_turn_that_never_starts_keeps_the_context_block(tmp_path, monkeypatch):
    monkeypatch.setattr(ui.hooks, "run_event", lambda *a, **k: None)
    monkeypatch.setattr(ui.session, "context_block", lambda *a, **k: "CONTEXT ")

    def busy(*a, **k):
        raise ui.SessionBusy("busy elsewhere")

    obj, _chats, _calls = make_send_obj(tmp_path / "busy-first", busy)
    obj.fresh = True
    obj.trusted = lambda: False
    assert obj.send("hello") is False
    assert obj.fresh is True

    seen = []

    def ok(text, parts, **kwargs):
        seen.append(text)
        return ("done", "reply")

    obj.agent.submit = ok
    assert obj.send("hello") is True
    assert seen == ["CONTEXT hello"]
    assert obj.fresh is False


@pytest.mark.parametrize("failure", ["cancelled", "error"])
def test_a_first_turn_cancelled_or_failed_before_appending_keeps_the_context_block(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(ui.hooks, "run_event", lambda *a, **k: None)
    monkeypatch.setattr(ui.session, "context_block", lambda *a, **k: "CONTEXT ")

    def submit(text, parts, clear_cancel=False, on_cancel=None, on_accepted=None):
        if failure == "cancelled":
            assert on_cancel is not None
            on_cancel()
            raise ui.Cancelled()
        raise RuntimeError("boom")

    obj, _chats, _calls = make_send_obj(tmp_path / failure, submit)
    obj.fresh = True
    obj._said = ""
    obj.trusted = lambda: False
    assert obj.send("hello") is False
    assert obj.fresh is True


def test_search_history_stores_the_expanded_form_of_the_leftover():
    obj: Any = object.__new__(ui.Interactive)
    added = []
    history = SimpleNamespace(get_strings=lambda: ["earlier"], append_string=added.append)
    obj.prompt = SimpleNamespace(left="[Pasted text #1 +2 lines]", buffer=SimpleNamespace(history=history))
    obj.for_history = lambda text: "the pasted words"
    obj.select = lambda *a, **k: 0
    obj.prefill = ""
    ui.Interactive.search_history(obj)
    assert added == ["the pasted words"] and obj.prefill == "earlier"


def test_shell_oserror_is_reported_not_raised(tmp_path, monkeypatch):
    notices = []
    obj = SimpleNamespace(
        cwd=tmp_path,
        prompt=None,
        agent=SimpleNamespace(cfg={}),
        renderer=SimpleNamespace(notice=lambda text, style_="": notices.append(text), shell=lambda *a: None),
    )
    monkeypatch.setattr(ui.inputs, "run_shell", lambda *a, **k: (_ for _ in ()).throw(OSError("no shell")))
    ui.Interactive.shell(cast(Any, obj), "!ls")
    assert any("no shell" in text for text in notices)


def test_send_busy_does_not_record_a_phantom_message_or_checkpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(ui.hooks, "run_event", lambda *a, **k: None)

    def busy(*a, **k):
        raise ui.SessionBusy("busy")

    obj, chats, _calls = make_send_obj(tmp_path / "busy-phantom", busy)
    dropped = []

    def checkpoint_async(label, then, after=None):
        then("c1")
        ready = threading.Event()
        ready.set()
        return ready

    obj.snaps = SimpleNamespace(
        disabled=None,
        checkpoint_async=checkpoint_async,
        finish=lambda *a: chats.append(("finish", a)),
        drop=dropped.append,
    )
    assert obj.send("hello") is False
    assert not any(c[0] in ("messages", "finish") for c in chats)
    assert dropped == ["c1"]


def test_a_late_snapshot_record_uses_the_session_it_began_in(tmp_path, monkeypatch):
    monkeypatch.setattr(ui.hooks, "run_event", lambda *a, **k: None)
    started, release = threading.Event(), threading.Event()

    def submit(text, parts, clear_cancel=False, on_cancel=None, on_accepted=None):
        if on_accepted is not None:
            on_accepted()
        started.set()
        release.wait(5)
        return ("done", "ok")

    obj, _chats, _calls = make_send_obj(tmp_path / "A", submit)
    a_dir = obj.dir
    files = {}

    def messages(session_dir=None):
        return list(files.get(session_dir or obj.dir, []))

    def save_messages(records, session_dir=None):
        files[session_dir or obj.dir] = list(records)

    obj.messages = messages
    obj.save_messages = save_messages
    thens = []
    ready = threading.Event()
    finishes = []

    def checkpoint_async(label, then, after=None):
        thens.append(then)
        return ready

    obj.snaps = SimpleNamespace(
        disabled=None,
        checkpoint_async=checkpoint_async,
        finish=lambda commit, end: finishes.append(("A", commit, end)),
        drop=lambda commit: None,
    )
    results = []
    worker = threading.Thread(target=lambda: results.append(obj.send("hello")))
    worker.start()
    assert started.wait(5)
    b_dir = tmp_path / "B" / "session"
    b_dir.mkdir(parents=True)
    obj.dir = b_dir
    obj.snaps = SimpleNamespace(
        disabled=None,
        checkpoint_async=checkpoint_async,
        finish=lambda commit, end: finishes.append(("B", commit, end)),
        drop=lambda commit: None,
    )
    thens[0]("cA")
    ready.set()
    release.set()
    worker.join(5)
    assert results == [True]
    assert files.get(a_dir) and files[a_dir][-1]["commit"] == "cA"
    assert b_dir not in files
    assert finishes and all(item[0] == "A" for item in finishes)


def test_diff_view_keeps_hunk_lines_that_look_like_file_headers():
    diff = "diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1,2 +1,2 @@\n--- old comment\n+++ new comment\n context\n"
    from fhl import style as style_mod

    out = io.StringIO()
    Console(
        file=out,
        force_terminal=False,
        width=80,
        color_system=None,
        theme=style_mod.rich_theme(style_mod.PALETTES["dark"]),
    ).print(ui.diff_view([("M", "f", "1", "1")], diff, "now", 80))
    text = out.getvalue()
    assert "--- old comment" in text and "+++ new comment" in text


def test_open_resets_per_session_ui_state(tmp_path, monkeypatch):
    obj: Any = object.__new__(ui.Interactive)
    obj.cwd = tmp_path
    obj.renderer = SimpleNamespace()
    obj.titling = True
    obj.hidden_steps = 3
    obj.trusted = lambda: False
    monkeypatch.setattr(ui, "Agent", lambda d: SimpleNamespace(start=lambda: False, cfg={}, items=[]))
    monkeypatch.setattr(ui, "_session_workdir", lambda d, c: tmp_path)
    monkeypatch.setattr(ui.hooks, "attach", lambda *a: None)
    monkeypatch.setattr(ui, "Snapshots", lambda d, w: SimpleNamespace(disabled=None, workdir=tmp_path))
    monkeypatch.setattr(ui, "warm_async", lambda w: None)
    ui.Interactive.open(obj, tmp_path / "session")
    assert obj.titling is False and obj.hidden_steps == 0


def test_snapshot_finished_before_acceptance_records_once(tmp_path, monkeypatch):
    monkeypatch.setattr(ui.hooks, "run_event", lambda *a, **k: None)
    messages, finishes = [], []

    def submit(text, parts, clear_cancel=False, on_cancel=None, on_accepted=None):
        assert on_accepted is not None
        on_accepted()
        on_accepted()  # a second signal is ignored
        return ("done", "ok")

    obj, _chats, _calls = make_send_obj(tmp_path / "early-snapshot", submit)
    obj.messages = lambda *a: list(messages)
    obj.save_messages = lambda records, *a: messages.__setitem__(slice(None), records)

    def checkpoint_async(label, then, after=None):
        then("c1")
        ready = threading.Event()
        ready.set()
        return ready

    obj.snaps = SimpleNamespace(
        disabled=None,
        checkpoint_async=checkpoint_async,
        finish=lambda commit, end: finishes.append((commit, end)),
        drop=lambda commit: None,
    )
    assert obj.send("hello") is True
    assert [record["commit"] for record in messages] == ["c1"]
    assert finishes and all(item == ("c1", "c1") for item in finishes)


def test_an_error_after_acceptance_finishes_the_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(ui.hooks, "run_event", lambda *a, **k: None)

    def submit(text, parts, clear_cancel=False, on_cancel=None, on_accepted=None):
        assert on_accepted is not None
        on_accepted()
        raise RuntimeError("after accept")

    obj, _chats, calls = make_send_obj(tmp_path / "error-after-accept", submit)
    finished = []
    obj.finish_snapshot = lambda: finished.append(True)
    assert obj.send("hello") is False
    assert finished == [True]
    assert any(c[0] == "close-turn" and "after accept" in c[1] for c in calls)


def test_send_with_snapshots_disabled_records_no_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(ui.hooks, "run_event", lambda *a, **k: None)
    messages, finishes = [], []

    def checkpoint_async(label, then, after=None):
        then(None)
        ready = threading.Event()
        ready.set()
        return ready

    obj, _chats, _calls = make_send_obj(
        tmp_path / "disabled-snap", lambda *a, **k: ("done", "ok"), disabled="snapshots off"
    )
    obj.messages = lambda *a: list(messages)
    obj.save_messages = lambda records, *a: messages.__setitem__(slice(None), records)
    obj.snaps = SimpleNamespace(
        disabled="snapshots off",
        checkpoint_async=checkpoint_async,
        finish=lambda commit, end: finishes.append((commit, end)),
        drop=lambda commit: None,
    )
    assert obj.send("hello") is True
    assert messages and messages[-1]["commit"] is None
    assert finishes == []


def test_accept_does_not_close_the_snapshot_before_the_turn_ends(tmp_path, monkeypatch):
    monkeypatch.setattr(ui.hooks, "run_event", lambda *a, **k: None)
    phases = []
    messages = []

    def submit(text, parts, clear_cancel=False, on_cancel=None, on_accepted=None):
        assert on_accepted is not None
        on_accepted()
        obj.agent.meta["tool_calls"] += 1
        return ("done", "ok")

    obj, _chats, _calls = make_send_obj(tmp_path / "tool-turn", submit)
    obj.messages = lambda *a: list(messages)
    obj.save_messages = lambda records, *a: messages.__setitem__(slice(None), records)

    def checkpoint_async(label, then, after=None):
        then("c1")
        phases.append("recorded")
        ready = threading.Event()
        ready.set()
        return ready

    obj.snaps = SimpleNamespace(
        disabled=None,
        checkpoint_async=checkpoint_async,
        finish=lambda commit, end: phases.append(("finish", commit, end)),
        drop=lambda commit: phases.append(("drop", commit)),
    )

    def finish_snapshot():
        phases.append("finish_snapshot")
        obj.snaps.finish("c1", "after-tools")

    obj.finish_snapshot = finish_snapshot
    assert obj.send("hello") is True
    assert phases == ["recorded", "finish_snapshot", ("finish", "c1", "after-tools")]
    assert messages and messages[-1]["commit"] == "c1"


def test_a_snapshot_that_finishes_after_cancellation_is_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(ui.hooks, "run_event", lambda *a, **k: None)
    saved, ready = [], threading.Event()

    def submit(text, parts, clear_cancel=False, on_cancel=None, on_accepted=None):
        assert on_cancel is not None
        on_cancel()
        raise ui.Cancelled()

    obj, _chats, _calls = make_send_obj(tmp_path / "late-cancel", submit)
    obj._said = ""

    def checkpoint_async(label, then, after=None):
        saved.append(then)
        return ready

    dropped, finishes = [], []
    obj.snaps = SimpleNamespace(
        disabled=None,
        checkpoint_async=checkpoint_async,
        finish=lambda *a: finishes.append(a),
        drop=dropped.append,
    )
    assert obj.send("hello") is False
    saved[0]("c1")
    assert dropped == ["c1"] and finishes == []


def test_output_head_skips_a_multiline_command_header(tmp_path):
    r, _buf = make_renderer(tmp_path)
    out = tmp_path / "cmd.out"
    out.write_text("$ echo one\necho two\none\ntwo\n", encoding="utf-8")
    r.tool_file, r.tool = str(out), ("bash", {"command": "echo one\necho two"})
    assert r.output_head(5)[0] == ["one", "two"]


def test_expand_last_omits_the_exit_status_line(tmp_path):
    r, buf = make_renderer(tmp_path, live=True)
    r.tool_end("bash", {"command": "echo hi"}, "hi\n[exit 0, 0.1s]")
    assert "[exit" not in r.last_output[1]
    r.expand_last()
    assert "[exit" not in buf.getvalue()


def test_on_paste_reports_an_unreadable_image(tmp_path, monkeypatch):
    obj: Any = object.__new__(ui.Interactive)
    obj.cwd = tmp_path
    flashes = []
    obj.flash = lambda text, *a: flashes.append(text)
    obj.image_paths, obj.images, obj.pastes = {}, {}, {}
    monkeypatch.setattr(ui.inputs, "image_path", lambda data, cwd: tmp_path / "secret.png")
    monkeypatch.setattr(ui.attachments, "read", lambda path: (_ for _ in ()).throw(PermissionError("denied")))
    assert ui.Interactive.on_paste(obj, "secret.png") == ""
    assert flashes and "denied" in flashes[0]


def test_copy_code_n_accepts_extra_whitespace(monkeypatch):
    obj: Any = object.__new__(ui.Interactive)
    copied, said = [], []
    obj.pt_output = None
    obj.prompt = None
    obj.replies = lambda: ["```a\nfirst\n```", "```b\nsecond\n```"]
    obj.say = lambda text, style_="": said.append(text)
    monkeypatch.setattr(ui.tui, "copy_to_clipboard", lambda text, output: copied.append(text))
    ui.Interactive.copy(obj, "code  2")
    assert copied == ["first"] and any("Copied" in text for text in said)


def test_replay_reports_the_hidden_count_after_trimming_a_mid_turn_start(monkeypatch):
    calls = []

    class Renderer:
        in_turn = False

        def notice(self, text, style_="dim"):
            calls.append(("notice", text))

        def replay(self, e):
            pass

        def close_turn(self, text):
            pass

        def end_group(self):
            pass

    obj: Any = object.__new__(ui.Interactive)
    obj.renderer = Renderer()
    obj.agent = SimpleNamespace(meta={"turn": 1}, items=[], cfg={})
    obj.cwd = Path.cwd()
    obj.dir = Path.cwd()
    monkeypatch.setattr(ui, "REPLAY_STEPS", 2)
    monkeypatch.setattr(
        ui.export,
        "timeline",
        lambda d: [{"kind": "user"}, {"kind": "assistant"}, {"kind": "assistant"}, {"kind": "assistant"}],
    )
    monkeypatch.setattr(ui, "footer_parts", lambda a: ("", "", ""))
    monkeypatch.setattr(ui, "context_share", lambda a: None)
    monkeypatch.setattr(ui, "REPLAY_STEPS", 2)
    ui.Interactive.replay(obj, resumed=False)
    notices = [text for kind, text in calls if kind == "notice"]
    assert any("4 earlier steps" in text for text in notices) and not any("2 earlier steps" in text for text in notices)
    assert obj.hidden_steps == 4


def test_retry_resets_the_spinner_phase(tmp_path):
    r, _buf = make_renderer(tmp_path)
    r.phase = "writing"
    r.retry({"reason": "cut", "attempt": 1, "max_retries": 3, "wait_s": 0})
    assert r.phase == "thinking"


def test_hooks_use_specs_captured_at_session_start(tmp_path, monkeypatch):
    obj: Any = object.__new__(ui.Interactive)
    obj.cwd = tmp_path
    obj.dir = tmp_path / "session"
    specs = {
        "on_session_end": [{"command": "bye", "timeout_s": 1.0}],
        "post_turn": [{"command": "post", "timeout_s": 1.0}],
    }
    obj.agent = SimpleNamespace(hook_specs=specs)
    seen = []
    monkeypatch.setattr(ui.hooks, "run_event", lambda *a, **k: seen.append((a, k)))
    ui.Interactive.end_session(obj)
    ui.Interactive.run_hook(obj, "post_turn", {"status": "done"})
    assert [k["specs"] for _a, k in seen] == [specs["on_session_end"], specs["post_turn"]]


def test_resume_rename_reports_a_busy_session(tmp_path, monkeypatch):
    current = tmp_path / "current"
    current.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    sessions = [{"path": other, "title": "Other", "meta": {}, "turns": 1, "updated": time.time(), "cwd": other}]
    monkeypatch.setattr(session, "for_cwd", lambda cwd: sessions)
    monkeypatch.setattr(session, "all_sessions", lambda: sessions)
    monkeypatch.setattr(
        session,
        "set_title",
        lambda path, title: (_ for _ in ()).throw(RuntimeError("the model is working in that session")),
    )
    obj: Any = object.__new__(ui.Interactive)
    obj.dir = current
    obj.cwd = current
    said = []
    obj.say = lambda text, style_="": said.append(text)
    obj.ask_text = False
    obj.ask = lambda *a, **k: "Renamed"

    answers = iter([("rename", 0), None])

    def select(*a, **k):
        value = next(answers)
        if value == ("rename", 0) and not obj.ask_text:
            obj.ask_text = True
            return value
        return value

    obj.select = select
    ui.Interactive.resume(obj)
    assert any("Not renamed" in text and "working" in text for text in said)
