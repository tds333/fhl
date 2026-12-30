"""API connections are kept alive and reused between calls."""

import http.client
import json
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fakes import send_json

from fhl.runtime import auth, providers


def close_idle() -> None:
    try:
        from fhl.runtime import connpool
    except ImportError:
        return
    connpool.close_idle()


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.connections = 0
        self.paths: list[str] = []
        self.url = ""
        self.closed = threading.Event()
        self.hung_up = threading.Event()
        super().__init__(*args, **kwargs)

    def get_request(self) -> Any:
        request, client = super().get_request()
        self.connections += 1
        return request, client

    def shutdown_request(self, request: Any) -> None:
        super().shutdown_request(request)
        self.closed.set()


@pytest.fixture
def api():
    srv: Any = None

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            srv.paths.append(self.path)
            if self.path == "/chunked":
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                self.wfile.write(b"5\r\nhello\r\n0\r\n\r\n")
                self.wfile.flush()
                return
            if self.path == "/badchunk":
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                self.wfile.write(b"zz\r\nhello\r\n0\r\n\r\n")
                self.wfile.flush()
                return
            if self.path == "/close":
                data = json.dumps({"path": self.path}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)
                self.close_connection = True
                return
            send_json(self, 200, {"path": self.path})
            if self.path == "/drop":
                self.close_connection = True

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            srv.paths.append(self.path)
            if self.path == "/bad":
                send_json(self, 400, {"error": "bad"})
                return
            if self.path == "/events":
                body = (
                    b'data: {"type":"response.completed","response":{"id":"r","status":"completed","output":[]}}\n\n'
                    b"data: trailing\n\n"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
                return
            if self.path == "/trailing":
                body = b'data: {"type":"response.completed","response":{"id":"r","status":"completed","output":[]}}\n\n'
                tail = b": ping\n\n"
                total = len(body) + len(tail) * 40
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(total))
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
                try:
                    for _ in range(40):
                        self.wfile.write(tail)
                        self.wfile.flush()
                        time.sleep(0.02)
                except OSError:
                    pass
                return
            if self.path == "/stream":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(1_000_000))
                self.end_headers()
                try:
                    while True:
                        self.wfile.write(b"data: tick\n\n")
                        self.wfile.flush()
                        time.sleep(0.02)
                except OSError:
                    srv.hung_up.set()
                return
            send_json(self, 200, {"len": len(body)})

    srv = _Server(("127.0.0.1", 0), Handler)
    srv.url = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        yield srv
    finally:
        close_idle()
        srv.shutdown()
        srv.server_close()


def test_get_json_reuses_connection(api):
    assert auth.get_json(api.url + "/one", timeout=2) == {"path": "/one"}
    assert auth.get_json(api.url + "/two", timeout=2) == {"path": "/two"}
    assert api.connections == 1


def test_pool_keeps_idle_connection_between_turns_past_two_minutes(api, monkeypatch):
    from fhl.runtime import connpool

    clock = [1000.0]
    monkeypatch.setattr(connpool, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    assert auth.get_json(api.url + "/one", timeout=2) == {"path": "/one"}
    clock[0] += 200  # longer than the old 120 s idle lifetime, still within the new one
    assert auth.get_json(api.url + "/two", timeout=2) == {"path": "/two"}
    assert api.connections == 1
    clock[0] += 301
    assert auth.get_json(api.url + "/three", timeout=2) == {"path": "/three"}
    assert api.connections == 2


def test_reused_connection_accepts_urllibs_default_timeout(api):
    opener = auth.api_opener()
    for path in ("/one", "/two"):
        with opener.open(urllib.request.Request(api.url + path)) as resp:
            assert json.loads(resp.read())["path"] == path
    assert api.connections == 1


def test_post_reuses_connection(api):
    agent = SimpleNamespace(cfg={}, user_agent="fhl")
    headers = {"Content-Type": "application/json"}
    assert providers._post(agent, api.url + "/echo", headers, {"a": 1}, None) == {"len": 8}
    assert providers._post(agent, api.url + "/echo", headers, {"b": 22}, None) == {"len": 9}
    assert api.connections == 1


def test_post_error_then_success_reuses_connection(api):
    agent = SimpleNamespace(cfg={}, user_agent="fhl")
    with pytest.raises(providers.HTTPStatusError):
        providers._post(agent, api.url + "/bad", {}, {}, None)
    assert providers._post(agent, api.url + "/echo", {}, {}, None) == {"len": 2}
    assert api.connections == 1


def test_connection_close_header_is_honoured(api):
    assert auth.get_json(api.url + "/close", timeout=2) == {"path": "/close"}
    assert auth.get_json(api.url + "/close", timeout=2) == {"path": "/close"}
    assert api.connections == 2


def test_partial_response_is_not_pooled(api):
    with auth.api_opener().open(api.url + "/one", timeout=2) as resp:
        assert resp.read(1) == b"{"
    assert auth.get_json(api.url + "/two", timeout=2) == {"path": "/two"}
    assert api.connections == 2


def test_server_closing_idle_connection_is_replaced(api):
    assert auth.get_json(api.url + "/drop", timeout=2) == {"path": "/drop"}
    assert api.closed.wait(2)
    assert auth.get_json(api.url + "/two", timeout=2) == {"path": "/two"}
    assert api.connections == 2


def test_chunked_response_reuses_connection(api):
    with auth.api_opener().open(api.url + "/chunked", timeout=2) as resp:
        assert resp.read() == b"hello"
    assert auth.get_json(api.url + "/one", timeout=2) == {"path": "/one"}
    assert api.connections == 1


def test_abort_cuts_reused_connection(api):
    assert auth.get_json(api.url + "/one", timeout=2) == {"path": "/one"}
    agent: Any = SimpleNamespace(cfg={"stream_idle_timeout_ms": 5000}, user_agent="fhl", _cancel=threading.Event())
    agent._set_abort = lambda fn: setattr(agent, "_abort", fn)

    def read_stream(lines: Any) -> dict[str, bool]:
        try:
            for i, _line in enumerate(lines):
                if i == 0:
                    agent._abort()
                if i >= 50:
                    return {"cut": False}
            return {"cut": True}
        except OSError:
            return {"cut": True}

    result = providers._post(
        agent, api.url + "/stream", {"Content-Type": "application/json"}, {"stream": True}, read_stream
    )
    assert result == {"cut": True}
    assert api.hung_up.wait(2)
    assert api.connections == 1


def test_finished_sse_stream_reuses_connection(api):
    agent = SimpleNamespace(cfg={}, user_agent="fhl")
    headers = {"Content-Type": "application/json"}

    def read_stream(lines):
        for _event, data in providers.iter_sse(lines):
            if '"response.completed"' in data:
                return {"done": True}
        return {"done": False}

    assert providers._post(agent, api.url + "/events", headers, {"stream": True}, read_stream) == {"done": True}
    assert providers._post(agent, api.url + "/events", headers, {"stream": True}, read_stream) == {"done": True}
    assert api.connections == 1


def test_malformed_chunked_response_is_not_pooled(api):
    with (
        pytest.raises((http.client.HTTPException, ValueError)),
        auth.api_opener().open(api.url + "/badchunk", timeout=2) as resp,
    ):
        resp.read()
    assert auth.get_json(api.url + "/two", timeout=2) == {"path": "/two"}
    assert api.connections == 2


def test_trailing_stream_data_does_not_block_or_pool(api):
    agent = SimpleNamespace(cfg={"stream_idle_timeout_ms": 5000}, user_agent="fhl")

    def read_stream(lines):
        for _event, data in providers.iter_sse(lines):
            if '"response.completed"' in data:
                return {"done": True}
        return {"done": False}

    start = time.monotonic()
    result = providers._post(
        agent, api.url + "/trailing", {"Content-Type": "application/json"}, {"stream": True}, read_stream
    )
    assert result == {"done": True}
    assert time.monotonic() - start < 0.5
    assert auth.get_json(api.url + "/two", timeout=2) == {"path": "/two"}
    assert api.connections == 2


def test_stale_pooled_connection_is_retried_fresh(api, monkeypatch):
    from fhl.runtime import connpool

    monkeypatch.setattr(connpool, "_usable", lambda conn: True)
    assert auth.get_json(api.url + "/drop", timeout=2) == {"path": "/drop"}
    assert api.closed.wait(2)
    assert auth.get_json(api.url + "/two", timeout=2) == {"path": "/two"}
    assert api.connections == 2


def test_a_new_connection_is_tracked_once(monkeypatch):
    from fhl.runtime import connpool

    seen = []

    def track(sock):
        seen.append(sock)
        return sock

    raw = SimpleNamespace(setsockopt=lambda *args: None)
    monkeypatch.setattr(connpool, "connect_tcp", lambda *args, **kwargs: raw)
    conn = connpool._PooledHTTPConnection("example.test", timeout=1, track=track, check_cancel=None)
    conn.connect()
    assert seen == [raw]

    wrapped = object()

    class Context:
        def wrap_socket(self, sock, server_hostname=None):
            assert sock is raw
            return wrapped

    seen.clear()
    sec = connpool._PooledHTTPSConnection("example.test", timeout=1, track=track, check_cancel=None, context=Context())
    sec.connect()
    assert seen == [wrapped] and sec.sock is wrapped

    tunneled = connpool._PooledHTTPConnection("example.test", timeout=1, track=track, check_cancel=None)
    tunneled.set_tunnel("proxy.test")
    monkeypatch.setattr(tunneled, "_tunnel", lambda: None)
    seen.clear()
    tunneled.connect()
    assert seen == [raw]  # the tunnel's raw socket, once


def test_reused_connection_failure_before_request_is_closed(api):
    assert auth.get_json(api.url + "/one", timeout=2) == {"path": "/one"}

    def stop(sock):
        raise OSError("cancelled")

    with pytest.raises(urllib.error.URLError):
        auth.api_opener(track=stop).open(api.url + "/two", timeout=2)
    assert api.closed.wait(2)
    assert auth.get_json(api.url + "/two", timeout=2) == {"path": "/two"}
    assert api.connections == 2


class _ConnectProxy:
    """A tiny HTTP CONNECT proxy that relays every tunnel to one local target."""

    def __init__(self, target: tuple[str, int]) -> None:
        self.target = (target[0], int(target[1]))
        self.connections = 0
        self.connects: list[str] = []
        self._listener = socket.socket()
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(8)
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client: socket.socket) -> None:
        buf = b""
        try:
            while b"\r\n\r\n" not in buf:
                chunk = client.recv(4096)
                if not chunk:
                    client.close()
                    return
                buf += chunk
            head, _, rest = buf.partition(b"\r\n\r\n")
            self.connects.append(head.decode("latin-1"))
            upstream = socket.create_connection(self.target)
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if rest:
                upstream.sendall(rest)
        except OSError:
            client.close()
            return

        def pump(src: socket.socket, dst: socket.socket) -> None:
            try:
                while data := src.recv(65536):
                    dst.sendall(data)
            except OSError:
                pass
            finally:
                try:
                    dst.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

        threading.Thread(target=pump, args=(client, upstream), daemon=True).start()
        pump(upstream, client)

    def close(self) -> None:
        self._listener.close()


class _PassTLS:
    post_handshake_auth = None

    def set_alpn_protocols(self, protocols: Any) -> None:
        pass

    def wrap_socket(self, sock: Any, server_hostname: Any = None) -> Any:
        return sock


def _passthrough_tls(monkeypatch: Any) -> None:
    monkeypatch.setattr(ssl, "_create_default_https_context", lambda: _PassTLS())


def _proxy_env(monkeypatch: Any, url: str) -> None:
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("no_proxy", "")
    monkeypatch.setenv("HTTPS_PROXY", url)
    monkeypatch.setenv("https_proxy", url)


def test_https_proxy_tunnel_is_reused(api, monkeypatch):
    proxy = _ConnectProxy(api.server_address)
    try:
        _proxy_env(monkeypatch, f"http://127.0.0.1:{proxy.port}")
        _passthrough_tls(monkeypatch)
        assert auth.get_json("https://api.example.test/one", timeout=2) == {"path": "/one"}
        assert auth.get_json("https://api.example.test/two", timeout=2) == {"path": "/two"}
        assert proxy.connections == 1 and len(proxy.connects) == 1
    finally:
        proxy.close()
    assert api.connections == 1 and api.paths == ["/one", "/two"]


def test_tunnel_is_not_reused_across_targets_or_credentials(api, monkeypatch):
    proxy = _ConnectProxy(api.server_address)
    try:
        _proxy_env(monkeypatch, f"http://user1:pw@127.0.0.1:{proxy.port}")
        _passthrough_tls(monkeypatch)
        assert auth.get_json("https://api.example.test/one", timeout=2) == {"path": "/one"}
        assert auth.get_json("https://other.example.test/two", timeout=2) == {"path": "/two"}
        _proxy_env(monkeypatch, f"http://user2:pw@127.0.0.1:{proxy.port}")
        assert auth.get_json("https://api.example.test/three", timeout=2) == {"path": "/three"}
        assert proxy.connections == 3 and len(proxy.connects) == 3
        assert "dXNlcjE6cHc=" in proxy.connects[0]
        assert "dXNlcjI6cHc=" in proxy.connects[2]
    finally:
        proxy.close()


def test_tunnel_honours_connection_close(api, monkeypatch):
    proxy = _ConnectProxy(api.server_address)
    try:
        _proxy_env(monkeypatch, f"http://127.0.0.1:{proxy.port}")
        _passthrough_tls(monkeypatch)
        assert auth.get_json("https://api.example.test/close", timeout=2) == {"path": "/close"}
        assert auth.get_json("https://api.example.test/one", timeout=2) == {"path": "/one"}
        assert proxy.connections == 2 and len(proxy.connects) == 2
    finally:
        proxy.close()


def test_connpool_quiet_close_and_usable_failures(monkeypatch):
    from fhl.runtime import connpool

    closed = []

    class BadClose:
        def close(self):
            closed.append(1)
            raise OSError("close failed")

    connpool._close_quietly(BadClose())
    assert closed == [1]
    assert connpool._usable(SimpleNamespace(sock=None)) is False

    monkeypatch.setattr(connpool.select, "select", lambda *a: (_ for _ in ()).throw(OSError("bad fd")))
    assert connpool._usable(SimpleNamespace(sock=object())) is False

    key = ("test-expired",)
    stale = SimpleNamespace(close=lambda: None)
    connpool._idle[key] = [(connpool.time.monotonic(), stale)]
    monkeypatch.setattr(connpool, "_usable", lambda conn: False)
    assert connpool._take(key) is None
    assert key not in connpool._idle


def test_connpool_drain_handles_missing_sockets_timeouts_and_restore_failures(monkeypatch):
    from fhl.runtime import connpool

    response = SimpleNamespace(
        isclosed=lambda: False,
        will_close=False,
        _conn=SimpleNamespace(sock=None),
    )
    connpool.drain(response)

    class BadTimeout:
        def gettimeout(self):
            raise OSError("bad")

    response._conn.sock = BadTimeout()
    connpool.drain(response)

    class Sock:
        def __init__(self, fail_restore=False):
            self.fail_restore = fail_restore
            self.calls = 0

        def gettimeout(self):
            return 5

        def settimeout(self, value):
            self.calls += 1
            if self.fail_restore and self.calls > 1:
                raise OSError("gone")

    response._conn.sock = Sock()
    response.read1 = lambda n: b""
    connpool.drain(response)

    sock = Sock(fail_restore=True)
    response._conn.sock = sock
    response.read1 = lambda n: b"data"
    connpool.drain(response)

    now = iter([0.0, 10.0])
    monkeypatch.setattr(connpool.time, "monotonic", lambda: next(now))
    response._conn.sock = Sock()
    response.read1 = lambda n: b"data"
    connpool.drain(response)


def test_connpool_open_rejects_a_request_without_a_host():
    from fhl.runtime import connpool

    handler = connpool.HTTPHandler()
    req = urllib.request.Request("http://example.test/")
    cast(Any, req).host = None
    req.timeout = 5
    with pytest.raises(urllib.error.URLError, match="no host"):
        handler._open(req, connpool._PooledHTTPConnection)


def test_connpool_open_closes_connection_on_setup_and_request_failures(monkeypatch):
    from fhl.runtime import connpool

    closed = []
    req = urllib.request.Request("http://example.test/path")
    req.timeout = 5

    class RaisingConnection:
        def __init__(self, host, **kwargs):
            raise OSError("cannot connect")

    handler = connpool.HTTPHandler()
    with pytest.raises(urllib.error.URLError, match="cannot connect"):
        handler._open(req, RaisingConnection)

    class InterruptConnection:
        def __init__(self, host, **kwargs):
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        handler._open(req, InterruptConnection)

    class FailingSetup:
        def __init__(self, host, **kwargs):
            self.sock = None

        def set_debuglevel(self, level):
            raise OSError("bad setup")

        def close(self):
            closed.append(1)

    with pytest.raises(urllib.error.URLError, match="bad setup"):
        handler._open(req, FailingSetup)
    assert closed == [1]

    class Conn:
        sock = None

        def __init__(self, host, **kwargs):
            self._pool_key = None

        def set_debuglevel(self, level):
            pass

        def request(self, *a, **k):
            raise KeyboardInterrupt

        def close(self):
            closed.append(1)

    with pytest.raises(KeyboardInterrupt):
        handler._open(req, Conn)
    assert closed == [1, 1]

    reused: Any = Conn.__new__(Conn)
    reused.sock = None
    reused.timeout = None
    reused._track = None
    reused._check_cancel = None
    reused._pool_key = None
    monkeypatch.setattr(connpool, "_take", lambda key: reused)
    with pytest.raises(KeyboardInterrupt):
        handler._open(req, Conn)


def test_https_handler_keys_by_the_provided_context(monkeypatch):
    from fhl.runtime import connpool

    context = object()
    handler = connpool.HTTPSHandler(context=context)
    seen = {}

    def fake_open(req, conn_class, context=None, tls_id=None):
        seen["tls_id"] = tls_id
        seen["context"] = context
        return "ok"

    monkeypatch.setattr(handler, "_open", fake_open)
    req = urllib.request.Request("https://example.test/")
    assert handler.https_open(req) == "ok"
    assert seen["tls_id"] is context and seen["context"] is context


def test_connpool_open_closes_connection_when_setup_is_interrupted():
    from fhl.runtime import connpool

    closed = []
    req = urllib.request.Request("http://example.test/path")
    req.timeout = 5

    class InterruptedSetup:
        def __init__(self, host, **kwargs):
            self.sock = None

        def set_debuglevel(self, level):
            raise KeyboardInterrupt

        def close(self):
            closed.append(1)

    with pytest.raises(KeyboardInterrupt):
        connpool.HTTPHandler()._open(req, InterruptedSetup)
    assert closed == [1]


def test_put_discards_unusable_connections_and_clears_the_origin(monkeypatch):
    from fhl.runtime import connpool

    key = ("test-put-origin",)
    closed = []

    class Conn:
        def close(self):
            closed.append(self)

    conn = Conn()
    monkeypatch.setattr(connpool, "_usable", lambda candidate: False)
    connpool._put(key, conn)
    assert key not in connpool._idle and closed == [conn]
