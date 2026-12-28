"""Provider HTTP headers on the wire."""

import gzip
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version as package_version
from typing import Any

import pytest
from fake_providers import FakeChat, _Server
from fakes import FakeResponses, make_session, meta, say, send_json

from fhl import cli, session
from fhl.runtime import agent as runtime
from fhl.runtime import auth, providers


@pytest.mark.parametrize("provider", ["openai-chat", "openai-responses"])
@pytest.mark.parametrize("stream", [False, True], ids=["json", "sse"])
def test_provider_http_user_agent_passes_gateway_check(tmp_path, monkeypatch, provider, stream):
    if provider == "openai-chat":
        entry = {"content": "ok"}
        srv = FakeChat([entry if stream else ("json", entry)])
    else:
        srv = FakeResponses([[say("ok")]])
    handler_class: Any = srv.httpd.RequestHandlerClass
    original_post = handler_class.do_POST

    def check_user_agent(handler):
        # Simulate the reported gateway rule without contacting Cloudflare or a real model API.
        if handler.headers.get("User-Agent", "").startswith("Python-urllib/"):
            handler.rfile.read(int(handler.headers.get("Content-Length") or 0))
            handler.send_response(403)
            handler.end_headers()
            handler.wfile.write(b"error code: 1010")
        else:
            original_post(handler)

    monkeypatch.setattr(handler_class, "do_POST", check_user_agent)
    try:
        h = make_session(tmp_path, srv.url + "/v1", api_format=provider, stream=stream)
        assert runtime.Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "ok"
    assert len(srv.headers) == 1
    headers = {k.lower(): v for k, v in srv.headers[0].items()}
    assert headers["user-agent"] == f"fhl/{package_version('fhl')}"
    assert headers["content-type"] == "application/json"
    path = "/chat/completions" if provider == "openai-chat" else "/responses"
    assert srv.paths == ["/v1" + path]


@pytest.mark.parametrize("header_name", [None, "User-Agent", "user-agent", "USER-AGENT", "uSeR-aGeNt"])
def test_post_user_agent_preserves_explicit_headers_and_uses_running_version(tmp_path, header_name):
    received = []

    def respond(handler, index, body):
        received.append(handler.headers.get_all("User-Agent"))
        send_json(handler, 200, {"ok": True})

    srv = _Server(respond)
    headers = {"Content-Type": "application/json", "X-Test-Header": "unchanged"}
    expected = f"fhl/{runtime.VERSION}"
    if header_name:
        headers[header_name] = expected = "custom-client/1.0"
    original_headers = dict(headers)
    agent = runtime.Agent(tmp_path / "session")
    # Resuming a session from an older release must not misidentify the running client.
    agent.meta["version"] = "0.0.0"
    body = {"model": "fake", "stream": False}
    try:
        assert providers._post(agent, srv.url, headers, body, None) == {"ok": True}
    finally:
        srv.close()
    assert received == [[expected]]
    assert headers == original_headers
    assert srv.headers[0]["x-test-header"] == "unchanged"
    assert srv.headers[0]["content-type"] == "application/json"
    assert srv.requests == [body]


def test_post_user_agent_does_not_hide_unrelated_forbidden_errors(tmp_path):
    def respond(handler, index, body):
        send_json(handler, 403, {"error": {"message": "permission denied"}})

    srv = _Server(respond)
    try:
        with pytest.raises(providers.HTTPStatusError) as error:
            providers._post(runtime.Agent(tmp_path / "session"), srv.url, {}, {}, None)
    finally:
        srv.close()
    assert error.value.status == 403 and "permission denied" in error.value.body
    assert len(srv.requests) == 1
    assert srv.headers[0]["user-agent"] == f"fhl/{package_version('fhl')}"


@pytest.mark.parametrize("effort", ["none", "low"])
def test_mistral_hosted_deepseek_passes_strict_schema_and_tool_round_trip(tmp_path, monkeypatch, effort):
    def strict_reply(body):
        if "thinking" in body:
            return ("error", 422, {"detail": [{"type": "extra_forbidden", "loc": ["body", "thinking"]}]})
        assert body["reasoning_effort"] == effort
        return {"tool_calls": [("bash", {"command": "echo fhl-check"})]}

    srv = FakeChat([strict_reply, {"content": "ok"}])
    post = providers._post

    def local_post(agent, url, *args, **kwargs):
        assert url == "https://api.mistral.ai/v1/chat/completions"
        return post(agent, srv.url + "/v1/chat/completions", *args, **kwargs)

    monkeypatch.setattr(providers, "_post", local_post)
    try:
        h = make_session(
            tmp_path,
            "https://api.mistral.ai/v1",
            api_format="openai-chat",
            model="deepseek-v4-1-flash-1017",
            reasoning_effort=effort,
        )
        assert runtime.Agent(h).run() == 0
    finally:
        srv.close()
    assert meta(h)["finish_summary"] == "ok"
    assert len(srv.requests) == 2
    assert all("thinking" not in request and request["reasoning_effort"] == effort for request in srv.requests)
    messages = srv.requests[1]["messages"]
    tool = next(m for m in messages if m["role"] == "tool")
    call = next(m for m in messages if m.get("tool_calls"))["tool_calls"][0]
    assert tool["tool_call_id"] == call["id"] and "fhl-check" in tool["content"]


@pytest.fixture
def gateway():
    """Refuses urllib's own User-Agent the way the reported gateway does (403, error 1010); answers the rest."""
    seen: list[tuple[str, str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def answer(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            agent = self.headers.get("User-Agent", "")
            seen.append((self.command, self.path, agent))
            refused = agent.startswith("Python-urllib/")
            body = b"error code: 1010" if refused else b'{"data": [{"id": "m1"}]}'
            self.send_response(403 if refused else 200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = answer

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}", seen
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_model_list_and_sign_in_requests_pass_the_gateway_check(gateway):
    url, seen = gateway
    assert auth.get_json(f"{url}/v1/models", "key") == {"data": [{"id": "m1"}]}
    assert auth.post_form(f"{url}/oauth/token", {"grant_type": "refresh_token"}) == {"data": [{"id": "m1"}]}
    assert seen == [
        ("GET", "/v1/models", f"fhl/{package_version('fhl')}"),
        ("POST", "/oauth/token", f"fhl/{package_version('fhl')}"),
    ]


def test_reasoning_check_sends_the_user_agent(tmp_path):
    srv = FakeResponses([[say("17:45")], [say("17:45")]])
    try:
        cli.reasoning_round_trip("key", "m", srv.url + "/v1")
    finally:
        srv.close()
    agents = [{k.lower(): v for k, v in h.items()}.get("user-agent") for h in srv.headers]
    assert agents == [f"fhl/{package_version('fhl')}"] * 2


@pytest.fixture
def post_capture():
    records: list[tuple[dict[str, str], bytes]] = []
    mode: dict[str, Any] = {"sse": False, "reject": None, "reject_all": False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            records.append(({k.lower(): v for k, v in self.headers.items()}, raw))
            reject = mode["reject"]
            if reject and (mode["reject_all"] or self.headers.get("Content-Encoding") == "gzip"):
                send_json(self, *reject)
                return
            if mode["sse"]:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b"data: hello\n\n")
            else:
                send_json(self, 200, {"ok": True})

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}", records, mode
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_post_gzips_large_json_body(tmp_path, post_capture):
    url, records, _ = post_capture
    agent = runtime.Agent(tmp_path / "session")
    body = {"model": "fake", "text": "x" * 8192}
    headers = {"Content-Type": "application/json", "X-Test-Header": "unchanged"}
    original = dict(headers)
    plain = json.dumps(body).encode()

    assert providers._post(agent, url, headers, body, None) == {"ok": True}

    ((seen_headers, raw),) = records
    assert headers == original
    assert seen_headers["content-encoding"] == "gzip"
    assert raw[:2] == b"\x1f\x8b"
    assert gzip.decompress(raw) == plain
    assert len(raw) < len(plain)
    assert seen_headers["content-type"] == "application/json"
    assert seen_headers["user-agent"] == f"fhl/{package_version('fhl')}"
    assert agent._request_gzip_ok is True


@pytest.mark.parametrize(
    ("size", "compressed"),
    [(providers.REQUEST_GZIP_MIN_BYTES - 1, False), (providers.REQUEST_GZIP_MIN_BYTES, True)],
)
def test_post_gzips_only_from_the_size_threshold(tmp_path, post_capture, size, compressed):
    url, records, _ = post_capture
    agent = runtime.Agent(tmp_path / "session")
    body = {"data": "x" * (size - len(json.dumps({"data": "x"}).encode()) + 1)}
    plain = json.dumps(body).encode()
    assert len(plain) == size

    assert providers._post(agent, url, {"Content-Type": "application/json"}, body, None) == {"ok": True}

    ((seen_headers, raw),) = records
    if compressed:
        assert seen_headers["content-encoding"] == "gzip"
        assert gzip.decompress(raw) == plain
    else:
        assert "content-encoding" not in seen_headers
        assert raw == plain


def test_post_leaves_body_plain_when_request_gzip_is_off(tmp_path, post_capture):
    url, records, _ = post_capture
    agent = runtime.Agent(tmp_path / "session")
    agent._request_gzip_off = True
    body = {"model": "fake", "text": "x" * 8192}

    assert providers._post(agent, url, {"Content-Type": "application/json"}, body, None) == {"ok": True}

    ((seen_headers, raw),) = records
    assert "content-encoding" not in seen_headers
    assert raw == json.dumps(body).encode()


def test_post_gzips_large_streaming_request_and_reads_sse(tmp_path, post_capture):
    url, records, mode = post_capture
    mode["sse"] = True
    agent = runtime.Agent(tmp_path / "session")
    body = {"model": "fake", "text": "x" * 8192, "stream": True}

    out = providers._post(agent, url, {"Content-Type": "application/json"}, body, lambda lines: b"".join(lines))

    ((seen_headers, raw),) = records
    assert seen_headers["content-encoding"] == "gzip"
    assert gzip.decompress(raw) == json.dumps(body).encode()
    assert b"data: hello" in out


@pytest.mark.parametrize(
    ("status", "payload"),
    [
        (415, {"error": {"message": "Unsupported Media Type"}}),
        (422, {"error": {"message": "schema error"}}),
        (400, {"error": {"message": "Unsupported Content-Encoding: gzip"}}),
        (400, {"error": {"message": "request body malformed"}}),
    ],
)
def test_post_retries_plain_when_gzip_is_rejected(tmp_path, post_capture, status, payload):
    url, records, mode = post_capture
    mode["reject"] = (status, payload)
    agent = runtime.Agent(tmp_path / "session")
    body = {"model": "fake", "text": "x" * 8192}
    plain = json.dumps(body).encode()

    assert providers._post(agent, url, {"Content-Type": "application/json"}, body, None) == {"ok": True}

    assert len(records) == 2
    first_headers, first_raw = records[0]
    second_headers, second_raw = records[1]
    assert first_headers["content-encoding"] == "gzip"
    assert gzip.decompress(first_raw) == plain
    assert "content-encoding" not in second_headers
    assert second_raw == plain
    assert agent._request_gzip_off is True
    assert agent._request_gzip_ok is False
    assert agent.meta["request_gzip_off"] is True

    assert providers._post(agent, url, {"Content-Type": "application/json"}, body, None) == {"ok": True}
    assert len(records) == 3
    assert "content-encoding" not in records[2][0]
    assert records[2][1] == plain


def test_post_does_not_retry_gzip_rejection_more_than_once(tmp_path, post_capture):
    url, records, mode = post_capture
    mode["reject"] = (415, {"error": {"message": "Unsupported Media Type"}})
    mode["reject_all"] = True
    agent = runtime.Agent(tmp_path / "session")
    body = {"model": "fake", "text": "x" * 8192}

    with pytest.raises(providers.HTTPStatusError) as error:
        providers._post(agent, url, {"Content-Type": "application/json"}, body, None)

    assert error.value.status == 415
    assert len(records) == 2
    assert not getattr(agent, "_request_gzip_off", False)


def test_post_does_not_disable_gzip_on_an_unrelated_400(tmp_path, post_capture):
    url, records, mode = post_capture
    mode["reject"] = (400, {"error": {"message": "model not found"}})
    mode["reject_all"] = True
    agent = runtime.Agent(tmp_path / "session")
    body = {"model": "fake", "text": "x" * 8192}

    with pytest.raises(providers.HTTPStatusError) as error:
        providers._post(agent, url, {"Content-Type": "application/json"}, body, None)

    assert error.value.status == 400
    assert len(records) == 2
    assert not getattr(agent, "_request_gzip_off", False)


def test_post_does_not_retry_plain_after_gzip_was_accepted(tmp_path, post_capture):
    url, records, mode = post_capture
    agent = runtime.Agent(tmp_path / "session")
    body = {"model": "fake", "text": "x" * 8192}

    assert providers._post(agent, url, {"Content-Type": "application/json"}, body, None) == {"ok": True}
    assert len(records) == 1 and agent._request_gzip_ok is True

    mode["reject"] = (400, {"error": {"message": "request body malformed"}})
    mode["reject_all"] = True
    with pytest.raises(providers.HTTPStatusError) as error:
        providers._post(agent, url, {"Content-Type": "application/json"}, body, None)

    assert error.value.status == 400
    assert len(records) == 2
    assert not getattr(agent, "_request_gzip_off", False)


def test_post_does_not_retry_plain_for_a_stream_options_400(tmp_path, post_capture):
    url, records, mode = post_capture
    mode["reject"] = (400, {"error": {"message": "stream_options is not supported"}})
    agent = runtime.Agent(tmp_path / "session")
    body = {"model": "fake", "text": "x" * 8192, "stream_options": {"include_usage": True}}

    with pytest.raises(providers.HTTPStatusError) as error:
        providers._post(agent, url, {"Content-Type": "application/json"}, body, None)

    assert error.value.status == 400
    assert len(records) == 1
    assert not getattr(agent, "_request_gzip_off", False)


def test_post_falls_back_to_plain_for_a_streaming_request_with_a_tracker(tmp_path, post_capture):
    url, records, mode = post_capture
    mode["sse"] = True
    mode["reject"] = (415, {"error": {"message": "Unsupported Media Type"}})
    agent = runtime.Agent(tmp_path / "session")
    tracker = providers._SocketTracker(agent)
    body = {"model": "fake", "text": "x" * 8192, "stream": True}

    out = providers._post(
        agent, url, {"Content-Type": "application/json"}, body, lambda lines: b"".join(lines), tracker=tracker
    )

    assert len(records) == 2
    assert records[0][0]["content-encoding"] == "gzip"
    assert "content-encoding" not in records[1][0]
    assert records[1][1] == json.dumps(body).encode()
    assert b"data: hello" in out
    assert agent._request_gzip_off is True
    assert tracker._socks


def test_request_gzip_off_survives_resume_and_resets_on_api_switch(tmp_path, post_capture):
    url, records, mode = post_capture
    mode["reject"] = (415, {"error": {"message": "Unsupported Media Type"}})
    h = session.create(tmp_path / "session", interactive=True, overrides={"api_format": providers.CHAT})
    agent = runtime.Agent(h)
    agent.start()
    body = {"model": "fake", "text": "x" * 8192}
    assert providers._post(agent, url, {"Content-Type": "application/json"}, body, None) == {"ok": True}
    assert len(records) == 2
    assert agent._request_gzip_off is True
    assert agent.meta["request_gzip_off"] is True

    resumed = runtime.Agent(h)
    assert resumed.load_state() is True
    assert resumed._request_gzip_off is True

    resumed.switch_api("demo", providers.RESPONSES)
    assert resumed._request_gzip_off is False
    assert "request_gzip_off" not in resumed.meta
    after_switch = runtime.Agent(h)
    assert after_switch.load_state() is True
    assert after_switch._request_gzip_off is False


def test_post_fallback_succeeds_when_saving_meta_fails(tmp_path, post_capture, monkeypatch):
    url, records, mode = post_capture
    mode["reject"] = (415, {"error": {"message": "Unsupported Media Type"}})
    agent = runtime.Agent(tmp_path / "session")
    monkeypatch.setattr(agent, "save_meta", lambda: (_ for _ in ()).throw(OSError("disk full")))
    body = {"model": "fake", "text": "x" * 8192}

    assert providers._post(agent, url, {"Content-Type": "application/json"}, body, None) == {"ok": True}
    assert agent._request_gzip_off is True
    assert agent.meta["request_gzip_off"] is True
    assert len(records) == 2


@pytest.mark.parametrize(
    ("status", "body", "confirmed", "expected"),
    [
        (415, "anything", False, True),
        (415, "anything", True, True),
        (400, "model not found", False, True),
        (422, "schema error", False, True),
        (400, "stream_options is not supported", False, False),
        (400, "model not found", True, False),
        (422, "schema error", True, False),
        (500, "gzip", False, False),
    ],
)
def test_gzip_fallback_needed(status, body, confirmed, expected):
    exc = providers.HTTPStatusError(status, body)
    assert providers._gzip_fallback_needed(exc, confirmed=confirmed) is expected


def test_request_gzip_ok_resets_on_api_switch(tmp_path, post_capture):
    url, _, _ = post_capture
    h = session.create(tmp_path / "session", interactive=True, overrides={"api_format": providers.CHAT})
    agent = runtime.Agent(h)
    agent.start()
    body = {"model": "fake", "text": "x" * 8192}

    assert providers._post(agent, url, {"Content-Type": "application/json"}, body, None) == {"ok": True}
    assert agent._request_gzip_ok is True

    agent.switch_api("demo", providers.RESPONSES)
    assert agent._request_gzip_ok is False
    assert agent._request_gzip_off is False


def test_confirmed_gzip_still_falls_back_on_415(tmp_path, post_capture):
    url, records, mode = post_capture
    agent = runtime.Agent(tmp_path / "session")
    body = {"model": "fake", "text": "x" * 8192}

    assert providers._post(agent, url, {"Content-Type": "application/json"}, body, None) == {"ok": True}
    assert agent._request_gzip_ok is True

    mode["reject"] = (415, {"error": {"message": "Unsupported Media Type"}})
    assert providers._post(agent, url, {"Content-Type": "application/json"}, body, None) == {"ok": True}
    assert len(records) == 3
    assert records[1][0]["content-encoding"] == "gzip"
    assert "content-encoding" not in records[2][0]
    assert agent._request_gzip_off is True
