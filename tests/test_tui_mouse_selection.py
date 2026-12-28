"""Mouse drag-selection in the log uses display cells even when prompt_toolkit reports character indices."""

import pytest
from prompt_toolkit.data_structures import Point
from prompt_toolkit.mouse_events import MouseButton, MouseEvent, MouseEventType

from fhl import tui


def log_with(text: str, height: int = 10) -> tui.ScreenLog:
    log = tui.ScreenLog()
    log.write(text + "\n")
    log.view(height)
    copied = []
    log.on_copy = copied.append
    return log


def send(
    control: tui.LogControl, kind: MouseEventType, x: int, y: int = 0, button: MouseButton = MouseButton.LEFT
) -> None:
    control.mouse_handler(MouseEvent(Point(x=x, y=y), kind, button, frozenset()))


def drag(text: str, start: int, end: int) -> tuple[str, tui.ScreenLog]:
    log = log_with(text)
    control = tui.LogControl(log)
    send(control, MouseEventType.MOUSE_DOWN, start)
    for x in range(start + 1, end):
        send(control, MouseEventType.MOUSE_MOVE, x)
    send(control, MouseEventType.MOUSE_UP, end)
    return log.selected(), log


def test_a_drag_over_cjk_text_selects_the_pointered_cells():
    text, _ = drag("中文abc中文def", 2, 10)
    assert text == "abc中文def"


def test_reverse_drag_without_move_includes_emoji_on_legacy_mouse_up():
    log = log_with("中文🙂abc尾")
    copied = []
    log.on_copy = copied.append
    control = tui.LogControl(log)
    send(control, MouseEventType.MOUSE_DOWN, 5)
    send(control, MouseEventType.MOUSE_UP, 2, button=MouseButton.UNKNOWN)
    assert copied == ["🙂abc"]


def test_the_release_cell_is_part_of_the_selection():
    log = log_with("hello world")
    control = tui.LogControl(log)
    send(control, MouseEventType.MOUSE_DOWN, 6)
    send(control, MouseEventType.MOUSE_MOVE, 9)
    send(control, MouseEventType.MOUSE_UP, 10)
    assert log.selected() == "world"


@pytest.mark.parametrize("button", [MouseButton.RIGHT, MouseButton.MIDDLE])
def test_non_left_click_leaves_selection_and_clipboard_unchanged(button):
    log = log_with("中文abc🙂测试xyz")
    copied = []
    log.on_copy = copied.append
    control = tui.LogControl(log)
    send(control, MouseEventType.MOUSE_DOWN, 2)
    send(control, MouseEventType.MOUSE_MOVE, 5)
    send(control, MouseEventType.MOUSE_UP, 6)
    assert copied == ["abc🙂测"]

    send(control, MouseEventType.MOUSE_DOWN, 9, button=button)
    send(control, MouseEventType.MOUSE_UP, 9, button=button)
    assert log.selected() == "abc🙂测"
    assert copied == ["abc🙂测"]


def test_a_double_click_on_a_cjk_word_takes_the_word():
    log = log_with(" 中文 abc")
    copied = []
    log.on_copy = copied.append
    control = tui.LogControl(log)
    send(control, MouseEventType.MOUSE_DOWN, 1)
    send(control, MouseEventType.MOUSE_UP, 1)
    send(control, MouseEventType.MOUSE_DOWN, 1)
    send(control, MouseEventType.MOUSE_UP, 1)
    assert copied == ["中文"]


def test_a_double_click_on_an_ascii_word_copies_the_whole_word():
    log = log_with(" hello world")
    copied = []
    log.on_copy = copied.append
    control = tui.LogControl(log)
    send(control, MouseEventType.MOUSE_DOWN, 2)
    send(control, MouseEventType.MOUSE_UP, 2)
    send(control, MouseEventType.MOUSE_DOWN, 2)
    send(control, MouseEventType.MOUSE_UP, 2)
    assert copied == ["hello"]


def test_a_drag_after_wide_characters_lines_up_with_the_pointer():
    text, _ = drag("中文abc", 2, 5)
    assert text == "abc"


@pytest.mark.parametrize("row", [0, 2])
def test_a_click_on_the_edge_without_moving_does_not_scroll_the_log(row):
    log = log_with("line\n" * 5 + "end", height=3)
    log.scroll(2)
    log.view(3)
    top = log.top
    control = tui.LogControl(log)
    send(control, MouseEventType.MOUSE_DOWN, 0, y=row)
    send(control, MouseEventType.MOUSE_UP, 0, y=row)
    log.view(3)
    assert log.top == top


def test_a_mouse_event_below_the_lines_does_not_fail():
    log = log_with("one line")
    control = tui.LogControl(log)
    send(control, MouseEventType.MOUSE_DOWN, 4, y=7)
    send(control, MouseEventType.MOUSE_UP, 4, y=7)
    assert isinstance(log.selected(), str)


def test_jumping_to_a_message_does_not_deadlock_with_output_being_printed():
    import threading

    from rich.console import Console

    log = tui.ScreenLog()
    console = tui.LogConsole(Console(file=__import__("io").StringIO(), force_terminal=True, width=80), log)
    jump = threading.Thread(target=log.to_mark, args=(-1,), daemon=True)
    with console.lock:
        jump.start()
        jump.join(0.2)
        got = log.lock.acquire(timeout=2)
        if got:
            log.lock.release()
    jump.join(2)
    assert got and not jump.is_alive()


def test_search_measures_dense_matches_in_one_pass(monkeypatch):
    log = tui.ScreenLog()
    text = "界aA" * 100
    log.lines = [text, ""]
    log.view(10)
    measured = 0
    original = tui.get_cwidth

    def measure(s):
        nonlocal measured
        measured += len(s)
        return original(s)

    monkeypatch.setattr(tui, "get_cwidth", measure)
    assert log.search("a") == (200, 200)
    line = log.view(10)[0]
    assert log.found == (0, 399)
    assert "".join(ch for style, ch in line if "class:search.current" in style) == "A"
    assert "".join(ch for style, ch in line if "class:search" in style) == "aA" * 100
    assert measured < 6 * len(text)
