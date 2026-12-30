"""Context window: from the model list (cached) or the built-in table, in the status line and bar; overflow."""

import json
from http.server import BaseHTTPRequestHandler

import pytest
from fakes import (
    FakeAuth,
    FakeResponses,
    call,
    developer_texts,
    load_runtime,
    make_session,
    read_json,
    say,
    send_json,
    transcript,
)
from test_runtime import serve

from fhl import config as fhl_config
from fhl import session, ui


def test_the_model_sees_the_window_in_its_status_line(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="true")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url, context_window=500000)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    status = next(t for t in developer_texts(transcript(h)) if "[harness] turn 1" in t)
    assert "context 1,000 / 500,000 tokens" in status


def test_benchmark_sessions_without_a_window_keep_the_old_status_line(tmp_path):
    srv = FakeResponses([[call("bash", 1, command="true")], [say("ok")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    status = next(t for t in developer_texts(transcript(h)) if "[harness] turn 1" in t)
    assert "context 1,000 tokens |" in status


def test_new_sessions_take_the_window_from_the_cache_then_the_table(tmp_path, monkeypatch):
    d = session.create(tmp_path, interactive=True, overrides={"model": "gpt-6-astra"})
    assert json.loads((d / "session_config.json").read_text())["context_window"] == 272000
    fake = FakeAuth()
    try:
        fhl_config.refresh_models("t", fake.url + "/v1")  # the fake lists gpt-6.1-sol without a window
    finally:
        fake.close()
    cache = json.loads((session.auth.cache_home() / "models.json").read_text())
    from urllib.parse import urlsplit

    service = f"127.0.0.1:{urlsplit(fake.url).port}"
    entry = cache["services"][service]["models"]["gpt-6.1-sol"]
    assert "gpt-6.1-sol" in cache["services"][service]["models"] and cache["fetched"] > 0
    entry["context_window"] = 123456
    (session.auth.cache_home() / "models.json").write_text(json.dumps(cache))
    d2 = session.create(tmp_path, interactive=True, overrides={"model": "gpt-6.1-sol", "api_base": fake.url + "/v1"})
    assert json.loads((d2 / "session_config.json").read_text())["context_window"] == 123456
    assert fhl_config.context_window("unknown-model") is None


def test_an_overflow_ends_the_turn_as_context_full(tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            send_json(
                self,
                400,
                {
                    "error": {
                        "code": "context_length_exceeded",
                        "type": "invalid_request_error",
                        "message": "Your input exceeds the context window of this model.",
                    }
                },
            )

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, context_window=272000)
        agent = load_runtime(h).Agent(h)
        agent.start()
        status, summary = agent.submit("hello")
    finally:
        server.shutdown()
        server.server_close()
    assert status == "context_full" and "272,000" in summary


FM_OVERFLOW = {
    "error": {
        "message": "The session's transcript exceeded the model's context size.",
        "type": "server_error",
        "code": "500",
    }
}


@pytest.mark.parametrize("stream", [True, False])
def test_apple_fm_overflow_is_context_full_and_not_retried(tmp_path, stream):
    # `fm serve` reports overflow as a server error: in-stream after HTTP 200, or HTTP 500 without streaming.
    # Each retry would resend the whole conversation against Apple's daily PCC quota.
    posts = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            posts.append(read_json(self))
            if not stream:
                return send_json(self, 500, FM_OVERFLOW)
            data = (
                b'data: {"choices":[{"index":0,"delta":{"role":"assistant"}}]}\n\n'
                b"event: error\ndata: " + json.dumps(FM_OVERFLOW).encode() + b"\n\n"
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server, url = serve(Handler)
    try:
        h = make_session(
            tmp_path, url, api_format="openai-chat", model="pcc", auth="none", stream=stream, context_window=32768
        )
        agent = load_runtime(h).Agent(h)
        agent.start()
        status, summary = agent.submit("hello")
    finally:
        server.shutdown()
        server.server_close()
    assert status == "context_full" and "32,768" in summary
    assert len(posts) == 1


def test_status_bar_shows_used_over_window(tmp_path):
    h = make_session(tmp_path, "http://127.0.0.1:1", context_window=500000, model="gpt-6.1-sol")
    agent = load_runtime(h).Agent(h)
    agent.start()
    agent.meta["last_context_tokens"] = 450000
    assert "context 450.0K/500.0K (90%)" in ui.status_text(agent)


def test_every_current_claude_model_through_a_gateway_has_its_window():
    # a model without a window has no context meter, and the model is never told how full its context is
    for name in ("claude-sonnet-4-6", "claude-opus-4-7", "claude-opus-4-6", "claude-opus-4-8", "claude-haiku-5-5"):
        assert fhl_config.context_window(f"gw-anthropic-{name}") == 1000000, name
    assert fhl_config.context_window("gw-anthropic-claude-haiku-4-5") == 200000


def test_every_claude_or_gpt_model_with_a_window_has_a_price():
    # The two tables are kept by hand; a model in one and not the other showed no cost (sonnet-4-6 did)
    from fhl.runtime import agent

    missing = [m for m in fhl_config.CONTEXT_WINDOWS if m.startswith(("claude-", "gpt-")) and m not in agent.PRICING]
    assert not missing, missing


@pytest.mark.parametrize(
    "reason", ["context_window_exceeded", "context_length_exceeded", "model_context_window_exceeded"]
)
def test_context_stop_discards_partial_output_and_retains_user_input(tmp_path, reason):
    h = make_session(tmp_path, "http://127.0.0.1:1", max_turns=2)
    agent = load_runtime(h).Agent(h)
    agent.start()
    follow = agent.provider.user([{"type": "input_text", "text": "also this"}])
    agent.call_model = lambda: {
        "status": "incomplete",
        "incomplete_details": {"reason": reason},
        "output": [follow, say("unfinished")],
        "_steered": ["also this"],
    }
    assert agent.submit("first")[0] == "context_full"
    assert transcript(h) == [agent.provider.user([{"type": "input_text", "text": "first"}]), follow]


def test_context_stop_applies_input_transformations(tmp_path):
    h = make_session(tmp_path, "http://127.0.0.1:1", max_turns=1)
    agent = load_runtime(h).Agent(h)
    agent.start()
    seen = []
    agent.provider.prune_transformations = lambda items, transforms: seen.append(transforms)
    agent.call_model = lambda: {
        "status": "incomplete",
        "incomplete_details": {"reason": "context_length_exceeded"},
        "output": [say("unfinished")],
        "input_transformations": [{"type": "drop"}],
    }
    assert agent.submit("first")[0] == "context_full"
    assert seen == [[{"type": "drop"}]]
