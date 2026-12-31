"""TUI screen log, log console, clipboard, picker helpers and animation state."""

import shutil
import subprocess
from types import SimpleNamespace
from typing import Any, cast

import pytest
from prompt_toolkit.mouse_events import MouseButton, MouseEventType
from rich.console import Console
from rich.text import Text

from fhl import tui


def test_hold_screen_and_columns_helpers():
    calls = []

    class Output:
        def cursor_goto(self, *a):
            calls.append(("goto", a))

        def flush(self):
            calls.append(("flush",))

        def reset_attributes(self):
            calls.append(("reset",))

        def erase_screen(self):
            calls.append(("erase",))

    renderer = SimpleNamespace(
        output=Output(),
        reset=lambda scroll=False, leave=True: calls.append(("reset-method", scroll, leave)),
        render=lambda app, layout, is_done=False: calls.append(("render", is_done)),
    )
    app = cast(Any, SimpleNamespace(renderer=renderer))
    tui.hold_screen(app)
    renderer.render(app, "layout", is_done=True)
    renderer.render(app, "layout", is_done=False)
    renderer.erase(False)
    renderer.reset()
    assert ("render", False) in calls and ("erase",) in calls and ("goto", (0, 0)) in calls

    assert (
        tui._columns(cast(Any, SimpleNamespace(output=SimpleNamespace(get_size=lambda: SimpleNamespace(columns=77)))))
        == 77
    )
    assert (
        tui._columns(
            cast(Any, SimpleNamespace(output=SimpleNamespace(get_size=lambda: (_ for _ in ()).throw(RuntimeError()))))
        )
        == 80
    )
    assert (
        tui._rows(cast(Any, SimpleNamespace(output=SimpleNamespace(get_size=lambda: SimpleNamespace(rows=33))))) == 33
    )
    assert (
        tui._rows(
            cast(Any, SimpleNamespace(output=SimpleNamespace(get_size=lambda: (_ for _ in ()).throw(RuntimeError()))))
        )
        == 24
    )


def test_screen_log_search_marks_parsing_and_selection():
    changes = []
    log = tui.ScreenLog(on_change=lambda: changes.append(True))
    assert log.isatty()
    log.write("hello world foo\nsecond line foo\n")
    assert log.lines[:2] == ["hello world foo", "second line foo"]
    log.offset = 1
    log.write("third\n")
    assert log.offset == 2
    log.offset = 0

    assert log.search("zzz") == (0, 0)
    assert log.search("foo") == (2, 2)
    assert log.search("foo", 0) == (2, 2)
    assert log.search("foo", -1) == (1, 2)
    assert log.search("foo", 1) == (2, 2)
    log.step_find = lambda step: None  # type: ignore[attr-defined]
    log.end_search()
    assert log.query == ""

    log.marks = lambda: [0, 1]
    log.top = 1
    assert log.to_mark(-1) is True
    log.top = 0
    assert log.to_mark(1) is True
    log.top = 0
    assert log.to_mark(-1) is False
    log.top = 10
    log.offset = 2
    assert log.to_mark(1) is True
    assert log.offset == 0

    # Parsing: ANSI, TEXT_START and the gutter fallback.
    frags, start, join = log._read(" │ " + tui.TEXT_START + "\x1b[31mhi\x1b[0m" + tui.WRAP_JOIN)
    assert "".join(t for _, t in frags) == "hi" or "hi" in "".join(t for _, t in frags)
    assert start > 0 and join == ""
    assert log._read(" │ hello" + tui.WRAP_SPACE)[2] == " "
    log.lines.append(" > plain")
    assert log._parse(log.lines[-1])

    # Double click selects a word; release copies it.
    copied = []
    log.on_copy = copied.append
    log.top = 0
    log.height = 5
    log.press(0, 1)
    log.press(0, 1)
    assert log.word
    log.release()
    assert copied and copied[0] == "hello"

    # Drag at the edges scrolls, and regular drag updates the selection.
    log.top = 2
    log.offset = 0
    log.sel = ((0, 0), (0, 0))
    log.drag(0, 1)
    assert log.offset == 1
    log.top = 0
    log.offset = 2
    log.height = 5
    log.drag(4, 1)
    assert log.offset == 1

    # A selection spanning lines copies its text.
    log.lines = ["alpha beta", "gamma delta", ""]
    log.top = 0
    log.height = 5
    log.sel = ((0, 0), (1, 5))
    assert "alpha beta" in log.selected() and "gamma" in log.selected()

    # Wrapped lines join with the marker recorded on the previous line.
    log.lines = ["abc" + tui.WRAP_JOIN, "def", ""]
    log.sel = ((0, 0), (1, 3))
    assert log.selected() == "abcdef"

    # No selection and release without text clears it.
    log.sel = ((0, 0), (0, 0))
    log.word = False
    assert log.selected() == ""
    log.release()
    assert log.sel is None


def test_screen_log_replace_keeps_a_selection_in_step_and_drops_one_it_replaces():
    log = tui.ScreenLog()
    log.lines = ["one", "two", "three", ""]
    log.sel = ((2, 0), (2, 2))
    log.replace(0, 1, "one\nextra\n")
    assert log.lines[:4] == ["one", "extra", "two", "three"]
    assert log.sel == ((3, 0), (3, 2)) and log.selected() == "thr"
    log.sel = ((0, 1), (2, 1))
    log.replace(1, 3, "x\n")
    assert log.sel is None


def test_log_console_redraw_at_shrinks_a_block_and_keeps_the_next():
    log = tui.ScreenLog()
    console = Console(file=log, force_terminal=True, color_system=None, width=40, highlight=False)  # ty: ignore[invalid-argument-type]
    logc = tui.LogConsole(console, log)

    class Item:
        def __init__(self, text):
            self.text = text

        def __rich_console__(self, console, options):
            yield Text(self.text)

    first, second = Item("a\nb\nc"), Item("two")
    console.print(first)
    console.print(second)
    first.text = "x"
    logc.redraw_at(0)
    assert log.lines[:3] == ["x", "two", ""]
    assert logc.counts[:2] == [1, 1] and logc.starts[:2] == [0, 1]


def test_log_console_prints_whole_lines_and_absorbs_a_nested_print():
    log = tui.ScreenLog()
    console = Console(file=log, force_terminal=True, color_system=None, width=40, highlight=False)  # ty: ignore[invalid-argument-type]
    logc = tui.LogConsole(console, log)

    class Inner:
        def __rich_console__(self, console, options):
            console.print("inner", end="")
            yield Text("outer")

    console.print(Inner(), end="")
    assert log.lines[:3] == ["inner", "outer", ""]
    assert logc.counts == [2]
    logc.redraw_at(0)
    assert log.lines[:3] == ["inner", "outer", ""]


def test_log_console_keeps_blocks_consistent_when_a_print_fails():
    log = tui.ScreenLog()
    console = Console(file=log, force_terminal=True, color_system=None, width=40, highlight=False)  # ty: ignore[invalid-argument-type]
    logc = tui.LogConsole(console, log)

    class Bad:
        def __rich_console__(self, console, options):
            raise RuntimeError("bad renderable")

    console.print("ok")
    with pytest.raises(RuntimeError):
        console.print(Bad())
    assert len(logc.blocks) == len(logc.starts) == len(logc.counts) == 1


def test_log_console_redraw_at_keeps_a_direct_write_after_its_block():
    log = tui.ScreenLog()
    console = Console(file=log, force_terminal=True, color_system=None, width=40, highlight=False)  # ty: ignore[invalid-argument-type]
    logc = tui.LogConsole(console, log)

    class Item:
        def __init__(self, text):
            self.text = text
            self.bound = None

        def bind(self, callback):
            self.bound = callback

        def __rich_console__(self, console, options):
            yield Text(self.text)

    first, second = Item("one"), Item("two")
    console.print(first)
    console.print(second)
    log.write("direct\n")
    first.text = "one\ntwo lines"
    logc.redraw_at(0)
    assert log.lines[:4] == ["one", "two lines", "two", "direct"]
    second.text = "TWO"
    logc.redraw_at(1)
    assert log.lines[:4] == ["one", "two lines", "TWO", "direct"]
    assert logc.counts[:2] == [2, 1]


def test_log_console_print_clear_drop_reflow_and_control(monkeypatch):
    log = tui.ScreenLog()
    console = Console(file=log, force_terminal=True, color_system=None, width=30, highlight=False)  # ty: ignore[invalid-argument-type]
    logc = tui.LogConsole(console, log)

    class Item:
        def __init__(self, text, tag=""):
            self.text, self.tag = text, tag
            self.bound = None

        def bind(self, callback):
            self.bound = callback

        def __rich_console__(self, console, options):
            yield Text(self.text)

    first = Item("first", tag="user")
    second = Item("second")
    console.print(first)
    console.print(second)
    assert first.bound and second.bound
    assert logc.marks() == [0]
    first.bound(0)  # redraw block 0
    assert logc.mark() == 2

    logc.drop_from(5)
    logc.drop_from(1)
    assert len(logc.blocks) == 1
    logc.reflow(31)
    assert console.width == 31
    logc.reflow(31)  # no change
    log.offset = 1
    log.top = 0
    logc.reflow(40)
    assert logc.redraw_from(0, preserve_view=True) is None
    logc.clear()
    assert logc.blocks == [] and logc.starts == []

    # Recreate content and mouse handlers.
    tui.LogConsole(console, log)
    console.print(Item("one\ntwo"))
    control = tui.LogControl(log)
    widths = []
    log.on_width = widths.append
    log.width = 1
    content = control.create_content(20, 5)
    assert widths == [20] and content.line_count >= 0
    assert control.is_focusable() is False

    def event(kind, button=None, x=0, y=0):
        return SimpleNamespace(event_type=kind, position=SimpleNamespace(x=x, y=y), button=button)

    control.mouse_handler(event(MouseEventType.SCROLL_UP))
    control.mouse_handler(event(MouseEventType.SCROLL_DOWN))
    control.mouse_handler(event(MouseEventType.MOUSE_DOWN, MouseButton.LEFT, 1, 0))
    control.mouse_handler(event(MouseEventType.MOUSE_MOVE, MouseButton.LEFT, 2, 0))
    control.mouse_handler(event(MouseEventType.MOUSE_UP))
    assert control.mouse_handler(event("other")) is NotImplemented


def test_copy_to_clipboard_fallback_and_programs(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    output = SimpleNamespace(writes=[], flushed=0)
    output.write_raw = lambda text: output.writes.append(text)
    output.flush = lambda: setattr(output, "flushed", output.flushed + 1)
    tui.copy_to_clipboard("héllo", output)
    assert output.writes and output.writes[-1].startswith("\x1b]52;c:") is False
    assert output.writes[-1].startswith("\x1b]52;c;")
    assert output.flushed == 1

    # Program succeeds.
    calls = []
    monkeypatch.setattr(shutil, "which", lambda name: "/bin/pbcopy" if name == "pbcopy" else None)
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.setattr(subprocess, "run", lambda cmd, **k: calls.append(cmd))
    output2 = SimpleNamespace(writes=[], flushed=0)
    output2.write_raw = lambda text: output2.writes.append(text)
    output2.flush = lambda: setattr(output2, "flushed", output2.flushed + 1)
    tui.copy_to_clipboard("text", output2)
    assert calls == [["pbcopy"]] and output2.writes == []

    # Program fails -> OSC 52 fallback.
    def fail(cmd, **k):
        raise OSError("no clipboard")

    monkeypatch.setattr(subprocess, "run", fail)
    output3 = SimpleNamespace(writes=[], flushed=0)
    output3.write_raw = lambda text: output3.writes.append(text)
    output3.flush = lambda: setattr(output3, "flushed", output3.flushed + 1)
    tui.copy_to_clipboard("text", output3)
    assert output3.writes

    # SSH skips the local programs entirely.
    monkeypatch.setenv("SSH_CONNECTION", "1")
    ssh_out = SimpleNamespace(writes=[], flushed=0)
    ssh_out.write_raw = lambda text: ssh_out.writes.append(text)
    ssh_out.flush = lambda: setattr(ssh_out, "flushed", ssh_out.flushed + 1)
    tui.copy_to_clipboard("text", ssh_out)
    assert ssh_out.writes


def test_shell_input_completes_commands_paths_variables_and_replaces_only_the_word(tmp_path, monkeypatch):
    from prompt_toolkit.buffer import Buffer
    from prompt_toolkit.document import Document
    from prompt_toolkit.enums import EditingMode

    from fhl import inputs

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("")
    (tmp_path / "src" / "my file.txt").write_text("")
    (tmp_path / "run.sh").write_text("")
    (tmp_path / "run.sh").chmod(0o755)
    monkeypatch.setattr(inputs, "shell_commands", lambda: ["echo", "git", "python"])
    monkeypatch.setenv("HOME", "/home/someone")

    app = SimpleNamespace(
        output=SimpleNamespace(get_size=lambda: SimpleNamespace(columns=80, rows=30)),
        invalidate=lambda: None,
        editing_mode=EditingMode.EMACS,
    )
    area: Any = object.__new__(tui.InputArea)
    area.app = app
    area.host = SimpleNamespace(busy=False)
    area.commands = {}
    area.files = SimpleNamespace(root=tmp_path, matches=lambda q, n: [])
    area.needs_arg = set()
    area.buffer = Buffer()
    area.menu = []
    area.menu_at = 0
    area.menu_closed = False

    assert area._suggest("!py") == [("python ", "python", "")]
    assert area._suggest("!!gi")[0][0] == "git "
    assert area._suggest("!echo hi; py")[0][0] == "python "
    assert [c[0] for c in area._suggest("!cat src/")] == ["src/main.py ", "src/my\\ file.txt "]
    assert area._suggest("!cat src/my")[0][0] == "src/my\\ file.txt "
    assert area._suggest("!./ru")[0][0] == "./run.sh "
    assert area._suggest("!cd sr") == [("src/", "src/", "folder")]
    assert any(c[0] == "$HOME " for c in area._suggest("!echo $HO"))
    assert area._suggest("!cat -n") == []

    area.menu = area._suggest("!cat src/ma")
    assert area.menu_kind == "shell" and area.menu[0][0] == "src/main.py "
    area.buffer.set_document(Document("!cat src/ma", len("!cat src/ma")))
    area._accept_menu()
    assert area.buffer.text == "!cat src/main.py " and area.menu_closed

    area.menu = area._suggest("!cd sr")
    area.buffer.set_document(Document("!cd sr", len("!cd sr")))
    area._accept_menu()
    assert area.buffer.text == "!cd src/" and not area.menu_closed

    area.menu = area._suggest('!cat "src/ma')
    area.buffer.set_document(Document('!cat "src/ma"', len('!cat "src/ma')))
    area._accept_menu()
    assert area.buffer.text == "!cat src/main.py "

    from prompt_toolkit.history import InMemoryHistory

    area.buffer = tui.InputBuffer(history=InMemoryHistory())
    area.buffer.set_document(Document("!cat @ma", len("!cat @ma")))
    area.menu, area.menu_kind, area.menu_span = [("stale", "stale", "")], "shell", 3
    area._text_changed()
    assert area.menu == [] and area.menu_kind == "" and area.menu_span == 0


def test_input_hints_menu_help_suggest_and_ago(monkeypatch):
    from prompt_toolkit.enums import EditingMode

    app = SimpleNamespace(
        output=SimpleNamespace(get_size=lambda: SimpleNamespace(columns=80, rows=30)),
        invalidate=lambda: None,
        editing_mode=EditingMode.EMACS,
    )
    area: Any = object.__new__(tui.InputArea)
    area.app = app
    area.host = SimpleNamespace(busy=False)
    area.find = SimpleNamespace(text="")
    area.found = (0, 0)
    area.shell_mode = lambda: False
    area.finding = None
    area._width = lambda: 80

    assert area._hints() == [("class:dim", "F1 for help")]
    area.finding = "typing"
    assert "type to search" in area._hints()[0][1]
    area.find = SimpleNamespace(text="x")
    area.found = (2, 4)
    assert "2 of 4" in area._hints()[0][1]
    area.finding = None
    area.shell_mode = lambda: True
    assert "shell" in area._hints()[0][1]
    area.shell_mode = lambda: False
    area.host.busy = True
    assert "queues" in area._hints()[0][1]

    area.commands = {"/help": "show help", "/shell": "run shell"}
    assert area._suggest("/he")[0][0] == "/help"
    assert any(c[0] == "/help" for c in area._suggest("/e"))
    assert area._suggest("word") == []
    area.files = SimpleNamespace(matches=lambda q, n: ["src/", "main.py"])
    suggested = area._suggest("see @ma")
    assert suggested[0][0] == "@src/" and suggested[1][0] == "@main.py "

    area.menu = [("a", "label", "description"), ("b", "other", "")]
    area.menu_at = 0
    assert area._menu()
    area.menu = [("a", "label", "description")] * 20
    area.menu_at = 15
    assert "of 20" in area._menu()[-1][1]
    area.menu = []
    assert area._menu() == []

    monkeypatch.setattr(tui, "SHORTCUTS", [(f"k{i}", f"word {i}") for i in range(8)])
    area.help_page = 0
    area.host.busy = False
    app.output = SimpleNamespace(get_size=lambda: SimpleNamespace(columns=40, rows=6))
    paged = area._help()
    assert any("esc close" in text for _, text in paged)
    app.output = SimpleNamespace(get_size=lambda: SimpleNamespace(columns=120, rows=40))
    unpaged = area._help()
    assert unpaged

    area.app = SimpleNamespace(output=SimpleNamespace(get_size=lambda: (_ for _ in ()).throw(RuntimeError())))
    assert area._width() == 80

    now = 1_000_000.0
    assert tui.ago(now - 10, now=lambda: now) == "just now"
    assert tui.ago(now - 120, now=lambda: now) == "2m ago"
    assert tui.ago(now - 7200, now=lambda: now) == "2h ago"
    assert tui.ago(now - 90000, now=lambda: now) == "yesterday"
    assert tui.ago(now - 3 * 86400, now=lambda: now) == "3d ago"
    assert len(tui.ago(now - 40 * 86400, now=lambda: now)) == 10


def test_play_slam_tick_and_picker_helpers(monkeypatch):
    done = []
    invalidated = []

    class FakeSlam:
        n = 0

        def __init__(self, *args, **kwargs):
            self.args = args

        def done(self):
            self.n += 1
            return self.n > 1

    class Thread:
        def __init__(self, target, daemon=False):
            self.target = target

        def start(self):
            self.target()

    area: Any = object.__new__(tui.InputArea)
    area.slam = None
    area.app = SimpleNamespace(invalidate=lambda: invalidated.append(True))
    monkeypatch.setattr(tui.meter, "Slam", FakeSlam)
    monkeypatch.setattr(tui.threading, "Thread", Thread)
    monkeypatch.setattr(tui.time, "sleep", lambda s: None)
    area.play_slam(0.1, 0.5, "note", on_done=lambda: done.append(True))
    assert done == [True] and invalidated

    monkeypatch.setattr(tui, "ask", lambda *a, **k: "secret")
    assert tui.secret("title", style=None) == "secret"


def test_input_buffer_placeholder_editing_and_cut_tokens():
    from prompt_toolkit.clipboard import ClipboardData
    from prompt_toolkit.document import Document
    from prompt_toolkit.history import InMemoryHistory
    from prompt_toolkit.selection import PasteMode, SelectionState, SelectionType

    buf = tui.InputBuffer(history=InMemoryHistory())
    buf.text = "hello"
    assert buf.text == "hello"
    buf.insert_text("x", overwrite=True)
    assert buf.text == "xello"
    buf.paste_clipboard_data(ClipboardData("abc", SelectionType.LINES), paste_mode=PasteMode.EMACS, count=1)
    assert "abc" in buf.text

    buf.text = "a [Image #1] b"
    doc = Document(buf.text, cursor_position=5, selection=SelectionState(3, SelectionType.CHARACTERS))
    remaining, deleted = buf.cut_tokens(doc)
    assert deleted.text == "[Image #1]"
    assert remaining.text == "a  b"

    lined = Document("a [Image #1]\nb", cursor_position=5, selection=SelectionState(0, SelectionType.LINES))
    remaining, deleted = buf.cut_tokens(lined)
    assert "\n" in remaining.text or "\n" in deleted.text


def test_mid_message_menu_offers_only_skills():
    area: Any = object.__new__(tui.InputArea)
    area.commands = {"/model": "m", "/deploy": "ship", "/debug": "dbg"}
    area.skills = ["/deploy", "/debug"]
    area.files = None
    assert [m[0] for m in area._suggest("run /de")] == ["/deploy", "/debug"]
    assert [m[0] for m in area._suggest("use /deploy then /de")] == ["/debug"]
    assert area._suggest("run /mo") == []
    assert [m[0] for m in area._suggest("/mo")] == ["/model"]
    assert [m[0] for m in area._suggest("/deploy then /de")] == ["/debug"]
    assert area._suggest("example `run /de") == []
    assert area._suggest("example\n```sh\nrun /de") == []
    assert [m[0] for m in area._suggest("`run /deploy` then /de")] == ["/deploy", "/debug"]


def test_mid_message_menu_offers_an_available_skill_even_when_its_name_is_a_path():
    area: Any = object.__new__(tui.InputArea)
    area.commands = {"/tmp": "skill", "/deploy": "ship"}
    area.skills = ["/tmp", "/deploy"]
    area.files = None
    assert [m[0] for m in area._suggest("see /tmp")] == ["/tmp"]
    assert [m[0] for m in area._suggest("see /de")] == ["/deploy"]


def test_at_completion_browses_explicit_paths_and_keeps_folders_open(tmp_path):
    from fhl.inputs import FileIndex

    project = tmp_path / "project"
    project.mkdir()
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "note.txt").write_text("")
    area: Any = object.__new__(tui.InputArea)
    area.files = FileIndex(project)

    assert area._suggest("see @../out") == [("@../outside/", "../outside/", "folder")]
    assert area._suggest("see @../outside/") == [("@../outside/note.txt ", "../outside/note.txt", "")]
    assert area._suggest(f"see @{tmp_path}/out") == [(f"@{tmp_path}/outside/", f"{tmp_path}/outside/", "folder")]
    assert area._suggest("/new @../out") == [("@../outside/", "../outside/", "folder")]


def test_selecting_parent_path_folder_continues_completion(tmp_path):
    from prompt_toolkit.buffer import Buffer

    from fhl.inputs import FileIndex

    project = tmp_path / "project"
    project.mkdir()
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "nested.txt").write_text("")
    area: Any = object.__new__(tui.InputArea)
    area.files = FileIndex(project)
    area.commands = {}
    area.menu_closed = False
    area.buffer = Buffer(on_text_changed=lambda _: area._text_changed())
    area.buffer.insert_text("see @../out")
    assert area.menu[0][0] == "@../outside/"
    area._accept_menu()
    assert area.buffer.text == "see @../outside/"
    assert area.menu_visible()
    assert area.menu[0][0] == "@../outside/nested.txt "
