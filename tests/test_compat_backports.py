import json
from types import SimpleNamespace
from typing import cast

import pytest
from fake_providers import _Server
from fakes import make_session, say, send_json, transcript

from fhl import ui
from fhl.runtime import agent, compaction, providers


def test_literal_image_history():
    obj = SimpleNamespace(expand_pastes=str, image_paths={1: "a b.png"}, images={1: None, 2: None})
    assert (
        ui.Interactive.for_history(cast(ui.Interactive, obj), "[Image #١] [Image #2] [Image #3]")
        == "'a b.png' [Image #3]"
    )


def test_large_literal_image_marker_survives_history():
    obj = SimpleNamespace(expand_pastes=str, image_paths={}, images={})
    literal = "[Image #" + "1" * 5000 + "]"
    assert ui.Interactive.for_history(cast(ui.Interactive, obj), literal) == literal


def test_overflow_wording():
    assert compaction.overflow(agent.ModelError(400, "prompt exceeds max length"))
    assert not compaction.overflow(agent.ModelError(429, "rate limit: prompt exceeds max length"))


def test_gateway_pricing_stays_on_service(tmp_path, monkeypatch):
    price = {"input": 1}
    (tmp_path / "models.json").write_text(
        json.dumps(
            {
                "schema": 2,
                "catalog": {
                    "services": {
                        "gateway.example": {"new-model": {"pricing": price}},
                        "other.example": {"new-model": {"pricing": {"input": 2}}},
                    }
                },
            }
        )
    )
    monkeypatch.setattr(agent._auth, "cache_home", lambda: tmp_path)
    assert (
        agent.cached_pricing(
            "my-gateway-new-model",
            api_base="https://gateway.example",
            accounts={"different-": "team", "my-gateway-": "team"},
        )
        == price
    )
    assert agent.cached_pricing("my-gateway-new-model", api_base="https://unknown.example") is None
    assert (
        agent.cached_pricing(
            "unrelated-new-model", api_base="https://gateway.example", accounts={"my-gateway-": "team"}
        )
        is None
    )


def test_stream_ignores_non_object_events():
    lines = [b"data: null\n", b"\n", b'data: {"type":"response.completed","response":{"status":"completed"}}\n']
    assert providers.read_stream(lines)["status"] == "completed"


def test_malformed_usage_is_not_fatal():
    assert providers.Chat.usage({"prompt_tokens": "unknown", "prompt_tokens_details": []})["input_tokens"] is None
    assert providers.Anthropic.usage({"usage": {"output_tokens": "unknown"}})["output_tokens"] is None


def test_unreadable_response_is_retryable():
    with pytest.raises(providers.StreamInterrupted, match="unreadable Responses reply"):
        providers.read_stream([b'data: {"type":"response.completed","response":[]}\n'])


def test_chat_stream_ignores_non_object_events():
    lines = [
        b"data: null\n",
        b"\n",
        b'data: {"choices":[{"delta":{"content":"ok","tool_calls":[null]},"finish_reason":"stop"}]}\n',
    ]
    host = SimpleNamespace(_on_stream=lambda *args: None)
    reply = providers.Chat().read_stream(lines, host)
    assert providers.Chat().digest(reply)[2] == "ok"


def test_invalid_usage_cannot_bypass_cost_cap(tmp_path):
    runtime = agent.Agent(tmp_path / "session")
    runtime.cfg.update(pricing_per_token={"input": 0.000001, "output": 0.000001}, max_cost_usd=0.01)
    runtime.account({"usage": {"input_tokens": "unavailable", "output_tokens": 5}})
    assert "unknown" in (runtime._budget_stop() or "")


@pytest.mark.parametrize(
    "status,body",
    [
        (
            429,
            '{"error":{"code":"rate_limit_exceeded","message":"Requested input exceeds maximum allowed input length per minute"}}',
        ),
        (400, "range of input length should be 5 to 50; input is too short"),
        (413, "image exceeds maximum allowed input length: 10 MB"),
    ],
)
def test_non_overflows_do_not_compact(status, body):
    assert not compaction.overflow(agent.ModelError(status, body))


def test_malformed_nested_stream_events_do_not_hide_valid_reply():
    responses = [
        b'data: {"type":"response.output_item.done","output_index":null,"item":{}}\n',
        b"\n",
        b'data: {"type":"response.completed","response":{"status":"completed"}}\n',
    ]
    assert providers.read_stream(responses)["status"] == "completed"
    chat = [
        b'data: {"choices":[null]}\n',
        b"\n",
        b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n',
    ]
    host = SimpleNamespace(_on_stream=lambda *args: None)
    assert providers.Chat().digest(providers.Chat().read_stream(chat, host))[2] == "ok"


def test_trustworthy_reported_cost_with_invalid_usage(tmp_path):
    runtime = agent.Agent(tmp_path / "session")
    runtime.cfg.update(pricing_per_token={"input": 0.000001, "output": 0.000001}, max_cost_usd=0.01)
    runtime.account({"usage": {"input_tokens": "unavailable", "output_tokens": 5, "cost_usd": 0.03}})
    assert runtime.meta["cost_known"] and runtime.meta["cost_usd"] == 0.03
    assert runtime._budget_stop() == "max_cost_usd=0.01 reached"


def test_responses_string_error_uses_stream_failure():
    with pytest.raises(providers.StreamFailure, match="busy"):
        providers.read_stream([b'data: {"type":"error","error":"busy"}\n'])


def test_paid_reply_with_malformed_usage_is_kept_but_next_request_is_blocked(tmp_path):
    def respond(handler, index, body):
        send_json(
            handler,
            200,
            {
                "status": "completed",
                "output": [say("A useful reply")],
                "usage": {"input_tokens": "unavailable", "output_tokens": "5"},
            },
        )

    server = _Server(respond)
    try:
        h = make_session(tmp_path, server.url, stream=False, max_cost_usd=0.01)
        runtime = agent.Agent(h)
        runtime.start()
        assert runtime.run_turn(interactive=True)[0] == "replied"
        assert "A useful reply" in json.dumps(transcript(h))
        assert runtime.meta["output_tokens"] == 5
        status, reason = runtime.run_turn(interactive=True)
        assert status == "stopped_max_cost" and "unknown" in reason
        assert len(server.requests) == 1
    finally:
        server.close()
