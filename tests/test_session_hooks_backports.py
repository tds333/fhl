"""Session start/end hook pairing, adapted from FreeHand #875."""

import io
from pathlib import Path
from unittest.mock import patch

from fakes import FakeResponses, say
from repl_driver import Driver, wait_until
from rich.console import Console

from fhl import config as fhl_config
from fhl import session, ui


def test_terminal_session_end_follows_the_session_being_left(tmp_path, monkeypatch):
    events = []

    def record(event, payload, cwd, **kw):
        if event in ("on_session_start", "on_session_end"):
            events.append((event, payload["session"], payload["cwd"], cwd))

    monkeypatch.setattr(ui.hooks, "run_event", record)
    srv = FakeResponses([[say("Hello.")]])
    try:
        fhl_config.save_setting("api_format", "openai-responses")
        fhl_config.save_setting("api_base", srv.url)
        first = session.create(tmp_path, interactive=True)
        drv = Driver(first, tmp_path)
        drv.turn("hello")
        drv.send("/new\r")
        wait_until(lambda: drv.app.dir != first, what="the new session")
        second = drv.app.dir
        monkeypatch.setattr(drv.app, "select", lambda *a, **kw: 0)
        drv.send("/resume\r")
        wait_until(lambda: drv.app.dir == first, what="the original session")
        drv.quit()
    finally:
        srv.close()
    assert events == [
        (event, d.name, str(tmp_path), tmp_path)
        for d in (first, second, first)
        for event in ("on_session_start", "on_session_end")
    ]


def test_resume_across_folders_pairs_hooks_with_each_directory(tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    first = session.create(tmp_path, interactive=True)
    second = session.create(other, interactive=True)
    with patch.object(ui.hooks, "run_event", autospec=True) as events:
        app = ui.Interactive(first, tmp_path, console=Console(file=io.StringIO()))
        with (
            patch.object(session, "all_sessions", return_value=[session.info(second)]),
            patch.object(app, "select", side_effect=[("all", None), 0]),
        ):
            app.resume()
        app.end_session()
    assert [(c.args[0], c.args[1], c.kwargs["cwd"]) for c in events.call_args_list] == [
        (event, {"session": directory.name, "cwd": str(folder)}, folder)
        for directory, folder in ((first, tmp_path), (second, other))
        for event in ("on_session_start", "on_session_end")
    ]
