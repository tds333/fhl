"""Focused branch coverage for the terminal UI widgets, input area and pickers."""

import asyncio
import signal
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from prompt_toolkit.document import Document
from prompt_toolkit.enums import EditingMode
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.selection import SelectionState, SelectionType
from rich.console import Console

from fhl import style, tui

DARK = style.PALETTES["dark"]


class Sized(DummyOutput):
    def __init__(self, columns=80, rows=24):
        self.columns, self.rows = columns, rows

    def get_size(self):
        return SimpleNamespace(columns=self.columns, rows=self.rows)


def host(**more):
    values = {
        "busy": False,
        "palette": DARK,
        "activity": list,
        "footer_parts": lambda: ("model", None, ""),
        "interrupt": lambda: None,
        "on_paste": lambda data: data,
        "paste_image": lambda: None,
        "expand_last": lambda: None,
        "take_back": lambda: None,
        "queued": [],
        "for_history": lambda text: text,
    }
    values.update(more)
    return SimpleNamespace(**values)


def make_area(**attrs):
    inp = create_pipe_input().__enter__()
    area = tui.InputArea(
        host(),
        commands={},
        files=None,
        history=InMemoryHistory(),
        style=style.pt_style(DARK),
        input=inp,
        output=Sized(80),
        **attrs,
    )
    return area


class Event:
    def __init__(self, app=None, data="", keys=None, arg=1):
        self.app = app
        self.data = data
        self.key_sequence = [SimpleNamespace(key="", data=value) for value in (keys or [])]
        self.arg = arg


class FakeApp:
    def __init__(self):
        self.exits = []
        self.invalidated = 0
        self.cleared = 0
        self.focused = []
        self.suspended = 0
        self.copied = []
        self.renderer = SimpleNamespace(clear=lambda: setattr(self, "cleared", self.cleared + 1))
        self.layout = SimpleNamespace(focus=lambda element: self.focused.append(element))
        self.vi_state = SimpleNamespace(named_registers={}, input_mode=None, operator_func=None, operator_arg=None)
        self.clipboard = SimpleNamespace(set_data=lambda data: self.copied.append(data))

    def exit(self, **kwargs):
        self.exits.append(kwargs)

    def invalidate(self):
        self.invalidated += 1

    def suspend_to_background(self):
        self.suspended += 1


def binding(area, *keys, occurrence=0):
    wanted = tuple(keys)
    matches = []
    for item in area.app.key_bindings.bindings:
        values = tuple(getattr(key, "value", key) for key in item.keys)
        if values == wanted:
            matches.append(item.handler)
    return matches[occurrence]


def test_tui_helpers_protocol_and_screen_log_edges(monkeypatch):
    apps = [
        SimpleNamespace(is_running=False, invalidate=lambda: None),
        SimpleNamespace(is_running=True, invalidate=lambda: calls.append("invalidate")),
    ]
    calls = []
    monkeypatch.setattr(tui, "_questions", apps)
    tui.redraw_questions()
    assert calls == ["invalidate"]

    assert tui.Host.palette.fget(cast(Any, None)) is None
    assert tui.Host.activity(None) is None
    assert tui.Host.footer_parts(None) is None
    assert tui.Host.interrupt(None) is None
    assert tui.Host.on_paste(None, "data") is None
    assert tui.Host.paste_image(None) is None
    assert tui.Host.expand_last(None) is None
    assert tui.Host.take_back(None) is None

    def fake_width(text):
        return 0 if len(text) <= 1 else 100

    with monkeypatch.context() as patch:
        patch.setattr(tui, "get_cwidth", fake_width)
        assert tui.fit("ab", 10) == "ab…"

    log = tui.ScreenLog()
    log.lines = ["zero", "one", "two", "three", ""]
    log.sel = ((2, 0), (2, 2))
    log.found = (2, 1)
    log.offset = 2
    log.replace(0, 1, "extra\nmore\n")
    assert log.found == (3, 1) and log.offset == 3

    assert log.search("") == (0, 0)

    log._parsed = {str(i): ([], 0, None) for i in range(5001)}
    assert log._read("plain line")

    log.lines = ["   ", ""]
    log.top = 0
    log.height = 5
    log.press(0, 1)
    log.press(0, 1)
    assert not log.word
    log.sel = None
    log.drag(0, 1)
    assert log.sel is None

    log.lines = ["▌ hello", "▌ world", ""]
    log._parsed = {
        "▌ hello": ([("", "▌ hello")], 0, " "),
        "▌ world": ([("", "▌ world")], 0, None),
    }
    log.sel = ((0, 0), (1, 6))
    assert "hello world" in log.selected()


def test_log_console_empty_redraws_and_input_buffer_edges(tmp_path):
    log = tui.ScreenLog()
    console = Console(file=log, force_terminal=True, color_system=None, width=40, highlight=False)  # ty: ignore[invalid-argument-type]
    logc = tui.LogConsole(console, log)
    assert logc.redraw_from(0) is None and logc.redraw_at(0) is None
    log.width = 0
    control = tui.LogControl(log)
    assert control.create_content(20, 5)
    assert control.create_content(20, 5)

    buffer = tui.InputBuffer(history=InMemoryHistory())
    buffer.text = "[Image #1]"
    buffer.set_document(Document("X", 1))
    assert buffer.text == "X"
    buffer.text = "a [Image #1]\nb"
    line_doc = Document(buffer.text, len(buffer.text), SelectionState(0, SelectionType.LINES))
    original_span = buffer.span
    buffer.span = lambda start, end: (0, 14) if (start, end) == (0, 13) else original_span(start, end)
    _remaining, copied = buffer.cut_tokens(line_doc)
    assert not copied.text.endswith("\n")
    buffer.selection_state = SelectionState(0)
    buffer.cursor_position = len(buffer.text)
    buffer.copy_selection(False)
    copied_back = buffer.copy_selection(True)
    assert copied_back and buffer.selection_state is None
    assert buffer.delete(0) == ""


def test_input_area_read_find_and_editor(monkeypatch):
    area: Any = object.__new__(tui.InputArea)
    area.buffer = tui.InputBuffer(history=InMemoryHistory())
    area.menu_closed = False
    area._text_changed = lambda: None
    area.finding = "moving"
    ended = []
    area.end_find = lambda: ended.append(True)
    area.log = SimpleNamespace(offset=5)
    area.app = SimpleNamespace(run=lambda: "result")
    assert area.read("draft") == "result"
    assert area.log.offset == 0 and ended

    flashes = []
    area.flash = lambda text, seconds=4.0: flashes.append(text)
    area.log = None
    area.start_find()
    assert flashes

    area.finding = None
    area._find_changed()
    searched = []
    area.log = SimpleNamespace(search=lambda query, step=0: searched.append((query, step)) or (1, 2))
    area.find = SimpleNamespace(text="needle")
    area.found = (0, 0)
    area.step_find(-1)
    assert searched == [("needle", -1)] and area.found == (1, 2)
    area.log = None
    area.step_find(-1)
    area2: Any = object.__new__(tui.InputArea)
    area2.finding = "moving"
    area2.log = None
    area2.buffer = object()
    area2.app = SimpleNamespace(layout=SimpleNamespace(focus=lambda element: None))
    area2.end_find()
    assert area2.finding is None

    end_calls = []
    area2: Any = object.__new__(tui.InputArea)
    area2.finding = "moving"
    area2.log = SimpleNamespace(end_search=lambda: end_calls.append(True))
    area2.buffer = object()
    area2.app = SimpleNamespace(
        layout=SimpleNamespace(focus=lambda element: (_ for _ in ()).throw(ValueError("not shown")))
    )
    area2.end_find()
    assert end_calls and area2.finding is None

    # edit_in_editor: editor failure, then success with the full-screen restore.
    area = make_area()
    area.log = tui.ScreenLog()
    area.app = FakeApp()
    area.app.output = SimpleNamespace(write_raw=lambda text: writes.append(text), flush=lambda: None)
    writes = []
    tasks = []
    area.app.create_background_task = tasks.append
    monkeypatch.setattr(tui, "editor_command", lambda path, text: ["editor", path])
    monkeypatch.setattr("prompt_toolkit.application.run_in_terminal", _async_run_in_terminal)
    import subprocess

    monkeypatch.setattr(subprocess, "call", lambda argv: (_ for _ in ()).throw(OSError("no editor")))
    area.edit_in_editor()
    asyncio.run(tasks.pop())
    assert area.flash_text.startswith("Could not start the editor")

    def write_editor(argv):
        Path(argv[-1]).write_text("edited line\n", encoding="utf-8")
        return 0

    monkeypatch.setattr(subprocess, "call", write_editor)
    area.edit_in_editor()
    asyncio.run(tasks.pop())
    assert area.buffer.text == "edited line" and writes
    monkeypatch.setattr(subprocess, "call", lambda argv: 1)
    area.edit_in_editor()
    asyncio.run(tasks.pop())
    assert area.buffer.text == "edited line"


async def _async_run_in_terminal(run, in_executor=True):
    return run()


def test_play_slam_clear_give_back_suggest_submit_and_width(monkeypatch):
    invalidated = []
    sleeps = []
    area: Any = object.__new__(tui.InputArea)
    area.app = SimpleNamespace(is_running=False, invalidate=lambda: invalidated.append(True))
    area.buffer = tui.InputBuffer(history=InMemoryHistory())
    area.buffer.restore_document(Document("typed", 5))

    class FakeSlam:
        def __init__(self, *a, **k):
            self.n = 0

        def done(self):
            self.n += 1
            area.slam = "replaced"
            return True

    class Thread:
        def __init__(self, target, daemon=False):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(tui.meter, "Slam", FakeSlam)
    monkeypatch.setattr(tui.threading, "Thread", Thread)
    monkeypatch.setattr(tui.time, "sleep", sleeps.append)
    area.slam = None
    area.play_slam(0.1, 0.5)
    assert area.slam == "replaced" and invalidated

    area.give_back("hello")
    assert area.buffer.text == "hello\n\ntyped"

    area.commands = {}
    area.skills = []
    area.files = None
    assert area._suggest("!") == []
    assert area._suggest("!cat '") == []

    area.app = FakeApp()
    area.buffer = tui.InputBuffer(history=InMemoryHistory())
    area.host = SimpleNamespace()
    area._submit()
    assert area.app.exits[-1] == {"result": ""}

    area.app = SimpleNamespace(output=SimpleNamespace(get_size=lambda: (_ for _ in ()).throw(RuntimeError())))
    assert area._width() == 80

    area.help = False
    area.host = host()
    area._width = lambda: 80
    area.app = SimpleNamespace(
        output=SimpleNamespace(get_size=lambda: SimpleNamespace(columns=80, rows=30)),
        invalidate=lambda: None,
        editing_mode=EditingMode.EMACS,
    )
    area.buffer = tui.InputBuffer(history=InMemoryHistory())
    area.host = host()
    area.menu = []
    area.help_page = 0
    lines = area._help()
    assert lines


def test_input_area_init_copied_and_missing_branches(monkeypatch):
    log = tui.ScreenLog()
    area = make_area(log=log)
    copied = []
    monkeypatch.setattr(tui, "copy_to_clipboard", lambda text, output: copied.append(text))
    log.on_copy("hello")
    assert copied == ["hello"] and area.flash_text.startswith("Copied")


def test_picker_compact_and_pickers_and_ask_edges(monkeypatch):
    rows = [("a", "b"), ("c", "d")]
    body = tui.picker_body("Title", rows, [], 0, 30, subtitle="sub", height=4)
    assert any("nothing matches" in text for _, text in body)

    with create_pipe_input() as inp:
        inp.send_text("\x1b[B\r")
        assert tui.select("Pick", [], style=style.pt_style(DARK), input=inp, output=DummyOutput()) is None
    with create_pipe_input() as inp:
        inp.send_text("\x7f\r")
        assert tui.select("Pick", rows, style=style.pt_style(DARK), input=inp, output=DummyOutput()) == 0
    with create_pipe_input() as inp:
        inp.send_text("zzz\r")
        assert tui.select("Pick", rows, style=style.pt_style(DARK), input=inp, output=DummyOutput()) is None
    with create_pipe_input() as inp:
        inp.send_text("\x01\r")
        assert tui.select("Pick", rows, style=style.pt_style(DARK), input=inp, output=DummyOutput()) == 0

    monkeypatch.setattr(tui, "run_question", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
    with create_pipe_input() as inp:
        assert tui.select("Pick", rows, style=style.pt_style(DARK), input=inp, output=DummyOutput()) is None
        assert tui.ask("Ask", style=style.pt_style(DARK), input=inp, output=DummyOutput()) is None


def test_wait_and_modal_keybinding_edges(monkeypatch):
    monkeypatch.setattr(tui, "hold_screen", lambda app: held.append(app))
    held = []
    kb = KeyBindings()
    app = tui._modal(
        [],
        kb,
        style=style.pt_style(DARK),
        input=create_pipe_input().__enter__(),
        output=DummyOutput(),
        log=tui.ScreenLog(),
    )
    assert held == [app]
    ctrl_l = next(b.handler for b in kb.bindings if tuple(getattr(k, "value", k) for k in b.keys) == ("c-l",))
    fake = FakeApp()
    ctrl_l(cast(Any, Event(fake)))
    assert fake.cleared == 1

    captured = {}

    def fake_modal(parts, kb, **kwargs):
        application = SimpleNamespace(
            is_running=False,
            is_done=False,
            exit=lambda **kw: None,
            loop=SimpleNamespace(call_soon_threadsafe=lambda fn: fn()),
        )
        captured["kb"] = kb
        captured["app"] = application
        return application

    monkeypatch.setattr(tui, "_modal", fake_modal)

    class InlineThread:
        def __init__(self, target, name, daemon):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(tui.threading, "Thread", InlineThread)

    def run_question(app, pre_run=None):
        toggle = next(
            b.handler for b in captured["kb"].bindings if tuple(getattr(k, "value", k) for k in b.keys) == ("c-o",)
        )
        toggle(cast(Any, Event(app)))
        assert pre_run is not None
        pre_run()
        return True

    monkeypatch.setattr(tui, "run_question", run_question)
    assert tui.wait("work", lambda: 42, style=style.pt_style(DARK)) == (True, 42)

    monkeypatch.setattr(tui, "run_question", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
    assert tui.wait("work", lambda: 1, style=style.pt_style(DARK)) == (False, None)


def test_input_area_keybinding_handlers(monkeypatch):
    area = make_area()
    kb = area.app.key_bindings

    def handler(*keys, occurrence=0):
        wanted = tuple(keys)
        matches = []
        for item in kb.bindings:
            values = tuple(getattr(key, "value", key) for key in item.keys)
            if values == wanted:
                matches.append(item.handler)
        return matches[occurrence]

    fake = FakeApp()
    area.app = fake
    calls = []
    area._accept_menu = lambda: calls.append("accept")
    area._submit = lambda: calls.append("submit")
    area.buffer = tui.InputBuffer(history=InMemoryHistory())
    area.menu = [("cmd", "label", "")]
    area.menu_at = 0
    area.menu_kind = "command"
    area.needs_arg = {"cmd"}
    handler("c-m", occurrence=0)(Event(fake))
    assert calls == ["accept"] and area.buffer.text == " "
    area.needs_arg = set()
    calls.clear()
    handler("c-m", occurrence=0)(Event(fake))
    assert calls == ["accept", "submit"]

    area.menu = []
    area.menu_kind = "stale"
    area.menu_span = 9
    area.buffer.text = "!zz"
    area.commands = {}
    area.skills = []
    area.files = None
    handler("c-i", occurrence=1)(Event(fake))
    assert area.menu_kind == "" and area.menu_span == 0

    area.buffer.text = ""
    area.host = host(busy=True, queued=["m"], take_back=lambda: None)
    area.flash_text = ""
    handler("up", occurrence=0)(Event(fake))
    assert "read it already" in area.flash_text

    area.menu = [("a", "a", ""), ("b", "b", ""), ("c", "c", "")]
    area.menu_at = 0
    handler("up", occurrence=1)(Event(fake))
    assert area.menu_at == 2
    handler("down", occurrence=0)(Event(fake))
    assert area.menu_at == 0

    moved = []
    area.buffer.auto_up = lambda count: moved.append(("up", count))
    area.buffer.auto_down = lambda count: moved.append(("down", count))
    handler("up", occurrence=2)(Event(fake, arg=2))
    handler("down", occurrence=1)(Event(fake, arg=1))
    assert moved == [("up", 2), ("down", 1)]

    handler("c-z")(Event(fake))
    assert fake.suspended == 1
    with monkeypatch.context() as patch:
        patch.delattr(signal, "SIGTSTP")
        handler("c-z")(Event(fake))
    assert fake.suspended == 1

    area.menu = []
    area.help = True
    handler("escape", occurrence=0)(Event(fake))
    assert area.help is False

    area.host = host(busy=True)
    area.flash_text = ""
    handler("escape", "p")(Event(fake))
    assert "Alt-P" in area.flash_text

    ended = []
    area.finding = "moving"
    area.end_find = lambda: ended.append(True)
    handler("c-c")(Event(fake))
    assert ended == [True]

    area.finding = None
    area.host = host(busy=False)
    area.buffer = tui.InputBuffer(history=InMemoryHistory())
    area.last_ctrl_c = time.time()
    fake.exits.clear()
    handler("c-c")(Event(fake))
    assert isinstance(fake.exits[-1]["exception"], EOFError)

    area.help_page = 2
    handler("up", occurrence=3)(Event(fake))
    assert area.help_page == 1
    handler("down", occurrence=2)(Event(fake))
    assert area.help_page == 2

    tokens = iter(["", "[Image #1] "])
    area.host = host(paste_image=lambda: next(tokens))
    area.buffer = tui.InputBuffer(history=InMemoryHistory())
    handler("c-v")(Event(fake))
    assert area.buffer.text == ""
    handler("c-v")(Event(fake))
    assert area.buffer.text == "[Image #1] "

    expanded = []
    area.host = host(expand_last=lambda: expanded.append(True))
    handler("c-o")(Event(fake))
    assert expanded == [True]

    scrolled = []
    log = SimpleNamespace(
        page=3,
        scroll=lambda lines: scrolled.append(lines),
        bottom=lambda: scrolled.append("bottom"),
        to_mark=lambda step: False,
    )
    area.log = log
    area.help = True
    area.help_page = 2
    handler("pageup")(Event(fake))
    assert area.help_page == 1
    handler("pagedown")(Event(fake))
    assert area.help_page == 2
    area.help = False
    handler("pageup")(Event(fake))
    handler("pagedown")(Event(fake))
    handler("end")(Event(fake))
    assert scrolled == [3, -3, "bottom"]

    area.flash_text = ""
    area.log = None
    area.help = False
    handler("pageup")(Event(fake))
    handler("pagedown")(Event(fake))
    handler("escape", "up")(Event(fake))
    handler("escape", "down")(Event(fake))
    area.log = SimpleNamespace(to_mark=lambda step: False)
    handler("escape", "up")(Event(fake))
    assert "No earlier message" in area.flash_text
    seen_steps = []
    area.log = SimpleNamespace(to_mark=lambda step: seen_steps.append(step))
    handler("escape", "down")(Event(fake))
    assert seen_steps == [1]

    started = []
    area.finding = None
    area.start_find = lambda: started.append(True)
    handler("c-f", occurrence=0)(Event(fake))
    assert started == [True]

    steps = []
    area.finding = "moving"
    area.step_find = lambda step: steps.append(step)
    handler("n")(Event(fake))
    handler("N")(Event(fake))
    assert steps == [-1, 1]

    ended.clear()
    area.finding = "moving"
    area.end_find = lambda: ended.append(True)
    handler("escape", occurrence=1)(Event(fake))
    assert ended == [True]

    inserted = []
    area.finding = "typing"
    area.find = SimpleNamespace(insert_text=inserted.append)
    handler("<bracketed-paste>")(Event(fake, data="a\nb"))
    assert inserted == ["a b"]


def test_vi_operator_token_edits(monkeypatch):
    from prompt_toolkit.key_binding.bindings.vi import TextObjectType
    from prompt_toolkit.key_binding.vi_state import InputMode
    from prompt_toolkit.selection import SelectionType

    area = make_area(vim=True)
    kb = area.app.key_bindings
    fake = FakeApp()
    area.app = fake
    area.buffer = tui.InputBuffer(history=InMemoryHistory())
    area.buffer.text = "[Image #1] rest"

    def binding_handler(*keys, occurrence=0):
        wanted = tuple(keys)
        matches = []
        for item in kb.bindings:
            values = tuple(getattr(key, "value", key) for key in item.keys)
            if values == wanted:
                matches.append(item.handler)
        return matches[occurrence]

    class TextObject:
        buffer_text: str

        def __init__(self, kind=TextObjectType.EXCLUSIVE):
            self.type = kind
            self.selection_type = SelectionType.CHARACTERS

        def operator_range(self, document):
            return (-len(self.buffer_text), 0)

    # registered yank with an invalid register name still leaves the buffer alone
    begin = binding_handler('"', "<any>", "y", occurrence=2)
    begin(Event(fake, keys=["", "!", "y"]))
    text_obj = TextObject()
    text_obj.buffer_text = "[Image #1]"
    fake.vi_state.operator_func(Event(fake), text_obj)
    assert not fake.vi_state.named_registers

    # registered change with a valid register restores the cut text and enters insert mode
    area.buffer.document = Document("[Image #1]", len("[Image #1]"))
    begin = binding_handler('"', "<any>", "c", occurrence=2)
    begin(Event(fake, keys=["", "a", "c"]))
    text_obj = TextObject()
    text_obj.buffer_text = "[Image #1]"
    fake.vi_state.operator_func(Event(fake), text_obj)
    assert "a" in fake.vi_state.named_registers
    assert fake.vi_state.input_mode == InputMode.INSERT

    # linewise text object skips the end adjustment and yank deletes nothing
    area.buffer.document = Document("one two", 3)
    area.buffer.save_to_undo_stack()

    class LineObject(TextObject):
        def __init__(self):
            super().__init__(TextObjectType.LINEWISE)
            self.buffer_text = "one two"

        def operator_range(self, document):
            return (0, 3)

    begin = binding_handler('"', "<any>", "d", occurrence=2)
    begin(Event(fake, keys=["", "a", "d"]))
    fake.vi_state.operator_func(Event(fake), LineObject())
    assert area.buffer.text is not None

    # unregistered delete with an empty token selection
    area.buffer.document = Document("abc", 0)

    class EmptyObject(TextObject):
        def __init__(self):
            super().__init__(TextObjectType.EXCLUSIVE)
            self.buffer_text = ""

        def operator_range(self, document):
            return (0, 1)

    begin = binding_handler("d", occurrence=0)
    # direct handler for unregistered 'd' goes through operator mode; cover apply via registered path
    begin = binding_handler('"', "<any>", "d", occurrence=2)
    begin(Event(fake, keys=["", "a", "d"]))
    fake.vi_state.operator_func(Event(fake), EmptyObject())
    assert area.buffer.text == "abc"


def test_ask_distinguishes_an_empty_enter_from_cancel():
    from prompt_toolkit.input import create_pipe_input

    from fhl import style

    with create_pipe_input() as inp:
        inp.send_text("\r")
        assert tui.ask("Ask", style=style.pt_style(style.PALETTES["dark"]), input=inp, output=DummyOutput()) == ""
    with create_pipe_input() as inp:
        inp.send_text("\x1b")
        assert tui.ask("Ask", style=style.pt_style(style.PALETTES["dark"]), input=inp, output=DummyOutput()) is None


def test_select_backspace_clamps_the_selection_to_the_shown_rows():
    with create_pipe_input() as inp:
        inp.send_text("z\x7f\x12")
        result = tui.select(
            "Pick",
            [("one", ""), ("two", "")],
            style=style.pt_style(DARK),
            input=inp,
            output=DummyOutput(),
            typed=("Use {}", "extra"),
            actions={"c-r": "act"},
            keys="ctrl-r act",
        )
    assert result == ("act", 0)


def test_copy_to_clipboard_tries_later_commands_after_a_failure(monkeypatch):
    ran = []

    def run(cmd, **kwargs):
        ran.append(cmd)
        if cmd == ["wl-copy"]:
            raise OSError("no display")
        return SimpleNamespace(returncode=0)

    import shutil
    import subprocess

    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/" + name if name in ("wl-copy", "xclip") else None)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    out = SimpleNamespace(write_raw=lambda data: None, flush=lambda: None)
    tui.copy_to_clipboard("hello", out)
    assert ran == [["wl-copy"], ["xclip", "-selection", "clipboard"]]


def test_wrap_keeps_wide_characters_within_the_width():
    assert tui.wrap("测试测试", 5) == ["测试", "测试"]
    assert all(tui.get_cwidth(line) <= 5 for line in tui.wrap("测试测试", 5))


def test_accepting_a_shell_folder_keeps_the_folder_menu_open(monkeypatch):
    area = make_area()
    area.buffer.text = "!cd sr"
    area.buffer.cursor_position = len(area.buffer.text)
    area.menu = [("src/", "src/", "folder")]
    area.menu_at = 0
    area.menu_kind = "shell"
    area.menu_span = 2
    area.menu_closed = True
    suggested = []
    monkeypatch.setattr(
        area, "_suggest", lambda before, **k: suggested.append(before) or [("src/app.py", "app.py", "")]
    )
    area._accept_menu()
    assert suggested == ["!cd src/"]
    assert area.menu == [("src/app.py", "app.py", "")]
    assert area.menu_visible()
