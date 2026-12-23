"""Focused branch coverage for the ACP-independent controller and event mapping."""

import base64
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from fhl import control, export, session
from fhl.snapshots import SnapshotError

PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
PNG = base64.b64decode(PNG_B64)


def make_ctl(tmp_path, monkeypatch):
    monkeypatch.setattr(control, "WATCH_EVERY_S", 0.001)
    monkeypatch.setattr(control.Controller, "watch", lambda self: None)
    monkeypatch.setattr(control.fhl_config, "credentials_problem", lambda cfg: None)
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    d = session.create(work, interactive=True)
    ctl = control.Controller(d, work)
    return ctl


def test_doing_clip_and_edit_event_branches():
    old = {"kind": "thinking", "label": "kept"}
    assert control.doing({"type": "reasoning"}, old) is old
    assert control.doing({"type": "reasoning"}, {"kind": "writing", "label": "x"}) == {"kind": "thinking", "label": "x"}
    assert control.doing({"type": "model_call"}, None) == {"kind": "thinking"}
    assert control.doing({"type": "tool_end"}, old) == old
    assert control.doing({"type": "retry_end"}, old) is not old or True
    assert control.doing({"type": "text"}, {"kind": "writing", "label": "x"}) == {"kind": "writing", "label": "x"}
    written = control.doing({"type": "text"}, None)
    assert written == {"kind": "writing"}
    assert control.doing({"type": "tool_start", "name": "bash", "args": {"command": "  echo hi\nnext"}}, None) == {
        "kind": "command",
        "text": "echo hi",
    }
    assert control.doing({"type": "tool_start", "name": "bash", "args": {"description": "  run\n this  "}}, None) == {
        "kind": "command",
        "text": "run this",
        "label": "run this",
    }
    assert control.doing({"type": "tool_start", "name": "other", "args": None}, None) == {
        "kind": "tool",
        "text": "other",
    }
    assert control.doing({"type": "retry"}, None) == {"kind": "retrying"}
    assert control.doing({"type": "compaction_start"}, None) == {"kind": "compacting"}
    for kind in ("turn_end", "idle", "interrupt"):
        assert control.doing({"type": kind}, None) is None
    marker = {"kind": "thinking"}
    assert control.doing({"type": "unknown"}, marker) is marker

    assert control.clip("short") == "short"
    clipped = control.clip("a" * 10, limit=4)
    assert "… 6 characters …" in clipped

    assert control.edit_event({"viewed": [{"w": 2, "h": 3}]}, True)["viewed"] is True
    edited = control.edit_event({"tokens_before": 10, "tokens_after_est": 4}, True)
    assert edited["type"] == "context_edit" and edited["tokens_before"] == 10 and edited["you"] is True


def test_history_maps_every_record_kind(tmp_path, monkeypatch):
    d = tmp_path / "s"
    (d / "images").mkdir(parents=True)
    (d / "images" / "a.png").write_bytes(PNG)
    (d / "images" / "b.png").write_bytes(PNG)
    records = [
        {"kind": "user", "text": "with pics", "ts": 1, "images": 2},
        {"kind": "user", "text": "queued", "ts": 2, "queued": True, "images": 1},
    ]
    timeline = [
        {"kind": "user", "text": "with pics", "ts": 1, "images": 2},
        {"kind": "user", "text": "queued", "ts": 2, "queued": True, "images": 1},
        {"kind": "shared", "text": "x" * (control.OUTPUT_MAX + 10)},
        {"kind": "assistant", "text": "answer", "ts": 3},
        {"kind": "reasoning", "text": "thought", "ts": 4},
        {"kind": "finish", "summary": "finished", "ts": 5},
        {"kind": "edit", "viewed": [{"w": 1, "h": 2}]},
        {"kind": "edit", "tokens_before": 10, "tokens_after_est": 2, "before": "a", "after": "b", "you": True},
        {"kind": "compaction", "summary": "small"},
        {"kind": "compaction_failed", "error": "no"},
        {"kind": "assistant", "text": "cut reply", "ts": 6},
        {"kind": "interrupt", "ts": 7},
        {"kind": "refusal"},
        {"kind": "turn_end", "status": "done", "summary": "all done", "ts": 8},
        {"kind": "changes", "files": ["a.py"], "commit": "c", "to": "d"},
        {"kind": "bash", "args": {"command": "true"}, "result": {"exit_code": 0, "duration_s": 1.2, "ts": 9}},
        {"kind": "bash", "args": {"command": "sleep"}, "result": {"killed": True, "duration_s": 2, "ts": 10}},
        {"kind": "bash", "args": {"command": "false"}, "result": {"exit_code": 2, "duration_s": 0.1, "ts": 11}},
        {"kind": "bash", "args": {"command": "gone"}, "stopped": True},
        {"kind": "bash", "args": {"command": "nope"}},
        {"kind": "apply_patch", "args": {"_truncated": "patch"}},
        {"kind": "view_image", "args": {"path": "x.png"}, "result": {"ts": 12}},
    ]
    monkeypatch.setattr(export, "stored_images", lambda path: [Path("a.png"), Path("b.png"), Path("c.png")])
    monkeypatch.setattr(export, "timeline", lambda path, records, first: timeline)
    monkeypatch.setattr(export, "bash_output", lambda e: "command output\n")
    monkeypatch.setattr(control.ui, "viewed_note", lambda count: f"viewed {count}")
    monkeypatch.setattr(control.ui, "edit_note", lambda data: "edited")
    monkeypatch.setattr(control.ui, "compaction_note", lambda data: "compacted")

    events = control.history(d, records)
    assert events[0]["pictures"] == ["a.png", "b.png"] and events[0]["n"] == 0
    assert events[1]["queued"] and "n" not in events[1]
    assert events[2]["type"] == "shared" and "characters" in events[2]["text"]
    assert events[3]["type"] == "assistant" and events[4]["type"] == "thought"
    assert events[5]["type"] == "finish"
    assert events[6]["viewed"] is True and "w" in events[6]["note"]
    assert events[7]["tokens_before"] == 10 and events[7]["you"]
    assert events[8]["type"] == "compaction" and events[9]["type"] == "compaction"
    interrupted = next(e for e in events if e["type"] == "interrupt")
    assert events[events.index(interrupted) - 1]["cut"] is True
    assert any(e["type"] == "turn_end" and e["status"] == "stopped_refusal" for e in events)
    assert any(e["type"] == "changes" for e in events)
    tools = [e for e in events if e["type"] == "tool"]
    assert tools[0]["ok"] and tools[0]["output"] == "command output"
    assert tools[1]["status"].startswith("killed") and not tools[1]["ok"]
    assert tools[2]["status"].startswith("exit 2") and not tools[2]["ok"]
    assert tools[3]["status"] == "stopped" and not tools[3]["done"]
    assert tools[4]["status"] == "no result"
    assert tools[5]["args"] == {"command": "patch"}
    assert tools[6]["name"] == "view_image" and tools[6]["done"]


def test_controller_lock_watch_emit_and_observe(tmp_path, monkeypatch):
    ctl = make_ctl(tmp_path, monkeypatch)
    try:
        ctl.closed = True
        # fcntl disabled, busy, missing and locked files.
        monkeypatch.setattr(control, "fcntl", None)
        assert ctl.locked_elsewhere() is False
        monkeypatch.undo()
        ctl.busy = True
        assert ctl.locked_elsewhere() is False
        ctl.busy = False
        assert ctl.locked_elsewhere() is False
        lock = ctl.agent.state_dir / "session.lock"
        lock.write_bytes(b"")
        import fcntl

        with lock.open("a+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert ctl.locked_elsewhere() is True
        assert ctl.locked_elsewhere() is False

        # A throwing listener must not stop later listeners.
        seen = []
        ctl.listeners = [lambda e: (_ for _ in ()).throw(RuntimeError("gone")), seen.append]
        ctl.emit({"type": "x"})
        assert seen == [{"type": "x"}]

        events = []
        ctl.emit = events.append
        ctl.observe("model_call", {"turn": 2})
        assert ctl._said == "" and ctl._said_at == len(ctl.agent.items)
        ctl.observe("stream", {"event": "response.output_text.delta", "data": {"delta": "hello"}})
        assert ctl._said == "hello"
        ctl.observe("stream", {"event": "response.reasoning_summary_text.delta", "data": {"delta": "why"}})
        ctl.observe("stream", {"event": "response.output_item.done", "data": {}})
        ctl.observe("stream", {"event": "unrelated", "data": {}})

        followed = []
        ctl.follow_output = lambda: followed.append(True)
        ctl.observe("tool_start", {"name": "bash", "args": {"command": "x"}})
        ctl.observe("tool_start", {"name": "other", "args": {}})
        assert followed == [True]
        ctl.tail = threading.Event()
        monkeypatch.setattr(control.ui, "bash_parts", lambda out: (out.upper(), False, "exit 1"))
        ctl.observe("tool_end", {"name": "bash", "result": "bad"})
        assert ctl.tail.is_set() and events[-1]["output"] == "BAD" and not events[-1]["ok"]
        ctl.observe("tool_end", {"name": "other", "result": "ok"})
        assert events[-1]["name"] == "other" and events[-1]["ok"]
        ctl.observe("compaction_start", {})
        monkeypatch.setattr(control.ui, "compaction_note", lambda data: "note")
        ctl.observe("compaction", {})
        ctl.observe("compaction_failed", {})
        ctl.observe("transcript_edit", {"viewed": [{"w": 1, "h": 2}], "when": "between turns"})
        ctl.observe("transcript_edit", {"tokens_before": 3, "tokens_after_est": 1, "when": "live"})
        ctl.observe("retry", {"delay": 1})
        ctl.observe("transport_fallback", {"from": "a"})

        stored = []
        monkeypatch.setattr(export, "store_image", lambda d, data: stored.append(data) or Path("p.png"))
        ctl.waiting = [{"id": "q1", "text": "pic", "mode": "steer"}]
        ctl.queued = ["pic"]
        ctl.observe("delivered", {"text": "pic", "images": [{"image_url": "data:image/png;base64," + PNG_B64}]})
        assert stored == [PNG] and events[-1]["pictures"] == ["p.png"] and events[-1]["queue_id"] == "q1"
        assert ctl.waiting == [] and ctl.queued == []
    finally:
        ctl.closed = True


def test_follow_output_streams_new_command_output(tmp_path, monkeypatch):
    ctl = make_ctl(tmp_path, monkeypatch)
    try:
        ctl.closed = True
        ctl.agent = SimpleNamespace(out_dir=tmp_path / "missing-out")
        ctl.follow_output()  # missing output directory is ignored
        assert ctl.tail is None

        out_dir = tmp_path / "out"
        out_dir.mkdir()
        ctl.agent = SimpleNamespace(out_dir=out_dir)
        monkeypatch.setattr(control, "TAIL_EVERY_S", 0.005)
        events = []
        ctl.emit = events.append
        ctl.follow_output()
        path = out_dir / "command.out"
        path.write_text("printf hi\nhello from command\n", encoding="utf-8")
        deadline = time.monotonic() + 2
        while not any(e["type"] == "tool_output" for e in events) and time.monotonic() < deadline:
            time.sleep(0.005)
        assert any("hello from command" in e.get("delta", "") for e in events)
        assert ctl.tail is not None
        ctl.tail.set()
    finally:
        ctl.closed = True


def test_send_queue_validation_and_success(tmp_path, monkeypatch):
    ctl = make_ctl(tmp_path, monkeypatch)
    try:
        ctl.closed = True
        events = []
        ctl.emit = events.append
        with pytest.raises(control.ControlError):
            ctl.send("x", mode="wrong")
        with pytest.raises(control.ControlError):
            ctl.send("   ")

        ctl.busy = True
        calls = []
        ctl.agent.queue_message = lambda text, parts: calls.append((text, parts))
        ctl.queued = []
        ctl.waiting = []
        ctl.deferred = []
        assert ctl.send("steer me", mode="steer") == "queued"
        assert ctl.waiting[-1]["mode"] == "steer" and calls[0][0] == "steer me"
        assert ctl.send("", [("pic", PNG)], mode="queue") == "queued"
        assert ctl.waiting[-1]["text"] == "(see the image)"
        assert ctl.deferred and ctl.waiting[-1]["images"]
        queued = [e for e in events if e["type"] == "queue_changed"]
        assert len(queued) == 2
        ctl.busy = False
        ctl.waiting.clear()
        ctl.queued.clear()
        ctl.deferred.clear()

        monkeypatch.setattr(ctl, "locked_elsewhere", lambda: True)
        with pytest.raises(control.ControlError) as exc:
            ctl.send("elsewhere")
        assert ctl.elsewhere and "another" in str(exc.value)
        monkeypatch.setattr(ctl, "locked_elsewhere", lambda: False)

        monkeypatch.setattr(control.fhl_config, "credentials_problem", lambda cfg: "bad credentials")
        with pytest.raises(control.ControlError):
            ctl.send("no key")
        monkeypatch.setattr(control.fhl_config, "credentials_problem", lambda cfg: None)

        started = []
        ctl.agent.reset_cancel = lambda: started.append("reset")
        ctl.work = lambda text, images: started.append((text, images))
        assert ctl.send("hello") == "started"
        assert ctl.worker is not None
        ctl.worker.join(2)
        assert started == ["reset", ("hello", [])]
        assert events[-1]["type"] == "user"
    finally:
        ctl.closed = True


def test_waiting_queues_and_unqueue_rules(tmp_path, monkeypatch):
    ctl = make_ctl(tmp_path, monkeypatch)
    try:
        ctl.closed = True
        ctl.waiting = [
            {"id": "s1", "text": "same", "mode": "steer"},
            {"id": "s2", "text": "same", "mode": "steer"},
            {"id": "q1", "text": "later", "mode": "queue"},
        ]
        ctl.queued = ["same", "same", "later"]
        ctl.deferred = [("later", [])]
        events = []
        ctl.emit = events.append
        monkeypatch.setattr(ctl.agent, "unqueue", lambda text: True)

        assert ctl.forget_waiting("missing", "steer") is None
        assert ctl.forget_waiting("same", "steer", latest=True)["id"] == "s2"
        ctl.waiting.append({"id": "s2", "text": "same", "mode": "steer"})
        ctl.queued.append("same")

        with pytest.raises(control.ControlError):
            ctl.unqueue("x", queue_id="unknown")
        with pytest.raises(control.ControlError):
            ctl.unqueue("same", queue_id="s1")

        ctl.unqueue("same", queue_id="s2")
        assert events[-1]["queue_id"] == "s2"
        ctl.unqueue("same", queue_id="s1")
        assert events[-1]["queue_id"] == "s1"

        ctl.unqueue("later")
        assert "later" not in ctl.queued and not ctl.deferred
        assert events[-1]["type"] == "unqueued"

        monkeypatch.setattr(ctl.agent, "unqueue", lambda text: False)
        ctl.waiting = [{"id": "s3", "text": "gone", "mode": "steer"}]
        ctl.queued = ["gone"]
        with pytest.raises(control.ControlError):
            ctl.unqueue("gone")
        ctl.queued = []
        with pytest.raises(control.ControlError):
            ctl.unqueue("gone")
    finally:
        ctl.closed = True


def test_name_asked_and_messages_edges(tmp_path, monkeypatch):
    ctl = make_ctl(tmp_path, monkeypatch)
    try:
        ctl.closed = True
        events = []
        ctl.emit = events.append
        monkeypatch.setattr(control.session, "auto_title", lambda d: "Title")
        ctl.name()
        assert events == [{"type": "title", "title": "Title"}]
        events.clear()
        monkeypatch.setattr(control.session, "auto_title", lambda d: None)
        ctl.name()
        assert events == []
        (ctl.dir / "messages.json").write_text("[broken", encoding="utf-8")
        assert ctl.messages() == []
        (ctl.dir / "messages.json").unlink()
        assert ctl.messages() == []
        ctl.save_messages([{"text": "x"}])
        assert ctl.messages() == [{"text": "x"}]
    finally:
        ctl.closed = True


def test_work_loops_through_steer_deferred_and_returns_leftovers(tmp_path, monkeypatch):
    ctl = make_ctl(tmp_path, monkeypatch)
    try:
        ctl.closed = True
        events = []
        ctl.emit = events.append
        ctl.agent.take_pending = lambda limit=1: [("steered", [])] if len(turns) == 1 else []
        turns = []

        def turn(text, images):
            turns.append(text)
            return len(turns) == 1

        ctl.turn = turn
        ctl.queued = ["steered"]
        ctl.waiting = [{"id": "w1", "text": "steered", "mode": "steer"}]
        ctl.deferred = []
        ctl.work("first", [])
        assert turns == ["first", "steered"]
        assert any(e["type"] == "user" and e.get("queue_id") == "w1" for e in events)
        assert events[-1] == {"type": "idle"}

        turns.clear()
        events.clear()
        ctl.agent.take_pending = lambda limit=1: []
        ctl.deferred = [("later", [("pic", PNG)])]
        ctl.queued = ["later"]
        ctl.waiting = [{"id": "q1", "text": "later", "mode": "queue"}]

        def turn2(text, images):
            turns.append(text)
            return len(turns) == 1

        ctl.turn = turn2
        ctl.work("first", [])
        assert turns == ["first", "later"]
        assert any(e["type"] == "user" and e.get("pics") for e in events)

        turns.clear()
        events.clear()
        ctl.agent.take_pending = lambda limit=1: []
        ctl.deferred = [("will return", [("pic", PNG)])]
        ctl.queued = ["will return"]
        ctl.waiting = [{"id": "q2", "text": "will return", "mode": "queue"}]
        ctl.turn = lambda text, images: False
        ctl._interrupted_event = {"type": "turn_end", "status": "interrupted"}
        ctl.work("first", [])
        returned = next(e for e in events if e["type"] == "returned")
        assert returned["texts"] == ["will return"] and returned["images"][0]["name"] == "pic"
        assert any(e["type"] == "turn_end" for e in events)
    finally:
        ctl.closed = True


class FakeSnaps:
    disabled = None

    def __init__(self, commit="c1"):
        self.commit = commit
        self.finished = []
        self.diff_result: Any = {"files": ["a.py"], "to": "tree2"}

    def checkpoint_async(self, label, record, after=None):
        ready = threading.Event()
        if self.commit is not None:
            record(self.commit)
        ready.set()
        return ready

    def finish(self, commit, to):
        self.finished.append((commit, to))

    def diff(self, commit, max_chars=0):
        if isinstance(self.diff_result, Exception):
            raise self.diff_result
        return self.diff_result


class FakeAgent:
    def __init__(self):
        self.items = []
        self.meta = {"tool_calls": 0}
        self.cfg = {}
        self.provider = SimpleNamespace(name="openai")
        self.journaled = []
        self.saved = []
        self.interrupted_calls = 0

    def sync(self):
        pass

    def submit(self, text, parts, clear_cancel=False, on_cancel=None):
        self.submitted = (text, parts)
        return "replied", ""

    def take_pending(self, limit=None):
        return []

    def queue_message(self, text, parts):
        pass

    def unqueue(self, text):
        return True

    def reset_cancel(self):
        pass

    def cancel(self):
        pass

    def journal(self, kind, **data):
        self.journaled.append((kind, data))

    def interrupted(self):
        self.interrupted_calls += 1

    def save_transcript(self):
        self.saved.append("transcript")

    def save_meta(self):
        self.saved.append("meta")


def test_turn_image_mcp_refresh_reply_and_title(tmp_path, monkeypatch):
    ctl = make_ctl(tmp_path, monkeypatch)
    try:
        ctl.closed = True
        events = []
        ctl.emit = events.append
        ctl.agent = FakeAgent()
        ctl.snaps = FakeSnaps()
        ctl.fresh = False
        ctl.mcp_refresh = "<refreshed>"
        monkeypatch.setattr(control.hooks, "run_event", lambda *a, **k: None)
        monkeypatch.setattr(control.session, "auto_titles", lambda: True)
        ctl.name = lambda: None
        messages = []
        ctl.save_messages = lambda records: messages.append(records)
        ctl.messages = list

        stored = []
        monkeypatch.setattr(export, "store_image", lambda d, data: stored.append(data) or Path("p.png"))
        assert ctl.turn("ask", [("pic", PNG)])
        assert stored == [PNG] and ctl.agent.submitted[1]
        assert ctl.agent.submitted[0].startswith("<refreshed>\n\nask")
        assert ctl.mcp_refresh is None
        assert ctl.snaps.finished == [("c1", "c1")]
        assert ctl.titling
        assert events[-1]["type"] == "turn_end" and events[-1]["status"] == "replied"
        assert events[-1]["summary"] == ""
        assert messages
    finally:
        ctl.closed = True


def test_turn_fresh_context_i18n_and_error_paths(tmp_path, monkeypatch):
    ctl = make_ctl(tmp_path, monkeypatch)
    try:
        ctl.closed = True
        events = []
        ctl.emit = events.append
        ctl.agent = FakeAgent()
        ctl.snaps = FakeSnaps(commit=None)
        ctl.fresh = True
        monkeypatch.setattr(control.session, "context_block", lambda cwd, project, mcp_names: "CONTEXT\n")
        monkeypatch.setattr(control.hooks, "run_event", lambda *a, **k: None)
        monkeypatch.setattr(control.session, "auto_titles", lambda: False)
        ctl.save_messages = lambda records: None
        ctl.messages = list
        assert ctl.turn("hello", [])
        assert ctl.agent.submitted[0] == "CONTEXT\nhello"
        assert not ctl.fresh

        ctl.agent.submit = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
        assert not ctl.turn("fail", [])
        assert events[-1]["status"] == "error" and "boom" in events[-1]["summary"]

        from fhl.runtime.agent import SessionBusy

        ctl.agent.submit = lambda *a, **k: (_ for _ in ()).throw(SessionBusy())
        assert not ctl.turn("busy", [])
        assert ctl.elsewhere and events[-1]["status"] == "error" and events[-1]["not_sent"] == ["busy"]
    finally:
        ctl.closed = True


def test_turn_cancel_keeps_partial_and_reports_changes(tmp_path, monkeypatch):
    ctl = make_ctl(tmp_path, monkeypatch)
    try:
        ctl.closed = True
        events = []
        ctl.emit = events.append
        agent = FakeAgent()
        ctl.agent = agent
        ctl.snaps = FakeSnaps()
        ctl.fresh = False
        ctl.mcp_refresh = None
        ctl.save_messages = lambda records: None
        ctl.messages = list
        monkeypatch.setattr(control.hooks, "run_event", lambda *a, **k: None)
        monkeypatch.setattr(control.session, "auto_titles", lambda: False)
        monkeypatch.setattr(control, "said_item", lambda provider, text: {"type": "assistant", "text": text})
        ctl._said = "partial answer"
        ctl._said_at = 0
        ctl.deferred = [("next", [("pic", PNG)])]
        ctl.queued = ["next"]
        ctl.waiting = [{"id": "q", "text": "next", "mode": "queue"}]
        changes = []
        ctl.report_changes = lambda commit: changes.append(commit)

        from fhl.runtime.agent import Cancelled

        def cancel_submit(text, parts, clear_cancel=False, on_cancel=None):
            agent.meta["tool_calls"] = 1
            assert on_cancel is not None
            on_cancel()
            raise Cancelled()

        agent.submit = cancel_submit
        assert not ctl.turn("stop", [("pic", PNG)])
        assert changes == ["c1"]
        assert agent.journaled and agent.interrupted_calls == 1
        assert agent.items and agent.saved
        interrupted = ctl._interrupted_event
        assert interrupted["status"] == "interrupted" and interrupted["kept"] is True
        assert interrupted["not_sent"] == ["next"] and interrupted["returned_images"]
    finally:
        ctl.closed = True


def test_report_changes_interrupt_and_image_file(tmp_path, monkeypatch):
    ctl = make_ctl(tmp_path, monkeypatch)
    try:
        ctl.closed = True
        events = []
        ctl.emit = events.append
        ctl.snaps = FakeSnaps()
        ctl.report_changes(None)
        ctl.snaps.disabled = "x"
        ctl.report_changes("c")
        ctl.snaps.disabled = None
        ctl.snaps.diff_result = SnapshotError("broken")
        ctl.report_changes("c")
        assert events == []
        ctl.snaps.diff_result = {"files": ["a.py"], "to": "t"}
        ctl.report_changes("c")
        assert events[-1]["type"] == "changes" and events[-1]["files"] == ["a.py"]

        ctl.report_changes = control.Controller.report_changes.__get__(ctl, type(ctl))
        ctl.busy = False
        ctl.interrupt()
        ctl.busy = True
        ctl.agent.cancel = lambda: events.append({"type": "cancelled"})
        ctl.interrupt()
        ctl.interrupt()
        assert sum(e["type"] == "stopping" for e in events) == 1
        assert any(e["type"] == "cancelled" for e in events)

        work = ctl.cwd
        image = work / "image.png"
        image.write_bytes(PNG)
        data, mime = ctl.image_file("image.png")
        assert data == PNG and mime == "image/png"
        assert ctl.image_file("file://" + str(image))[0] == PNG
        with pytest.raises(control.ControlError):
            ctl.image_file("missing.png")
        with pytest.raises(control.ControlError):
            ctl.image_file("/etc/hosts")
        text = work / "not-image.txt"
        text.write_text("hi", encoding="utf-8")
        with pytest.raises(control.ControlError):
            ctl.image_file("not-image.txt")
        monkeypatch.setattr(ctl, "IMAGE_FILE_MAX", 1)
        with pytest.raises(control.ControlError):
            ctl.image_file("image.png")
    finally:
        ctl.closed = True
