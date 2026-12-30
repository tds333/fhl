"""Focused runtime edge coverage: auth token handling, callback and WebSocket protocol helpers."""

import base64
import json
import socket
import struct
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, ClassVar, cast

import pytest

from fhl.runtime import auth, wsclient


def token(claims: dict) -> str:
    head = auth.b64url(json.dumps({"alg": "none"}).encode())
    body = auth.b64url(json.dumps(claims).encode())
    return f"{head}.{body}.sig"


class MemStore:
    def __init__(self, data=None):
        self.data: dict[str, Any] = data or {"active": None, "accounts": {}}
        self.saved = []
        self.root = None

    def host_id(self):
        return "urn:uuid:host"

    def active(self):
        return self.data["accounts"].get(self.data["active"]) if self.data.get("active") else None

    def load(self):
        return json.loads(json.dumps(self.data))

    def save(self, data):
        self.data = data
        self.saved.append(data)

    @contextmanager
    def _locked(self):
        yield


def test_auth_jwt_api_keys_and_token_application(tmp_path, monkeypatch):
    claims = {"sub": "u", "aud": "c", "iss": auth.auth_base(), "exp": time.time() + 60, "nonce": "n"}
    assert auth.jwt_claims(token(claims))["sub"] == "u"
    with pytest.raises(auth.AuthError):
        auth.jwt_claims("bad")
    with pytest.raises(auth.AuthError):
        auth.jwt_claims("a.b")

    store = auth.Store(tmp_path)
    store.save({"active": None, "accounts": {}, "api_keys": {"K": "v", "bad": 1}})
    assert store.api_keys() == {"K": "v"}
    monkeypatch.setattr(auth.Store, "load", lambda self: (_ for _ in ()).throw(ValueError("bad")))
    assert store.api_keys() == {}
    monkeypatch.undo()

    assert store.set_api_key("K", None) is True
    assert store.set_api_key("K", None) is False
    assert store.set_api_key("K", "new") is True
    assert store.api_keys() == {"K": "new"}

    acct = {"access_token": "old", "refresh_token": "r"}
    with pytest.raises(auth.AuthError):
        auth._apply_token_response(acct, {"access_token": "a"})
    auth._apply_token_response(acct, {"access_token": "a", "refresh_token": "b", "expires_in": 60, "id_token": "id"})
    assert acct["id_token"] == "id" and acct["token_type"] == "Bearer"


def test_access_token_refresh_paths(monkeypatch):
    with pytest.raises(auth.NeedLogin):
        auth.Store.access_token(cast(Any, SimpleNamespace(active=lambda: None)))

    no_acct_after_lock = SimpleNamespace(
        active=lambda: {"access_token": "a", "refresh_token": "r", "expires_at": 0},
        _locked=lambda: contextmanager(lambda: (yield))(),
        load=lambda: {"active": None, "accounts": {}},
    )
    with pytest.raises(auth.NeedLogin):
        auth.Store.access_token(cast(Any, no_acct_after_lock), force_refresh=True)

    changed = SimpleNamespace(
        active=lambda: {"access_token": "a", "refresh_token": "r", "expires_at": 0},
        _locked=lambda: contextmanager(lambda: (yield))(),
        load=lambda: {
            "active": "u",
            "accounts": {"u": {"access_token": "new", "refresh_token": "r", "expires_at": time.time() + 9999}},
        },
    )
    assert auth.Store.access_token(cast(Any, changed), force_refresh=True) == "new"

    def failing_store():
        return SimpleNamespace(
            active=lambda: {"access_token": "a", "refresh_token": "r", "expires_at": 0, "client_id": "c"},
            _locked=lambda: contextmanager(lambda: (yield))(),
            load=lambda: {
                "active": "u",
                "accounts": {"u": {"access_token": "a", "refresh_token": "r", "expires_at": 0, "client_id": "c"}},
            },
            save=lambda data: None,
        )

    def http_error(body):
        return urllib.error.HTTPError("https://x", 400, "bad", cast(Any, {}), __import__("io").BytesIO(body.encode()))

    monkeypatch.setattr(
        auth, "post_form", lambda *a, **k: (_ for _ in ()).throw(http_error('{"error":{"code":"server_error"}}'))
    )
    with pytest.raises(auth.AuthError, match="HTTP 400"):
        auth.Store.access_token(failing_store(), force_refresh=True)

    monkeypatch.setattr(
        auth, "post_form", lambda *a, **k: (_ for _ in ()).throw(http_error('{"error":{"code":"invalid_grant"}}'))
    )
    with pytest.raises(auth.NeedLogin):
        auth.Store.access_token(failing_store(), force_refresh=True)

    monkeypatch.setattr(auth, "post_form", lambda *a, **k: (_ for _ in ()).throw(urllib.error.URLError("down")))
    with pytest.raises(auth.AuthError, match="URLError"):
        auth.Store.access_token(failing_store(), force_refresh=True)

    monkeypatch.setattr(
        auth,
        "post_form",
        lambda *a, **k: {"access_token": "fresh", "refresh_token": "r2", "expires_in": 1000},
    )
    store = failing_store()
    assert auth.Store.access_token(store, force_refresh=True) == "fresh"


def test_auth_callback_paths():
    cb = auth._Callback("state", 0)
    try:

        def get(path):
            try:
                return urllib.request.urlopen(f"http://127.0.0.1:{cb.port}{path}").status
            except urllib.error.HTTPError as exc:
                return exc.code

        assert get("/not-there") == 404
        assert get(f"{auth.CALLBACK_PATH}?state=wrong") == 400
        assert get(f"{auth.CALLBACK_PATH}?state=state&error=denied") == 400
        cb.done.clear()
        assert get(f"{auth.CALLBACK_PATH}?state=state") == 400
    finally:
        cb.close()

    # A busy requested port falls back to an ephemeral one.
    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen(1)
    port = busy.getsockname()[1]
    try:
        fallback = auth._Callback("s", port)
        try:
            assert fallback.port != port
        finally:
            fallback.close()
    finally:
        busy.close()


def test_check_id_token_rejections():
    good = {
        "sub": "u",
        "aud": ["client"],
        "iss": auth.auth_base(),
        "exp": time.time() + 300,
        "nonce": "nonce",
    }
    assert auth.check_id_token(token(good), "client", "nonce")["sub"] == "u"
    cases = [
        {**good, "iss": "wrong"},
        {**good, "aud": "other"},
        {**good, "exp": 0},
        {**good, "nonce": "wrong"},
        {**good, "sub": ""},
    ]
    for claims in cases:
        with pytest.raises(auth.AuthError):
            auth.check_id_token(token(claims), "client", "nonce")


def test_login_error_branches(monkeypatch):
    class Callback:
        result: ClassVar[dict] = {}
        done = threading.Event()

        def __init__(self, state, port):
            self.state = state
            self.port = 12345
            self.done = threading.Event()
            if Callback.result:
                self.done.set()

        @property
        def redirect_uri(self):
            return "http://127.0.0.1:12345/auth/callback"

        def close(self):
            pass

    monkeypatch.setattr(auth, "_Callback", Callback)
    monkeypatch.setattr(auth, "post_form", lambda *a, **k: {})
    store = MemStore()
    base = {"sub": "u", "aud": "issued", "iss": auth.auth_base(), "exp": time.time() + 300, "nonce": "x"}

    def run(result, *, login_store=store, new_account=False, monkeypatch_claims=None, post=None, timeout=0.01):
        Callback.result = result
        if post is not None:
            monkeypatch.setattr(auth, "post_form", post)
        if monkeypatch_claims is not None:
            monkeypatch.setattr(auth, "check_id_token", monkeypatch_claims)
        return auth.login(
            cast(Any, login_store),
            new_account=new_account,
            port=0,
            open_browser=lambda url: None,
            notify=lambda text: None,
            timeout=timeout,
        )

    # timeout when the browser never returns
    with pytest.raises(auth.AuthError, match="timed out"):
        run({}, timeout=0.01)

    # callback error, incomplete registration, mismatched issued client, HTTP error, missing ID token
    with pytest.raises(auth.AuthError, match="not completed"):
        run({"error": "denied"})
    with pytest.raises(auth.AuthError, match="registration incomplete"):
        run({"code": "c", "client_id": auth.DYNAMIC_CLIENT_ID})
    with pytest.raises(auth.AuthError, match="different client"):
        run(
            {"code": "c", "client_id": "other"},
            login_store=MemStore({"active": "u", "accounts": {"u": {"client_id": "c"}}}),
        )

    def http_fail(*a, **k):
        raise urllib.error.HTTPError(
            "https://x", 400, "bad", cast(Any, {}), __import__("io").BytesIO(b'{"error":"invalid_grant"}')
        )

    with pytest.raises(auth.AuthError, match="code exchange failed"):
        run({"code": "c", "client_id": "issued"}, post=http_fail)
    monkeypatch.setattr(auth, "post_form", lambda *a, **k: {"access_token": "a"})
    with pytest.raises(auth.AuthError, match="ID token"):
        run({"code": "c", "client_id": "issued"})

    # Different account on reauth is refused.
    existing = MemStore({"active": "u", "accounts": {"u": {"client_id": "c", "subject": "old"}}})
    monkeypatch.setattr(auth, "check_id_token", lambda *a: {**base, "sub": "new", "aud": "c"})
    monkeypatch.setattr(
        auth,
        "post_form",
        lambda *a, **k: {"access_token": "a", "refresh_token": "r", "expires_in": 60, "id_token": "id"},
    )
    with pytest.raises(auth.AuthError, match="different account"):
        run({"code": "c", "client_id": "c"}, login_store=existing, monkeypatch_claims=lambda *a: {**base, "sub": "new"})

    # Success as a fresh registration covers the issued ID path.
    monkeypatch.setattr(auth, "check_id_token", lambda *a: base)
    acct, first = run({"code": "c", "client_id": "issued"})
    assert first and acct["client_id"] == "issued" and store.saved

    # Reauth with an email adds login_hint and keeps the issued client ID.
    reauth = MemStore({"active": "u", "accounts": {"u": {"client_id": "issued", "email": "a@b"}}})
    acct, first = run({"code": "c", "client_id": "issued"}, login_store=reauth)
    assert not first and acct["client_id"] == "issued"


def test_logout_paths(monkeypatch):
    empty = MemStore()
    assert auth.logout(cast(Any, empty)) is True

    acct = {"client_id": "c", "refresh_token": "r"}
    store = MemStore({"active": "u", "accounts": {"u": dict(acct)}})
    monkeypatch.setattr(auth, "get_json", lambda url, timeout=60: {"revocation_endpoint": "https://revoke"})
    monkeypatch.setattr(auth, "post_form", lambda *a, **k: {})
    assert auth.logout(cast(Any, store)) is True
    assert "refresh_token" not in store.data["accounts"]["u"]

    store = MemStore({"active": "u", "accounts": {"u": dict(acct)}})
    monkeypatch.setattr(
        auth,
        "post_form",
        lambda *a, **k: (_ for _ in ()).throw(urllib.error.HTTPError("x", 400, "bad", cast(Any, {}), None)),
    )
    assert auth.logout(cast(Any, store)) is False

    store = MemStore({"active": "u", "accounts": {"u": dict(acct)}})
    calls = []
    monkeypatch.setattr(
        auth, "post_form", lambda *a, **k: calls.append(1) or (_ for _ in ()).throw(urllib.error.URLError("down"))
    )
    monkeypatch.setattr(auth.time, "sleep", lambda s: None)
    assert auth.logout(cast(Any, store)) is False and len(calls) == 3


# ---- WebSocket ------------------------------------------------------------------------------------------------------ #


def test_ws_proxy_for_and_connect(monkeypatch):
    monkeypatch.setattr(wsclient.urllib.request, "proxy_bypass", lambda host: False)
    monkeypatch.setattr(
        wsclient.urllib.request, "getproxies", lambda: {"https": "https://proxy:8443", "http": "http://p2:8080"}
    )
    assert wsclient._proxy_for("wss", "example.com") == "https://proxy:8443"
    assert wsclient._proxy_for("ws", "example.com") == "http://p2:8080"
    assert wsclient._proxy_for("wss", "localhost") is None
    monkeypatch.setattr(wsclient.urllib.request, "getproxies", lambda: {"https": "socks5://proxy"})
    assert wsclient._proxy_for("wss", "example.com") is None

    class Raw:
        def __init__(self, chunks=None):
            self.sent = b""
            self.chunks = list(chunks or [])
            self.closed = False

        def sendall(self, data):
            self.sent += data

        def recv(self, n):
            return self.chunks.pop(0) if self.chunks else b""

        def close(self):
            self.closed = True

    # No proxy and no callback.
    raw = Raw()
    monkeypatch.setattr(wsclient, "_proxy_for", lambda scheme, host: None)
    monkeypatch.setattr(wsclient, "connect_tcp", lambda *a, **k: raw)
    assert wsclient._connect("example.com", 80, "ws", 1) is raw

    # HTTP proxy with credentials, callback called.
    proxy = Raw([b"HTTP/1.1 200 Connection established\r\n\r\n"])
    seen = []
    monkeypatch.setattr(wsclient, "_proxy_for", lambda scheme, host: "https://user:pass@proxy:8443")
    monkeypatch.setattr(wsclient, "connect_tcp", lambda *a, **k: proxy)
    monkeypatch.setattr(
        wsclient.ssl,
        "create_default_context",
        lambda: SimpleNamespace(wrap_socket=lambda raw, server_hostname: proxy),
    )
    assert wsclient._connect("::1", 443, "wss", 1, on_socket=seen.append) is proxy
    assert b"Proxy-Authorization: Basic" in proxy.sent and len(seen) == 2

    # Error responses.
    closed_proxy = Raw([])
    monkeypatch.setattr(wsclient, "connect_tcp", lambda *a, **k: closed_proxy)
    monkeypatch.setattr(wsclient, "_proxy_for", lambda scheme, host: "http://proxy:8080")
    monkeypatch.setattr(
        wsclient.ssl, "create_default_context", lambda: SimpleNamespace(wrap_socket=lambda r, server_hostname: r)
    )
    with pytest.raises(wsclient.Closed, match="closed during CONNECT"):
        wsclient._connect("example.com", 443, "wss", 1)

    bad_proxy = Raw([b"HTTP/1.1 403 Forbidden\r\n\r\n"])
    monkeypatch.setattr(wsclient, "connect_tcp", lambda *a, **k: bad_proxy)
    with pytest.raises(wsclient.HandshakeError):
        wsclient._connect("example.com", 443, "wss", 1)

    huge = Raw([b"x" * 70000])
    monkeypatch.setattr(wsclient, "connect_tcp", lambda *a, **k: huge)
    with pytest.raises(wsclient.Closed, match="too large"):
        wsclient._connect("example.com", 443, "wss", 1)


class FakeSock:
    def __init__(self, recv_data=b"", fail_shutdown=False, fail_close=False):
        self.sent = b""
        self.recv_data = list(recv_data) if isinstance(recv_data, list) else ([recv_data] if recv_data else [])
        self.fail_shutdown = fail_shutdown
        self.fail_close = fail_close
        self.closed = False

    def sendall(self, data):
        self.sent += data

    def recv(self, n):
        return self.recv_data.pop(0) if self.recv_data else b""

    def settimeout(self, t):
        pass

    def shutdown(self, how):
        if self.fail_shutdown:
            raise OSError("shutdown")

    def close(self):
        self.closed = True
        if self.fail_close:
            raise OSError("close")


def frame(payload: bytes, *, opcode=0x1, fin=True, mask=None) -> bytes:
    first = (0x80 if fin else 0) | opcode
    n = len(payload)
    masked = mask is not None
    second = (0x80 if masked else 0) | (n if n < 126 else 126 if n < 65536 else 127)
    head = bytes([first, second])
    if n >= 126:
        head += struct.pack("!H" if n < 65536 else "!Q", n)
    if masked:
        head += mask
        payload = wsclient._mask(payload, mask)
    return head + payload


def test_ws_websocket_init_handshake_paths(monkeypatch):
    class FakeCtx:
        def wrap_socket(self, raw, server_hostname):
            return raw

    monkeypatch.setattr(wsclient.ssl, "create_default_context", lambda: FakeCtx())
    key = b"0123456789abcdef"
    ws_key = base64.b64encode(key).decode()

    def make_socket(response: bytes, chunks=None):
        return FakeSock([response] + list(chunks or []))

    # Successful secure handshake with callback.
    accept = base64.b64encode(__import__("hashlib").sha1((ws_key + wsclient.GUID).encode()).digest()).decode()
    response = f"HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: {accept}\r\n\r\n".encode()
    sock = make_socket(response)
    monkeypatch.setattr(wsclient.os, "urandom", lambda n: key)
    monkeypatch.setattr(wsclient, "_connect", lambda *a, **k: sock)
    seen = []
    ws = wsclient.WebSocket("wss://example.com/path?q=1", {"X": "y"}, on_socket=seen.append)
    assert seen == [sock]
    ws.close()

    # Non-101 status reads Content-Length chunks until EOF.
    sock = make_socket(b"HTTP/1.1 400 Bad\r\nContent-Length: 5\r\n\r\n", [b"ab"])
    monkeypatch.setattr(wsclient, "_connect", lambda *a, **k: sock)
    with pytest.raises(wsclient.HandshakeError) as exc:
        wsclient.WebSocket("ws://example.com", {})
    assert exc.value.body == "ab" and sock.closed

    # Wrong accept header.
    sock = make_socket(b"HTTP/1.1 101 Switching\r\nSec-WebSocket-Accept: wrong\r\n\r\n")
    monkeypatch.setattr(wsclient, "_connect", lambda *a, **k: sock)
    with pytest.raises(wsclient.Closed, match="did not match"):
        wsclient.WebSocket("ws://example.com", {})

    # Connection closes before headers.
    sock = make_socket(b"")
    monkeypatch.setattr(wsclient, "_connect", lambda *a, **k: sock)
    with pytest.raises(wsclient.Closed, match="during the handshake"):
        wsclient.WebSocket("ws://example.com", {})


def test_ws_send_recv_close_and_mask():
    sock = FakeSock()
    ws: Any = object.__new__(wsclient.WebSocket)
    ws.sock = sock
    ws._buf = b""
    ws.closed = False
    ws._send_lock = threading.Lock()

    ws._send(0x1, b"short")
    assert sock.sent
    ws._send(0x1, b"x" * 126)
    assert b"\xfe" in sock.sent
    ws._send(0x1, b"x" * 65536)
    ws.closed = True
    with pytest.raises(wsclient.Closed):
        ws._send(0x1, b"x")
    ws.closed = False
    ws.close()
    assert sock.closed

    bad = FakeSock(fail_shutdown=True, fail_close=True)
    ws2: Any = object.__new__(wsclient.WebSocket)
    ws2.sock = bad
    ws2.closed = False
    ws2._send_lock = threading.Lock()
    ws2.close()

    # Receive paths: masked small, ping/pong, fragmented binary, close frame.
    payload = json.dumps({"ok": True}).encode()
    ws3: Any = object.__new__(wsclient.WebSocket)
    ws3.sock = FakeSock(
        [
            frame(payload, mask=b"abcd"),
            frame(b"", opcode=0x9),
            frame(b"", opcode=0xA),
            frame(b'{"a":', fin=False),
            frame(b"1}", opcode=0x0, fin=True, mask=b"wxyz"),
            frame(b"\x03\xe8bye", opcode=0x8),
        ]
    )
    ws3._buf = b""
    ws3.closed = False
    ws3._send_lock = threading.Lock()
    assert ws3.recv_json() == {"ok": True}
    assert b"ping" not in ws3._buf
    # ping was answered; fragments recombine as a complete JSON text message
    assert ws3.recv_json() == {"a": 1}
    with pytest.raises(wsclient.Closed, match="closed by the server"):
        ws3.recv_json()

    empty: Any = object.__new__(wsclient.WebSocket)
    empty.sock = FakeSock([frame(b"", opcode=0x8)])
    empty._buf = b""
    empty.closed = False
    empty._send_lock = threading.Lock()
    with pytest.raises(wsclient.Closed):
        empty.recv_json()

    assert wsclient._mask(b"", b"1234") == b""
    assert wsclient._mask(b"abcde", b"1234") != b"abcde"


def test_ws_receive_handles_a_64_bit_frame_length():
    payload = json.dumps({"ok": True}).encode()
    ws: Any = object.__new__(wsclient.WebSocket)
    ws.sock = FakeSock([b"\x81\x7f" + struct.pack("!Q", len(payload)) + payload])
    ws._buf = b""
    ws.closed = False
    ws._send_lock = threading.Lock()
    assert ws.recv_json() == {"ok": True}


def test_store_host_id_replaces_invalid_file_and_locks_without_fcntl(tmp_path, monkeypatch):
    store = auth.Store(tmp_path)
    (tmp_path / "host_id").write_text("not-a-urn\n", encoding="utf-8")
    host = store.host_id()
    assert host.startswith("urn:uuid:") and store.host_id() == host
    monkeypatch.setattr(auth, "fcntl", None)
    with store._locked():
        pass


def test_callback_bind_failure_on_port_zero_raises(monkeypatch):
    def failing_server(*args, **kwargs):
        raise OSError("address in use")

    monkeypatch.setattr(auth, "ThreadingHTTPServer", failing_server)
    with pytest.raises(OSError, match="address in use"):
        auth._Callback("state", 0)


def test_login_uses_the_default_browser_when_none_is_given(monkeypatch):
    import webbrowser

    class Done:
        def wait(self, timeout):
            return True

    class Callback:
        def __init__(self, state, port):
            self.state = state
            self.port = port
            self.result = {"code": "c", "client_id": "issued"}
            self.done = Done()

        @property
        def redirect_uri(self):
            return "http://127.0.0.1:12345/auth/callback"

        def close(self):
            pass

    opened = []
    monkeypatch.setattr(auth, "_Callback", Callback)
    monkeypatch.setattr(webbrowser, "open", opened.append)
    monkeypatch.setattr(
        auth,
        "post_form",
        lambda *a, **k: {"access_token": "a", "refresh_token": "r", "expires_in": 60, "id_token": "id"},
    )
    monkeypatch.setattr(
        auth,
        "check_id_token",
        lambda *a: {"sub": "u", "aud": "issued", "iss": auth.auth_base(), "exp": time.time() + 300, "nonce": "x"},
    )
    acct, first = auth.login(cast(Any, MemStore()), port=0, open_browser=None, notify=lambda text: None)
    assert first and acct["client_id"] == "issued" and opened


def test_logout_retries_after_a_server_error(monkeypatch):
    acct = {"client_id": "c", "refresh_token": "r"}
    store = MemStore({"active": "u", "accounts": {"u": dict(acct)}})
    monkeypatch.setattr(auth, "get_json", lambda url, timeout=60: {"revocation_endpoint": "https://revoke"})
    attempts = []

    def post_form(*a, **k):
        attempts.append(1)
        if len(attempts) < 2:
            raise urllib.error.HTTPError("x", 503, "bad", cast(Any, {}), None)
        return {}

    monkeypatch.setattr(auth, "post_form", post_form)
    sleeps = []
    monkeypatch.setattr(auth.time, "sleep", sleeps.append)
    assert auth.logout(cast(Any, store)) is True
    assert len(attempts) == 2 and sleeps == [1.0]


@pytest.mark.parametrize("stage", ["send", "recv", "wrap"])
def test_proxy_connect_closes_the_socket_when_the_handshake_fails(monkeypatch, stage):
    class Raw:
        def __init__(self):
            self.closed = False

        def sendall(self, data):
            if stage == "send":
                raise OSError("send failed")

        def recv(self, n):
            if stage == "recv":
                raise OSError("recv failed")
            return b""

        def close(self):
            self.closed = True

    raw = Raw()
    monkeypatch.setattr(wsclient, "_proxy_for", lambda *args: "https://proxy.example.test:8443")
    monkeypatch.setattr(wsclient, "connect_tcp", lambda *args, **kwargs: raw)
    if stage == "wrap":
        monkeypatch.setattr(
            wsclient.ssl,
            "create_default_context",
            lambda: SimpleNamespace(
                wrap_socket=lambda sock, server_hostname: (_ for _ in ()).throw(OSError("wrap failed"))
            ),
        )
    else:
        monkeypatch.setattr(
            wsclient.ssl, "create_default_context", lambda: SimpleNamespace(wrap_socket=lambda r, server_hostname: r)
        )
    with pytest.raises((OSError, wsclient.Closed)):
        wsclient._connect("example.com", 443, "wss", 1)
    assert raw.closed
