"""The standard-library Anthropic transport: URLs, headers, SSE assembly and model listing."""

import json
from http.server import BaseHTTPRequestHandler

import pytest
from fakes import send_json
from test_runtime import serve

from fhl.runtime import anthropic


def sse(name, payload):
    return (name, json.dumps(payload))


def tool_stream_events():
    return [
        sse(
            "message_start",
            {
                "type": "message_start",
                "message": {
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "model": "claude-test",
                    "content": [],
                    "stop_reason": None,
                    "stop_sequence": None,
                    "usage": {"input_tokens": 100, "cache_creation_input_tokens": 50, "cache_read_input_tokens": 850},
                    "input_transformations": [{"type": "deleted"}],
                },
            },
        ),
        sse("ping", {"type": "ping"}),
        sse(
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "thinking", "thinking": "", "signature": ""},
            },
        ),
        sse(
            "content_block_delta",
            {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "Plan"}},
        ),
        sse(
            "content_block_delta",
            {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "sig-1"}},
        ),
        sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
        sse(
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "tool_use", "id": "toolu_1", "name": "bash", "input": {}},
            },
        ),
        sse(
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "input_json_delta", "partial_json": '{"command":'},
            },
        ),
        sse(
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "input_json_delta", "partial_json": '"echo hi"}'},
            },
        ),
        sse("content_block_stop", {"type": "content_block_stop", "index": 1}),
        sse(
            "content_block_start",
            {"type": "content_block_start", "index": 2, "content_block": {"type": "text", "text": ""}},
        ),
        sse(
            "content_block_delta",
            {"type": "content_block_delta", "index": 2, "delta": {"type": "text_delta", "text": "ok"}},
        ),
        sse("content_block_stop", {"type": "content_block_stop", "index": 2}),
        sse(
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": "refusal", "stop_sequence": None, "stop_details": {"type": "refusal"}},
                "usage": {"output_tokens": 40},
            },
        ),
        sse("message_stop", {"type": "message_stop"}),
    ]


def test_urls_and_headers():
    assert anthropic.messages_url("https://api.example/") == "https://api.example/v1/messages"
    assert anthropic.models_url("https://api.example") == "https://api.example/v1/models?limit=1000"
    headers = anthropic.headers("sk-ant-test", accept="text/event-stream")
    assert headers == {
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "x-api-key": "sk-ant-test",
        "anthropic-version": "2023-06-01",
    }
    assert "anthropic-beta" not in headers


def test_read_stream_assembles_blocks_and_emits_updates():
    updates = []
    message = anthropic.read_stream(tool_stream_events(), lambda kind, data: updates.append((kind, data)))
    assert message["id"] == "msg_1" and message["model"] == "claude-test"
    assert message["stop_reason"] == "refusal" and message["stop_details"] == {"type": "refusal"}
    assert message["usage"] == {
        "input_tokens": 100,
        "cache_creation_input_tokens": 50,
        "cache_read_input_tokens": 850,
        "output_tokens": 40,
    }
    assert message["input_transformations"] == [{"type": "deleted"}]
    assert message["content"] == [
        {"type": "thinking", "thinking": "Plan", "signature": "sig-1"},
        {"type": "tool_use", "id": "toolu_1", "name": "bash", "input": {"command": "echo hi"}},
        {"type": "text", "text": "ok"},
    ]
    assert updates == [
        ("response.reasoning_summary_part.added", {}),
        ("response.reasoning_summary_text.delta", {"delta": "Plan"}),
        ("response.reasoning_summary_part.done", {}),
        ("response.output_item.done", {}),
        ("response.output_text.delta", {"delta": "ok"}),
        ("response.output_item.done", {}),
        ("response.completed", {}),
    ]


def test_read_stream_cut_talk_ignores_noise_and_skips_incomplete_tool_input():
    events = [
        ("message_start", "{not json"),
        sse(
            "message_start",
            {"type": "message_start", "message": {"id": "m", "content": [], "usage": {"input_tokens": 1}}},
        ),
        sse("ping", {"type": "ping"}),
        sse(
            "content_block_start",
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "tool_use", "id": "t", "name": "bash", "input": {}},
            },
        ),
        sse(
            "content_block_delta",
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "input_json_delta", "partial_json": '{"command":'},
            },
        ),
        sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
    ]
    message = anthropic.read_stream(events)
    assert message["stop_reason"] is None
    assert message["content"][0]["input"] == {}


def test_read_stream_ignores_malformed_block_indices():
    events = [
        sse(
            "content_block_start",
            {"type": "content_block_start", "index": None, "content_block": {"type": "text", "text": ""}},
        ),
        sse(
            "content_block_delta",
            {"type": "content_block_delta", "index": "bad", "delta": {"type": "text_delta", "text": "x"}},
        ),
        sse("content_block_stop", {"type": "content_block_stop", "index": {}}),
    ]
    message = anthropic.read_stream(events)
    assert message["content"] == [] and message["stop_reason"] is None


def test_read_stream_checks_cancel_on_unknown_events_and_raises_stream_errors():
    cancels = []
    events = [
        sse("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "unknown_delta"}}),
        sse("weird", {"type": "weird"}),
    ]
    anthropic.read_stream(events, check_cancel=lambda: cancels.append(True))
    assert cancels == [True, True]
    with pytest.raises(anthropic.StreamError) as got:
        anthropic.read_stream(
            [
                sse(
                    "error",
                    {
                        "type": "error",
                        "error": {"type": "overloaded_error", "message": "busy", "retry_after_ms": 1500},
                    },
                )
            ]
        )
    assert got.value.code == "overloaded_error" and got.value.retry_after == 1.5
    assert "overloaded_error" in got.value.body


def test_list_models_uses_the_configured_endpoint_and_maps_one_page():
    seen = []

    payload = [
        {"id": "claude-a", "display_name": "Claude A", "max_input_tokens": 200000},
        {"id": "claude-b", "display_name": "Claude B", "max_input_tokens": 1000000},
    ]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
            send_json(self, 200, {"data": payload})

    server, url = serve(Handler)
    try:
        models = anthropic.list_models("sk-ant-test", url + "/", timeout=2)
    finally:
        server.shutdown()
        server.server_close()
    assert models == [
        {"slug": "claude-a", "display_name": "Claude A", "context_window": 200000, "visibility": "list"},
        {"slug": "claude-b", "display_name": "Claude B", "context_window": 1000000, "visibility": "list"},
    ]
    assert seen[0][0] == "/v1/models?limit=1000"
    assert seen[0][1]["x-api-key"] == "sk-ant-test" and seen[0][1]["anthropic-version"] == "2023-06-01"

    payload.clear()
    server, url = serve(Handler)
    try:
        assert anthropic.list_models("sk-ant-test", url, timeout=2) == []
    finally:
        server.shutdown()
        server.server_close()
