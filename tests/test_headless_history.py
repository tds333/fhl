"""Headless turns keep the history and file checkpoints a later session needs."""

from __future__ import annotations

import io
import json

import pytest
from fakes import FakeResponses, call, make_session, say
from rich.console import Console

from fhl import export, ui


def journal(h):
    return [json.loads(line) for line in (h / "log" / "journal.jsonl").read_text().splitlines()]


def records(h):
    return json.loads((h / "messages.json").read_text())


def test_the_first_headless_turn_is_journaled_and_recorded(tmp_path):
    srv = FakeResponses([[say("first answer")]])
    try:
        h = make_session(tmp_path, srv.url)
        (h / "task.md").write_text("hello there", encoding="utf-8")
        rc, _ = ui.run_headless(h, console=Console(file=io.StringIO()))
        assert rc == 0
        assert [e["text"] for e in journal(h) if e["kind"] == "user"] == ["hello there"]
        assert [e["text"] for e in export.timeline(h) if e["kind"] == "user"] == ["hello there"]
        saved = records(h)
        assert saved[0]["text"] == "hello there"
        assert saved[0]["commit"]
        assert (h / "snapshots.json").is_file()
    finally:
        srv.close()


@pytest.mark.parametrize("message", [None, "not this one"])
def test_a_headless_turn_refused_as_busy_leaves_no_message_record(tmp_path, message):
    from fhl.runtime.agent import Agent

    h = make_session(tmp_path, "http://127.0.0.1:1")
    holder = Agent(h)
    with holder._session_lock():
        output = io.StringIO()
        assert ui.run_headless(h, console=Console(file=output), message=message) == (2, "")
        assert "already running" in output.getvalue()
    assert not (h / "snapshots.json").exists()
    assert not (h / "messages.json").exists()


def test_a_resumed_headless_turn_gets_its_own_record(tmp_path):
    srv = FakeResponses([[say("first answer")], [say("second answer")]])
    try:
        h = make_session(tmp_path, srv.url)
        (h / "task.md").write_text("first question", encoding="utf-8")
        assert ui.run_headless(h, console=Console(file=io.StringIO()))[0] == 0
        before = len(json.loads((h / "transcript.json").read_text())["items"])
        assert ui.run_headless(h, console=Console(file=io.StringIO()), message="second question")[0] == 0
        saved = records(h)
        assert [row["text"] for row in saved] == ["first question", "second question"]
        assert saved[1]["commit"] and saved[1]["items"] == before
        assert [e["text"] for e in export.timeline(h) if e["kind"] == "user"] == ["first question", "second question"]
    finally:
        srv.close()


@pytest.mark.parametrize("outcome", ["disabled", "diff_error"])
def test_headless_checkpoint_unavailable_or_finish_error_does_not_stop_turn(tmp_path, monkeypatch, outcome):
    from fhl.snapshots import SnapshotError

    class BrokenSnapshots:
        def __init__(self, *args):
            pass

        def checkpoint(self, label):
            return None if outcome == "disabled" else "commit"

        def diff(self, commit, max_chars):
            raise SnapshotError("snapshot failed")

        def finish(self, commit, end):
            raise AssertionError("diff should fail first")

    monkeypatch.setattr(ui, "Snapshots", BrokenSnapshots)
    srv = FakeResponses([[call("bash", 1, command="true")], [say("answer")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert ui.run_headless(h, console=Console(file=io.StringIO()))[0] == 0
        assert records(h)[0]["commit"] == (None if outcome == "disabled" else "commit")
    finally:
        srv.close()


def test_text_only_headless_turn_does_not_claim_user_edits(tmp_path, monkeypatch):
    h = make_session(tmp_path, "http://127.0.0.1:1")
    work = tmp_path / "work"
    mine = work / "manual"

    def respond(self):
        mine.write_text("mine")
        return {"status": "completed", "output": [say("ok")]}

    monkeypatch.setattr(ui.Agent, "call_model", respond)
    assert ui.run_headless(h, console=Console(file=io.StringIO()))[0] == 0
    snaps = ui.Snapshots(h, work)
    snaps.undo(require_end=True)
    assert mine.read_text() == "mine"
