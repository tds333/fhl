"""Focused branch coverage for provider streaming, WebSocket steering, translation and error paths."""

import io
import json
from types import SimpleNamespace
from typing import Any

import pytest

from fhl.runtime import anthropic, imagefiles, providers, wsclient


def test_iter_sse_and_responses_read_stream_edges():
    assert list(providers.iter_sse([b"event: x\n", b"id: 1\n", b"data: one\n", b"data: two\n"])) == [("x", "one\ntwo")]
    with pytest.raises(providers.StreamInterrupted):
        providers.read_stream([b"data: [DONE]\n\n"])
    lines = [
        b"data: not-json\n",
        b"\n",
        b'data: {"type":"response.completed","response":{"status":"completed"}}\n',
        b"\n",
    ]
    assert providers.read_stream(lines)["status"] == "completed"

    kept, calls, text = providers.Responses().digest({"output": [{"type": "web_search_call", "id": "w"}]})
    assert kept == [{"type": "web_search_call", "id": "w"}] and calls == [] and text == ""


def test_responses_read_stream_keeps_one_item_per_output_index():
    def event_lines(event, payload):
        return [f"event: {event}\n".encode(), f"data: {json.dumps(payload)}\n".encode(), b"\n"]

    first = {"type": "function_call", "call_id": "c1", "name": "bash", "arguments": "{}"}
    second = {"type": "function_call", "call_id": "c2", "name": "bash", "arguments": "{}"}
    lines = [
        *event_lines(
            "response.output_item.done", {"type": "response.output_item.done", "output_index": 0, "item": first}
        ),
        *event_lines(
            "response.output_item.done", {"type": "response.output_item.done", "output_index": 0, "item": first}
        ),
        *event_lines(
            "response.output_item.done", {"type": "response.output_item.done", "output_index": 1, "item": second}
        ),
        *event_lines(
            "response.completed", {"type": "response.completed", "response": {"status": "completed", "output": []}}
        ),
    ]
    assert providers.read_stream(lines)["output"] == [first, second]


def test_ws_exchange_replaces_a_replayed_done_item():
    from fhl.runtime import providers as p

    agent = FakeAgent()
    item = {"type": "function_call", "call_id": "c1", "name": "bash", "arguments": "{}"}
    actions = [
        {"type": "response.created", "response": {"id": "r1"}},
        {"type": "response.output_item.done", "output_index": 0, "item": item},
        {"type": "response.output_item.done", "output_index": 0, "item": item},
        {"type": "response.completed", "response": {"id": "r1", "status": "completed"}},
    ]
    ws = FakeWS(actions, agent)
    result = p.Responses()._ws_exchange(agent, ws, wsclient, {"type": "response.create"}, p._SocketTracker(agent))
    assert result["output"] == [item]


def test_responses_ws_handshake_status_errors_become_http_errors(monkeypatch):
    provider = providers.Responses()
    agent = SimpleNamespace(
        cfg={"api_base": "https://example.test/v1", "prompt_cache_key": False},
        meta={},
        sending=lambda *a: None,
        fallback_http=lambda *a: None,
    )
    monkeypatch.setattr(provider, "body", lambda *a, **k: {})
    monkeypatch.setattr(provider, "steerable", lambda a: True)

    def handshake(*a, **k):
        raise wsclient.HandshakeError(503, "busy", {"retry-after": "1"})

    monkeypatch.setattr(provider, "send_ws", handshake)
    with pytest.raises(providers.HTTPStatusError) as exc:
        provider.send(agent, None, "responses")
    assert exc.value.status == 503 and exc.value.retry_after == 1


class FakeWS:
    def __init__(self, actions, agent):
        self.actions = list(actions)
        self.agent = agent
        self.sock = SimpleNamespace(settimeout=lambda t: None)
        self.sent = []
        self.fail_send = False

    def send_json(self, message):
        if self.fail_send:
            raise OSError("send failed")
        self.sent.append(message)

    def recv_json(self):
        action = self.actions.pop(0)
        if callable(action):
            return action(self)
        return action


class FakeAgent:
    _steer: Any
    late_result: Any
    accounted: list[Any]
    events: list[Any]

    def __init__(self):
        object.__setattr__(self, "cfg", {"stream_idle_timeout_ms": 100000})
        object.__setattr__(self, "_steer", None)
        object.__setattr__(self, "_resp", None)
        object.__setattr__(self, "events", [])
        object.__setattr__(self, "accounted", [])
        object.__setattr__(self, "late_result", "unset")

    def __setattr__(self, name, value):
        if name == "_steer" and value is None:
            old = self._steer
            if old is not None:
                object.__setattr__(self, "late_result", old("late"))
        object.__setattr__(self, name, value)

    def _on_stream(self, kind, data):
        self.events.append(kind)

    def account(self, last):
        self.accounted.append(last)


def test_ws_exchange_handles_steering_edge_cases_and_chain_completion(monkeypatch):
    from fhl.runtime import providers as p

    agent = FakeAgent()
    actions = []

    def early_and_non_dict(ws):
        assert agent._steer("early") is True
        return ["not a dict"]

    def steer_then_failed(ws):
        assert agent._steer("second") is True
        return {"type": "response.steer.failed"}

    def failing_send(ws):
        ws.fail_send = True
        assert agent._steer("boom") is False
        ws.fail_send = False
        return {"type": "response.steer.failed"}

    def steer_later(ws):
        assert agent._steer("later") is True
        return {"type": "response.completed", "response": {"id": "r1", "status": "completed"}}

    def accepted_empty(ws):
        return {"type": "response.steer.accepted"}

    actions = [
        early_and_non_dict,
        {"type": "response.created", "response": {"id": "r1"}},
        {"type": "response.output_item.done", "output_index": 0, "item": {"type": "message", "content": []}},
        {"type": "response.steer.accepted"},
        steer_then_failed,
        failing_send,
        accepted_empty,
        steer_later,
        {"type": "response.steer.accepted"},
        {"type": "response.created", "response": {"id": "r2"}},
        {"type": "response.completed", "response": {"id": "r2", "status": "completed"}},
    ]
    ws = FakeWS(actions, agent)
    result = p.Responses()._ws_exchange(agent, ws, wsclient, {"type": "response.create"}, p._SocketTracker(agent))
    assert result["output"][0] == {"type": "message", "content": []}
    assert result["_steered"] == ["early", "later"]
    assert agent.late_result is False
    assert len(agent.accounted) == 1 and agent.accounted[0]["id"] == "r1" and agent.accounted[0]["output"]


@pytest.mark.parametrize(
    "message,error_code",
    [
        ({"type": "response.failed", "response": {"error": {"code": "failed"}}}, "failed"),
        ({"type": "error", "code": "oops", "error": {"message": "bad"}}, "oops"),
    ],
)
def test_ws_exchange_raises_stream_failures(message, error_code):
    from fhl.runtime import providers as p

    agent = FakeAgent()
    ws = FakeWS([message], agent)
    with pytest.raises(p.StreamFailure) as exc:
        p.Responses()._ws_exchange(agent, ws, wsclient, {"type": "response.create"}, p._SocketTracker(agent))
    assert exc.value.code == error_code


def test_send_ws_drops_the_connection_when_the_exchange_is_interrupted(monkeypatch):
    provider = providers.Responses()
    agent = SimpleNamespace(_ws_conn=None, _set_abort=None, _check_cancel=None)
    monkeypatch.setattr(providers, "_ws_acquire", lambda *a, **k: (SimpleNamespace(), False))
    monkeypatch.setattr(
        providers.Responses, "_ws_exchange", lambda self, *a, **k: (_ for _ in ()).throw(ValueError("boom"))
    )
    dropped = []
    monkeypatch.setattr(providers, "_ws_drop", lambda a: dropped.append(a))
    with pytest.raises(ValueError, match="boom"):
        provider.send_ws(agent, "http://x", {}, {})
    assert dropped == [agent]


def test_merge_reasoning_details_and_chat_cache_markers():
    acc = [{"type": "reasoning", "text": "a"}]
    providers._merge_stream_list(acc, [{"index": 0, "type": "reasoning", "text": "b", "extra": None}])
    assert acc == [{"type": "reasoning", "text": "ab", "index": 0}]
    marked = providers._chat_mark_anthropic_cache([{"role": "user", "content": []}, {"role": "user", "content": "hi"}])
    assert marked[0]["content"] == [] and marked[1]["content"][0]["cache_control"] == {"type": "ephemeral"}


def test_ws_drop_release_abort_and_tracker_edges():
    from fhl.runtime import providers as p

    class BadClose:
        def close(self):
            raise RuntimeError("close failed")

    p._ws_drop(SimpleNamespace(_ws_conn=("u", {}, BadClose(), 0.0)))
    p._ws_drop(SimpleNamespace(_ws_conn=None))
    closed = []
    ws = SimpleNamespace(close=lambda: closed.append(True))
    p._ws_release(SimpleNamespace(_ws_conn=("u", {}, object(), 0.0)), ws)
    assert closed == [True]

    p._abort_socket(None)

    class BadSock:
        def shutdown(self, how):
            raise OSError("shutdown")

        def close(self):
            raise OSError("close")

    p._abort_socket(BadSock())

    tracker = p._SocketTracker(FakeAgent())
    assert tracker.track(None) is None
    tracker._aborted = True
    with pytest.raises(OSError, match="cancelled"):
        tracker.track(SimpleNamespace(shutdown=lambda how: None))

    watch = p._StallWatch(tracker, 0.0)
    watch._done.set()
    watch._run()


def test_gzip_fallback_without_meta_or_save_meta(monkeypatch):
    from fhl.runtime import providers as p

    bodies = iter([(b"compressed", True), (b"plain", False)])

    def encoded(agent, body, allow_gzip=True):
        return next(bodies)

    attempts = []

    def attempt(agent, url, headers, data, compressed, body, read_stream, active, timeout):
        attempts.append(compressed)
        if compressed:
            raise p.HTTPStatusError(415, "gzip not supported")
        return {"ok": True}

    monkeypatch.setattr(p, "_encoded_body", encoded)
    monkeypatch.setattr(p, "_gzip_fallback_needed", lambda exc, confirmed=False: True)
    monkeypatch.setattr(p, "_post_attempt", attempt)
    agent = SimpleNamespace()
    assert p._post(agent, "https://x", {}, {}, lambda r: {}) == {"ok": True}
    assert attempts == [True, False] and agent._request_gzip_off is True


def test_chat_digest_and_from_json_keep_vendor_fields():
    provider = providers.Chat()
    _kept, calls, text = provider.digest({"output": {"role": "assistant", "content": "hi", "tool_calls": ["bad"]}})
    assert calls == [] and text == "hi"
    data = {
        "choices": [
            {
                "message": {
                    "content": None,
                    "tool_calls": [{"id": "c"}],
                    "reasoning": "why",
                    "reasoning_details": [{"type": "x"}],
                },
                "finish_reason": "stop",
            }
        ],
        "usage": {},
        "model": "m",
    }
    out = provider.from_json(data)
    assert out["output"]["tool_calls"] == [{"id": "c"}]
    assert out["output"]["reasoning_content"] == "why"
    assert out["output"]["reasoning_details"] == [{"type": "x"}]
    with pytest.raises(providers.HTTPStatusError) as exc:
        provider.send(SimpleNamespace(cfg={}), None, "chat")
    assert exc.value.status == 400 and "openai-chat needs api_base" in exc.value.body


def test_chat_read_stream_handles_bad_json_reasoning_and_tool_extra_merging():
    provider = providers.Chat()
    lines = [
        b"data: not-json\n\n",
        b'data: {"choices":[{"delta":{"reasoning_content":"think "}}]}\n\n',
        b'data: {"choices":[{"delta":{"reasoning_content":"more"}}]}\n\n',
        b'data: {"choices":[{"delta":{"reasoning_content":42}}]}\n\n',
        (
            b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c","extra":{"a":1},'
            b'"function":{"name":"f","arguments":"{"}}]}}]}\n\n'
        ),
        (
            b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"extra":{"b":2},'
            b'"function":{"arguments":""}}]},"finish_reason":"tool_calls"}]}\n\n'
        ),
        b"data: [DONE]\n\n",
    ]
    agent = SimpleNamespace(_on_stream=lambda kind, data: None)
    result = provider.read_stream(io.BytesIO(b"".join(lines)), agent)
    output = result["output"]
    assert output["content"] == ""
    assert output["tool_calls"][0]["extra"] == {"a": 1, "b": 2}
    assert output["reasoning_content"] == "think more"


def test_anthropic_and_translation_edge_branches(monkeypatch):
    assert anthropic._retry_after({"retry_after_ms": "slow"}) is None
    assert anthropic._retry_after({"retry_after_ms": True}) is None
    assert anthropic._event_index({"index": True}, 0) is None

    events = [
        (None, "[]"),
        (None, json.dumps({"type": "message_start", "message": "bad"})),
        (
            None,
            json.dumps(
                {
                    "type": "message_start",
                    "message": {"id": "m", "content": [{"type": "text", "text": "x"}, "bad"], "usage": {}},
                }
            ),
        ),
        (None, json.dumps({"type": "message_start", "message": {"id": "m2", "content": "not-a-list"}})),
        (None, json.dumps({"type": "content_block_start", "index": 0, "content_block": "bad"})),
        (None, json.dumps({"type": "content_block_delta", "index": 0, "delta": "bad"})),
        (
            None,
            json.dumps(
                {
                    "type": "content_block_start",
                    "index": 1,
                    "content_block": {"type": "tool_use", "id": "t", "name": "f", "input": {}},
                }
            ),
        ),
        (
            None,
            json.dumps(
                {
                    "type": "content_block_delta",
                    "index": 1,
                    "delta": {"type": "input_json_delta", "partial_json": '{"x":1}'},
                }
            ),
        ),
        (None, json.dumps({"type": "content_block_stop", "index": 1})),
        (None, json.dumps({"type": "message_delta", "delta": "bad", "usage": "bad"})),
    ]
    message = anthropic.read_stream(events)
    assert len(message["content"]) == 1 and message["content"][0]["input"] == {"x": 1}
    plain_tool = anthropic.read_stream(
        [
            (
                None,
                json.dumps(
                    {
                        "type": "content_block_start",
                        "index": 0,
                        "content_block": {"type": "tool_use", "id": "t", "name": "f", "input": {}},
                    }
                ),
            ),
            (None, json.dumps({"type": "content_block_stop", "index": 0})),
        ]
    )
    assert plain_tool["content"][0]["input"] == {}

    class Resp:
        def __init__(self, payload):
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps(self.payload).encode()

    class Opener:
        def __init__(self, payload):
            self.payload = payload

        def open(self, req, timeout):
            return Resp(self.payload)

    monkeypatch.setattr(anthropic._auth, "api_opener", lambda: Opener({"data": "not-a-list"}))
    assert anthropic.list_models("k", "https://x") == []
    monkeypatch.setattr(
        anthropic._auth,
        "api_opener",
        lambda: Opener({"data": ["bad", {"id": "m", "display_name": "M", "max_input_tokens": 10}]}),
    )
    assert anthropic.list_models("k", "https://x") == [
        {"slug": "m", "display_name": "M", "context_window": 10, "visibility": "list"}
    ]

    points = providers.Anthropic.cache_points(
        [1, 2, 3, 4, 5],
        [{"role": "user", "content": [{"type": "text", "text": "x"}]} for _ in range(10)],
    )
    assert len(points) <= providers.CACHE_BREAKPOINTS - 1

    provider = providers.Anthropic()
    agent = SimpleNamespace(
        cfg={"model": "claude-opus-5-5", "parallel_tool_calls": False, "workdir": "/tmp"},
        prompt="p",
        tools=[],
    )
    monkeypatch.setattr(imagefiles, "outgoing", lambda agent, name: [])
    monkeypatch.setattr(provider, "sendable", lambda items: [])
    monkeypatch.setattr(provider, "joined_results", lambda items: [])
    monkeypatch.setattr(provider, "materialize_images", lambda items, cwd: [])
    params = provider.params(agent)
    assert params["tool_choice"] == {"type": "auto", "disable_parallel_tool_use": True}

    send_agent = SimpleNamespace(
        cfg={"api_base": "https://x"},
        request_ends=[],
        prompt="p",
        tools=[],
        sending=lambda *a: None,
        _on_stream=lambda *a: None,
        _check_cancel=lambda: None,
    )
    monkeypatch.setattr(provider, "params", lambda agent: {"messages": []})
    monkeypatch.setattr(providers, "_post", lambda *a, **k: (_ for _ in ()).throw(TimeoutError()))
    with pytest.raises(TimeoutError, match="timed out"):
        provider.send(send_agent, "token", "messages")

    def fail_os(*a, **k):
        raise OSError("boom") from ValueError("inner")

    monkeypatch.setattr(providers, "_post", fail_os)
    with pytest.raises(ConnectionError, match="inner"):
        provider.send(send_agent, "token", "messages")


def test_translation_edges():
    assert providers._anthropic_parts("hi") == [{"type": "text", "text": "hi"}]
    assert providers._anthropic_parts("") == []
    assert providers._anthropic_parts([{"type": "text", "text": "x"}, {"type": "text", "text": ""}]) == [
        {"type": "text", "text": "x"}
    ]
    assert providers.to_anthropic([{"role": "user", "content": []}]) == []
    assert providers.to_anthropic([{"role": "other", "content": "x"}]) == []
    assert providers.to_anthropic([{"role": "user", "content": [{"type": "text", "text": "x"}]}]) == [
        {"role": "user", "content": [{"type": "text", "text": "x"}]}
    ]
    assert providers._responses_parts([{"type": "image_url", "image_url": None}, {"type": "input_image"}]) == []
    assert providers._responses_parts([{"type": "input_image", "image_url": "https://img"}]) == [
        {"type": "input_image", "image_url": "https://img"}
    ]
    assert providers.to_responses([{"role": "other", "content": "x"}]) == []
    assert providers.to_responses(
        [{"role": "user", "content": [{"type": "text", "text": "x"}]}, {"role": "user", "content": "y"}]
    ) == [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "x"}]},
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "y"}]},
    ]
    assert providers.responses_to_chat(
        [
            {"role": "assistant", "content": "one"},
            {"role": "assistant", "content": "two"},
            {"role": "assistant", "content": ""},
            {"role": "other", "content": "ignored"},
        ]
    ) == [{"role": "assistant", "content": "onetwo"}]
    assert providers.chat_to_responses(
        [
            {"role": "system", "content": "rules"},
            {"role": "user", "content": []},
            {"role": "tool", "tool_call_id": "c", "content": "out"},
            {"role": "other", "content": "ignored"},
        ]
    ) == [
        {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "rules"}]},
        {"type": "function_call_output", "call_id": "c", "output": "out"},
    ]
