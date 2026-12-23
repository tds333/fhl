"""Focused branch coverage for the ACP protocol surface and stdio transport."""

import base64
import json
import sys
import threading
from types import SimpleNamespace
from typing import Any, ClassVar, cast

import pytest

from fhl import acp, control, session

PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
PNG = base64.b64decode(PNG_B64)


def image_block(**extra):
    return {"type": "image", "mimeType": "image/png", "data": PNG_B64, **extra}


def resource_block(**resource):
    return {"type": "resource", "resource": {"uri": "file:///demo.txt", "text": "hello", **resource}}


def test_rpc_error_and_content_validation_branches():
    err = acp.RpcError(-1, "nope")
    assert (err.code, err.message) == (-1, "nope")

    for value in (None, "", "bad\x00"):
        with pytest.raises(acp.RpcError) as exc:
            acp.string({"x": value}, "x")
        assert exc.value.code == -32602
    assert acp.string({"x": "ok"}, "x") == "ok"

    bad_blocks = [
        None,
        1,
        [],
        ["not-an-object"],
        [{"type": "text", "text": 5}],
        [{"type": "resource_link", "name": "", "uri": "u"}],
        [{"type": "resource", "resource": []}],
        [{"type": "image", "mimeType": "image/png", "data": "~~~~"}],
        [{"type": "resource", "resource": {"uri": "u", "blob": "~~~~"}}],
        [{"type": "resource", "resource": {"uri": "u", "blob": base64.b64encode(b"\xff").decode()}}],
        [{"type": "image", "mimeType": "image/png", "data": base64.b64encode(b"not an image").decode()}],
        [{"type": "image", "mimeType": "image/jpeg", "data": PNG_B64}],
        [{"type": "image", "mimeType": "application/pdf", "data": PNG_B64}],
        [{"type": "resource", "resource": {"uri": "u", "blob": PNG_B64, "mimeType": "text/plain"}}],
        [{"type": "audio", "data": "AA=="}],
        [{"type": "text", "text": "   "}],
        [
            image_block(),
            image_block(),
            image_block(),
            image_block(),
            image_block(),
            image_block(),
            image_block(),
            image_block(),
            image_block(),
        ],
    ]
    for blocks in bad_blocks:
        with pytest.raises(acp.RpcError) as exc:
            acp.content(blocks)
        assert exc.value.code == -32602

    text, images = acp.content(
        [
            {"type": "text", "text": "hello"},
            {"type": "resource_link", "name": "doc", "uri": "file:///doc"},
            resource_block(),
            resource_block(text=None, blob=base64.b64encode(b"plain bytes").decode(), mimeType="text/plain"),
            image_block(),
        ]
    )
    assert "hello" in text and "doc: file:///doc" in text and "plain bytes" in text
    assert images and images[0][1] == PNG


class DummyBroker:
    def __init__(self):
        self.cancelled = 0
        self.closed = 0

    def cancel(self):
        self.cancelled += 1

    def close(self):
        self.closed += 1


class DummyWorker:
    def join(self, timeout=None):
        return None


def dummy_ctl(tmp_path):
    return SimpleNamespace(
        dir=tmp_path,
        listeners=[],
        agent=SimpleNamespace(cfg={}, items=[], out_dir=tmp_path),
        worker=DummyWorker(),
        closed=False,
        tail=None,
    )


def test_conversation_event_text_tools_and_turn_end(tmp_path):
    ctl = dummy_ctl(tmp_path)
    out = []
    conv = acp.Conversation(cast(Any, ctl), cast(Any, DummyBroker()), out.append)

    conv.event({"type": "text", "delta": "ignored because inactive"})
    assert out == []
    conv.active = True

    conv.text("agent_message_chunk", "")
    assert out == []
    conv.event({"type": "reasoning", "delta": "thought"})
    conv.event({"type": "text", "delta": "answer"})
    conv.event({"type": "tool_output", "delta": "no active tool"})
    conv.tool_update("nothing", "failed")
    assert not [m for m in out if m["params"]["update"]["sessionUpdate"] == "tool_call_update"]

    conv.event({"type": "tool_start", "name": "bash", "args": {"command": "printf x", "description": "run it"}})
    tool_id = conv.tool
    conv.event({"type": "tool_output", "delta": "one"})
    conv.event({"type": "tool_output", "delta": "two"})
    conv.event({"type": "tool_end", "ok": False, "output": "broken"})
    assert conv.tool is None
    updates = [m["params"]["update"] for m in out]
    start = next(u for u in updates if u["sessionUpdate"] == "tool_call")
    assert start["toolCallId"] == tool_id and start["kind"] == "execute" and start["title"] == "run it"
    end = [u for u in updates if u["sessionUpdate"] == "tool_call_update"][-1]
    assert end["status"] == "failed" and end["content"][0]["content"]["text"] == "broken"

    conv.event({"type": "tool_start", "name": "other", "args": None})
    different = cast(Any, conv.tool)
    conv.event({"type": "tool_end", "ok": True, "output": "ok"})
    assert conv.tool is None and different
    updates = [m["params"]["update"] for m in out]
    assert [u for u in updates if u["sessionUpdate"] == "tool_call"][-1]["kind"] == "other"

    conv.event({"type": "turn_end", "status": "stopped_max_turns", "summary": "no more turns"})
    assert conv.status == "stopped_max_turns" and not conv.not_sent
    updates = [m["params"]["update"] for m in out]
    assert any(isinstance(u.get("content"), dict) and u["content"].get("text") == "no more turns" for u in updates)
    conv.event({"type": "turn_end", "status": "error", "not_sent": True, "summary": "not sent"})
    assert conv.not_sent
    conv.event({"type": "retry", "error": "hidden"})
    conv.event({"type": "transport_fallback"})
    conv.event({"type": "turn_end", "status": "replied", "summary": "not shown"})
    assert not any(
        isinstance(u.get("content"), dict) and u["content"].get("text") == "not shown"
        for u in [m["params"]["update"] for m in out]
    )


def test_conversation_prompt_validation_and_outcomes(tmp_path, monkeypatch):
    monkeypatch.setattr(acp.fhl_config, "credentials_problem", lambda cfg: None)

    class Ctl:
        def __init__(self, tmp_path):
            self.dir = tmp_path
            self.listeners = []
            self.agent = SimpleNamespace(cfg={}, items=[], out_dir=tmp_path)
            self.worker = DummyWorker()
            self.closed = False
            self.tail = None
            self.cancelled = 0
            self.conv: Any = None

        def send(self, text, images):
            self.sent = (text, images)

        def interrupt(self):
            self.cancelled += 1

    ctl = Ctl(tmp_path)
    conv = acp.Conversation(cast(Any, ctl), cast(Any, DummyBroker()), lambda msg: None)
    ctl.conv = conv
    conv.active = True
    with pytest.raises(acp.RpcError):
        conv.prompt(1, [{"type": "text", "text": "busy"}], lambda *_: None)

    conv.active = False
    monkeypatch.setattr(acp.fhl_config, "credentials_problem", lambda cfg: "need login")
    with pytest.raises(acp.RpcError) as exc:
        conv.prompt(1, [{"type": "text", "text": "x"}], lambda *_: None)
    assert "Authentication" in exc.value.message

    monkeypatch.setattr(acp.fhl_config, "credentials_problem", lambda cfg: None)
    with pytest.raises(acp.RpcError):
        conv.prompt(1, [], lambda *_: None)

    def failing_send(text, images):
        raise RuntimeError("send failed")

    ctl.send = failing_send
    with pytest.raises(RuntimeError):
        conv.prompt(1, [{"type": "text", "text": "x"}], lambda *_: None)
    assert not conv.active

    cases = [
        ("replied", False, {"result": {"stopReason": "end_turn"}}),
        ("done", False, {"result": {"stopReason": "end_turn"}}),
        ("stopped_refusal", False, {"result": {"stopReason": "refusal"}}),
        ("stopped_max_turns", False, {"result": {"stopReason": "max_turn_requests"}}),
        ("context_full", False, {"result": {"stopReason": "max_tokens"}}),
        ("interrupted", False, {"result": {"stopReason": "cancelled"}}),
        ("error", False, {"error": {"code": -32603, "message": "The fhl turn failed or reached a usage limit."}}),
    ]

    for status, cancelled, expected in cases:
        replies = []
        ctl2 = Ctl(tmp_path)
        conv2 = acp.Conversation(cast(Any, ctl2), cast(Any, DummyBroker()), lambda msg: None)
        ctl2.conv = conv2

        def send(text, images, status=status, cancelled=cancelled, ctl=ctl2):
            ctl.conv.status = status
            ctl.conv.cancelled = cancelled

        ctl2.send = send
        conv2.prompt(
            1, [{"type": "text", "text": "x"}], lambda rid, reply, replies=replies: replies.append((rid, reply))
        )
        cast(Any, conv2.finished).join(2)
        assert replies == [(1, expected)]

    replies = []
    ctl3 = Ctl(tmp_path)
    conv3 = acp.Conversation(cast(Any, ctl3), cast(Any, DummyBroker()), lambda msg: None)
    ctl3.conv = conv3

    def send_not_sent(text, images):
        conv3.status = "error"
        conv3.not_sent = True

    ctl3.send = send_not_sent
    conv3.prompt(1, [{"type": "text", "text": "x"}], lambda rid, reply: replies.append((rid, reply)))
    cast(Any, conv3.finished).join(2)
    assert replies[0][1]["error"]["code"] == -32000


def test_conversation_cancel_close_and_replay(tmp_path, monkeypatch):
    ctl = dummy_ctl(tmp_path)
    broker = DummyBroker()
    conv = acp.Conversation(cast(Any, ctl), cast(Any, broker), lambda msg: None)
    conv.cancel()
    assert broker.cancelled == 0

    ctl.cancelled = 0
    ctl.interrupt = lambda: setattr(ctl, "cancelled", ctl.cancelled + 1)
    conv.active = True
    conv.cancel()
    assert conv.cancelled and broker.cancelled == 1 and ctl.cancelled == 1

    ctl.tail = threading.Event()
    conv.finished = DummyWorker()
    conv.close()
    assert ctl.closed and ctl.tail.is_set() and broker.closed == 1
    assert conv.event not in ctl.listeners
    ctl2 = dummy_ctl(tmp_path)
    conv_no_tail = acp.Conversation(cast(Any, ctl2), cast(Any, DummyBroker()), lambda msg: None)
    conv_no_tail.close()
    assert ctl2.closed

    events = [
        {"type": "user", "text": "question", "pictures": ["pic.png"]},
        {"type": "assistant", "text": "answer"},
        {"type": "thought", "text": "considering"},
        {"type": "tool", "name": "bash", "args": {"command": "true"}, "output": "ok", "ok": True},
    ]
    monkeypatch.setattr(control, "history", lambda d: events)
    ctl.image_file = lambda raw: (PNG, "image/png")
    messages = []
    conv2 = acp.Conversation(cast(Any, ctl), cast(Any, broker), messages.append)
    conv2.replay()
    updates = [m["params"]["update"] for m in messages]
    assert [u["sessionUpdate"] for u in updates].count("user_message_chunk") == 2
    assert "agent_thought_chunk" in [u["sessionUpdate"] for u in updates]
    assert "tool_call_update" in [u["sessionUpdate"] for u in updates]


def test_server_receive_validation_and_error_mapping(monkeypatch):
    out = []
    server = acp.Server(out.append)

    for raw in (b"{bad", b"\xff"):
        server.receive(raw)
        assert out[-1]["error"]["code"] == -32700
    invalid = [
        b"[]",
        json.dumps({"jsonrpc": "1.0", "id": 1, "method": "x"}).encode(),
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": 4}).encode(),
        json.dumps({"jsonrpc": "2.0", "id": True, "method": "x"}).encode(),
    ]
    for raw in invalid:
        server.receive(raw)
        assert out[-1]["error"]["code"] == -32600

    before = len(out)
    server.receive(json.dumps({"jsonrpc": "2.0", "method": "note"}).encode())
    assert len(out) == before

    server.pending.add(11)
    server.receive(json.dumps({"jsonrpc": "2.0", "id": 11, "method": "x"}).encode())
    assert out[-1]["id"] is None and out[-1]["error"]["code"] == -32600
    server.pending.clear()

    server.receive(json.dumps({"jsonrpc": "2.0", "id": 12, "method": "x", "params": []}).encode())
    assert out[-1]["error"]["code"] == -32602

    for raised, code in ((ValueError("x"), -32602), (control.ControlError("x"), -32000), (RuntimeError("x"), -32603)):

        def dispatch(method, params, rid, raised=raised):
            raise raised

        monkeypatch.setattr(server, "dispatch", dispatch)
        server.receive(json.dumps({"jsonrpc": "2.0", "id": 13, "method": "x", "params": {}}).encode())
        assert out[-1]["error"]["code"] == code
        assert 13 not in server.pending


def test_server_dispatch_initialize_sessions_and_missing_methods(monkeypatch, tmp_path):
    out = []
    server = acp.Server(out.append)
    with pytest.raises(acp.RpcError):
        server.dispatch("initialize", {"protocolVersion": "1"}, 1)
    with pytest.raises(acp.RpcError):
        server.dispatch("initialize", {"protocolVersion": 0}, 1)
    with pytest.raises(acp.RpcError):
        server.dispatch("initialize", {"protocolVersion": 1, "clientCapabilities": []}, 1)
    result = server.dispatch("initialize", {"protocolVersion": 1, "clientCapabilities": {}}, 1)
    assert result["protocolVersion"] == 1
    with pytest.raises(acp.RpcError) as exc:
        server.dispatch("initialize", {"protocolVersion": 1}, 2)
    assert "Already" in exc.value.message

    with pytest.raises(acp.RpcError) as exc:
        server.dispatch("unknown", {}, 2)
    assert exc.value.code == -32601
    with pytest.raises(acp.RpcError) as exc:
        server.dispatch("session/prompt", {"sessionId": "missing"}, 2)
    assert "Unknown session" in exc.value.message

    called = []
    server.sessions["s"] = cast(
        Any, SimpleNamespace(cancel=lambda: called.append("cancel"), prompt=lambda *a: called.append("prompt"))
    )
    assert server.dispatch("session/cancel", {"sessionId": "s"}, None) == {}
    assert server.dispatch("session/prompt", {"sessionId": "s", "prompt": []}, 2) == {}
    assert called == ["cancel", "prompt"]

    # receive() returns no response for prompt requests it hands to the conversation, and handles cancel notifications.
    server.receive(
        json.dumps(
            {"jsonrpc": "2.0", "id": 3, "method": "session/prompt", "params": {"sessionId": "s", "prompt": []}}
        ).encode()
    )
    server.receive(json.dumps({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "s"}}).encode())
    assert 3 in server.pending
    server.pending.discard(3)

    monkeypatch.setattr(server, "open", lambda params, load: {"loaded": load})
    assert server.dispatch("session/new", {"cwd": "/x"}, 4) == {"loaded": False}
    assert server.dispatch("session/load", {"cwd": "/x"}, 5) == {"loaded": True}

    server2 = acp.Server(out.append)
    with pytest.raises(acp.RpcError) as exc:
        server2.dispatch("session/new", {"cwd": str(tmp_path)}, None)
    assert "Initialize" in exc.value.message


def test_server_open_validation_loading_and_cleanup(monkeypatch, tmp_path):
    out = []
    server = acp.Server(out.append)
    server.initialized = True

    server.sessions = cast(Any, {f"s{i}": object() for i in range(64)})
    with pytest.raises(acp.RpcError) as exc:
        server.open({"cwd": str(tmp_path), "mcpServers": []}, load=False)
    assert exc.value.code == -32001
    server.sessions.clear()

    for cwd in (".", tmp_path / "missing"):
        with pytest.raises(acp.RpcError):
            server.open({"cwd": str(cwd), "mcpServers": []}, load=False)
    with pytest.raises(ValueError):
        server.open({"cwd": str(tmp_path), "mcpServers": [{}]}, load=False)

    for sid in ("../bad", "", "a/b"):
        with pytest.raises(acp.RpcError):
            server.open({"cwd": str(tmp_path), "mcpServers": [], "sessionId": sid}, load=True)
    with pytest.raises(acp.RpcError):
        server.open({"cwd": str(tmp_path), "mcpServers": [], "sessionId": "missing"}, load=True)

    rid = "loaded"
    root = session.sessions_dir()
    directory = root / rid
    directory.mkdir(parents=True)
    (directory / "config.json").write_text(json.dumps({"workdir": str(tmp_path)}), encoding="utf-8")
    saved = tmp_path / "other"
    saved.mkdir()
    with pytest.raises(acp.RpcError):
        server.open({"cwd": str(saved), "mcpServers": [], "sessionId": rid}, load=True)

    old = cast(Any, SimpleNamespace(active=True, close=lambda: None))
    server.sessions[rid] = old
    with pytest.raises(acp.RpcError) as exc:
        server.open({"cwd": str(tmp_path), "mcpServers": [], "sessionId": rid}, load=True)
    assert exc.value.code == -32000
    old.active = False
    old.closed = False
    old.close = lambda: setattr(old, "closed", True)

    class Broker:
        instances: ClassVar[list] = []

        def __init__(self, d, specs):
            self.closed = False
            Broker.instances.append(self)

        def close(self):
            self.closed = True

    class Ctl:
        fresh = False
        locked_elsewhere = lambda self: False
        mcp_names = None
        mcp_refresh = None

        def __init__(self, d, cwd):
            self.dir = d
            self.agent = SimpleNamespace(cfg={})
            self.listeners = []
            self.tail = None

    monkeypatch.setattr(acp.acp_mcp, "Broker", Broker)
    monkeypatch.setattr(acp.control, "Controller", Ctl)
    monkeypatch.setattr(acp.acp_mcp, "servers", lambda settings, directory: {"one": {}, "gone": {"_acp_removed": True}})
    monkeypatch.setattr(acp.mcp, "note", lambda names, command: "note:" + ",".join(names))
    replay = []
    monkeypatch.setattr(acp.Conversation, "replay", lambda self: replay.append(self.ctl.dir.name))

    assert server.open({"cwd": str(tmp_path), "mcpServers": [], "sessionId": rid}, load=True) == {}
    conv = server.sessions[rid]
    assert old.closed and conv.ctl.dir == directory and replay == [rid]
    assert "note:one" in conv.ctl.mcp_refresh and "one" in conv.ctl.mcp_names
    assert "gone" not in conv.ctl.mcp_names

    server.sessions.pop(rid)
    assert server.open({"cwd": str(tmp_path), "mcpServers": [], "sessionId": rid}, load=True) == {}

    # Locked session and exception cleanup close the broker.
    monkeypatch.setattr(Ctl, "locked_elsewhere", lambda self: True)
    with pytest.raises(acp.RpcError) as exc:
        server.open({"cwd": str(tmp_path), "mcpServers": []}, load=False)
    assert exc.value.code == -32000
    assert Broker.instances[-1].closed

    monkeypatch.setattr(Ctl, "locked_elsewhere", lambda self: False)

    def broken(*a, **k):
        raise RuntimeError("broken")

    monkeypatch.setattr(acp.control, "Controller", broken)
    with pytest.raises(RuntimeError):
        server.open({"cwd": str(tmp_path), "mcpServers": []}, load=False)
    assert Broker.instances[-1].closed
    monkeypatch.setattr(acp.control, "Controller", Ctl)

    # Creating a new session and a conversation without replay/close event branches.
    created = root / "created"
    created.mkdir()
    monkeypatch.setattr(acp.session, "create", lambda cwd, interactive, overrides: created)
    assert server.open({"cwd": str(tmp_path), "mcpServers": []}, load=False) == {"sessionId": "created"}
    assert server.sessions["created"].finished is None

    # Loading when MCP names are empty says so, and closing the server closes sessions.
    monkeypatch.setattr(acp.control, "Controller", Ctl)
    monkeypatch.setattr(acp.acp_mcp, "servers", lambda settings, directory: {})
    assert server.open({"cwd": str(tmp_path), "mcpServers": [], "sessionId": rid}, load=True) == {}
    assert "No MCP servers." in server.sessions[rid].ctl.mcp_refresh

    closed = []
    server.sessions = {
        "a": SimpleNamespace(cancel=lambda: closed.append("cancel"), close=lambda: closed.append("close"))
    }
    server.close()
    assert closed == ["cancel", "close"]


def test_stdio_send_stopped_done_and_oserror(monkeypatch, tmp_path):
    stdout = tmp_path / "stdout.txt"
    with stdout.open("w", encoding="utf-8") as stream:
        monkeypatch.setattr(sys, "stdout", stream)
        wire = acp.Stdio()
        wire.send({"jsonrpc": "2.0", "text": "ok"})
        wire.done.set()
        wire.thread.join(2)
        assert not wire.thread.is_alive()
        wire.stopped.set()
        wire.send({"ignored": True})

        monkeypatch.setattr(acp.select, "select", lambda *a: ([], [1], []))
        monkeypatch.setattr(acp.os, "write", lambda fd, data: (_ for _ in ()).throw(OSError("closed")))
        broken = acp.Stdio()
        broken.send({"will": "fail"})
        broken.thread.join(2)
        assert broken.stopped.is_set()
