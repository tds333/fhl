"""MCP protocol framing, socket calls and result helpers."""

import http.client
import io
import queue
import urllib.error
from collections import deque
from types import SimpleNamespace
from typing import Any, ClassVar, cast

import pytest

from fhl import mcp


def test_mcp_stdio_read_send_receive_close(monkeypatch):
    stdio: Any = object.__new__(mcp.Stdio)
    stdio.proc = SimpleNamespace(
        stdout=iter([b"\n", b"not json\n", b"[1]\n", b'{"jsonrpc":"2.0","id":1}\n']),
        returncode=2,
    )
    stdio.inbox = queue.Queue()
    stdio.errors = deque(maxlen=40)
    stdio._broken = False
    stdio._read()
    assert stdio.inbox.get_nowait() == {"jsonrpc": "2.0", "id": 1}
    assert stdio.inbox.get_nowait() is None
    assert stdio._broken and len(stdio.errors) >= 2

    stdio.proc = SimpleNamespace(
        stdin=SimpleNamespace(write=lambda data: (_ for _ in ()).throw(BrokenPipeError()), flush=lambda: None)
    )
    with pytest.raises(mcp.McpError):
        stdio.send({"x": 1})

    with pytest.raises(mcp.McpError, match="no answer"):
        mcp.Stdio.receive(stdio, 0.001)

    stdio.inbox.put(None)
    stdio.proc = SimpleNamespace(
        wait=lambda timeout: (_ for _ in ()).throw(__import__("subprocess").TimeoutExpired("x", 1))
    )
    with pytest.raises(mcp.McpError, match="closed its output"):
        stdio.receive(1)

    stdio.inbox.put(None)
    stdio.proc = SimpleNamespace(returncode=3, wait=lambda timeout: 0)
    with pytest.raises(mcp.McpError, match="exit status 3"):
        stdio.receive(1)

    killed = []
    stdio.proc = SimpleNamespace(
        stdin=SimpleNamespace(close=lambda: (_ for _ in ()).throw(OSError("closed"))),
        kill=lambda: killed.append(True),
        wait=lambda timeout: 0,
    )
    stdio.close()
    assert killed == [True]
    killed.clear()
    stdio.proc = SimpleNamespace(
        stdin=SimpleNamespace(close=lambda: None),
        kill=lambda: killed.append(True),
        wait=lambda timeout: (_ for _ in ()).throw(__import__("subprocess").TimeoutExpired("x", 1)),
    )
    stdio.close()
    assert killed == [True]


def test_mcp_http_exchange_paths(monkeypatch):
    http = mcp.Http({"url": "https://example.com/mcp", "headers": {"X": "y"}})
    assert http.headers == {"X": "y"}

    class Response:
        def __init__(self, lines=(), body=b"", content_type="text/event-stream"):
            self.lines, self.body = list(lines), body
            self.headers = {"Content-Type": content_type, "Mcp-Session-Id": "sess"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def __iter__(self):
            return iter(self.lines)

        def read(self):
            return self.body

    monkeypatch.setattr(
        mcp,
        "_OPENER",
        SimpleNamespace(
            open=lambda req, timeout: Response(
                [
                    b'data: {"jsonrpc":"2.0","id":1,"result":{"ok":true}}\n',
                    b"\n",
                    b"data: not json\n",
                    b"\n",
                    b'data: {"jsonrpc":"2.0","id":2,"result":{}}\n',
                    b"\n",
                ]
            )
        ),
    )
    http.send({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert http.session == "sess"
    assert http.receive(1)["id"] == 1

    monkeypatch.setattr(
        mcp,
        "_OPENER",
        SimpleNamespace(open=lambda req, timeout: Response([b'data: {"jsonrpc":"2.0","id":2,"result":{}}\n'], b"")),
    )
    http.send({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert http.receive(1)["id"] == 2

    monkeypatch.setattr(
        mcp,
        "_OPENER",
        SimpleNamespace(
            open=lambda req, timeout: Response(
                [], b'{"jsonrpc":"2.0","id":1,"result":{}}', content_type="application/json"
            )
        ),
    )
    http.send({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert http.receive(1)["result"] == {}

    monkeypatch.setattr(
        mcp, "_OPENER", SimpleNamespace(open=lambda req, timeout: Response([], b"   ", content_type="application/json"))
    )
    http.send({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    with pytest.raises(mcp.McpError, match="did not hold"):
        http.receive(1)

    def redirect(req, timeout):
        raise urllib.error.HTTPError("https://x", 302, "Found", cast(Any, {"Location": "https://other"}), io.BytesIO())

    monkeypatch.setattr(mcp, "_OPENER", SimpleNamespace(open=redirect))
    with pytest.raises(mcp.McpError, match="redirected"):
        http.send({})

    def http_error(req, timeout):
        raise urllib.error.HTTPError("https://x", 500, "Bad", cast(Any, {}), io.BytesIO(b"detail"))

    monkeypatch.setattr(mcp, "_OPENER", SimpleNamespace(open=http_error))
    with pytest.raises(mcp.McpError, match="HTTP 500"):
        http.send({})

    monkeypatch.setattr(
        mcp, "_OPENER", SimpleNamespace(open=lambda req, timeout: (_ for _ in ()).throw(urllib.error.URLError("down")))
    )
    with pytest.raises(mcp.McpError, match="could not reach"):
        http.send({})


def test_mcp_socket_calls_result_text_and_open_client(tmp_path, monkeypatch):
    with pytest.raises(mcp.McpError):
        mcp._sock_call(tmp_path / "x", {}, True)
    with pytest.raises(mcp.McpError):
        mcp._sock_call(tmp_path / "x", {}, 0)

    def fake_socket(response=b"", error=None):
        class S:
            def __init__(self):
                self.done = False

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def settimeout(self, t):
                pass

            def connect(self, path):
                if isinstance(error, OSError):
                    raise error

            def sendall(self, body):
                pass

            def shutdown(self, how):
                pass

            def recv(self, n):
                if error == "timeout":
                    raise TimeoutError()
                if self.done:
                    return b""
                self.done = True
                return response

        return S()

    monkeypatch.setattr(mcp.socket, "socket", lambda *a: fake_socket(error=TimeoutError()))
    with pytest.raises(mcp.McpError, match="no answer"):
        mcp._sock_call(tmp_path / "s", {}, 1)
    monkeypatch.setattr(mcp.socket, "socket", lambda *a: fake_socket(error=OSError("no")))
    with pytest.raises(mcp.McpError, match="could not be reached"):
        mcp._sock_call(tmp_path / "s", {}, 1)
    for raw in (b"", b"bad", b"[]", b'{"error":"bad"}'):
        monkeypatch.setattr(mcp.socket, "socket", lambda *a, raw=raw: fake_socket(response=raw))
        with pytest.raises(mcp.McpError):
            mcp._sock_call(tmp_path / "s", {}, 1)
    monkeypatch.setattr(mcp.socket, "socket", lambda *a: fake_socket(response=b'{"ok":true}'))
    assert mcp._sock_call(tmp_path / "s", {}, 1) == {"ok": True}

    assert mcp._socket_id(tmp_path / "missing") is None
    assert mcp.open_client("p", {"persistent": True, "command": "x"}).__class__ is mcp.PersistentClient
    assert mcp.open_client("n", {"url": "https://x"}).__class__ is mcp.Client

    image = "aGVsbG8="
    result = mcp.result_text(
        {
            "content": [
                "not a dict",
                {"type": "text", "text": "hello"},
                {"type": "image", "mimeType": "image/png", "data": image},
                {"type": "audio", "mimeType": "audio/wav", "data": "a"},
                {"type": "resource", "resource": {"uri": "file://x", "text": "resource text"}},
                {"type": "resource", "resource": {"uri": "file://y"}},
                {"type": "resource_link", "uri": "file://z"},
                {"type": "unknown", "x": 1},
            ]
        },
        tmp_path,
    )
    assert "saved to" in result and "could not be saved" in result
    assert "resource text" in result and "file://y" in result and "file://z" in result
    structured = mcp.result_text({"content": [], "structuredContent": {"a": 1}})
    assert structured.strip().startswith("{")

    # Persistent client timeout and initial socket cleanup.
    sock = tmp_path / "stale.sock"
    sock.write_text("x")
    calls = []

    class Ensure:
        def __init__(self, name, spec, timeout=mcp.TIMEOUT_S):
            self.sock = sock
            self.name = name
            self.timeout = 0

        _ensure = mcp.PersistentClient._ensure
        _answers = mcp.PersistentClient._answers

    monkeypatch.setattr(mcp, "_sock_call", lambda *a, **k: (_ for _ in ()).throw(mcp.McpError("stale")))
    monkeypatch.setattr(mcp.subprocess, "Popen", lambda *a, **k: calls.append(a))
    client = Ensure("p", {})
    with pytest.raises(mcp.McpError, match="did not start"):
        client._ensure()
    assert calls and not sock.exists()


def test_stdio_close_without_stdin_still_waits():
    stdio: Any = object.__new__(mcp.Stdio)
    waited = []
    stdio.proc = SimpleNamespace(stdin=None, wait=lambda timeout: waited.append(timeout))
    stdio.close()
    assert waited == [3]


def test_http_take_ignores_invalid_json():
    http = mcp.Http({"url": "https://example.com"})
    http._take("not json")
    http._take('"scalar"')
    assert list(http.inbox) == []


def test_serve_daemon_without_unix_sockets_returns_one(monkeypatch):
    monkeypatch.setattr(mcp, "socket", SimpleNamespace())
    assert mcp.serve_daemon("p", {}) == 1


def test_serve_daemon_serves_operations_and_cleans_up(tmp_path, monkeypatch):
    import threading
    import time

    monkeypatch.setattr(mcp, "MAX_DAEMON_REQUEST", 1024)
    sock_path = tmp_path / "daemon.sock"
    monkeypatch.setattr(mcp, "_socket_path", lambda name, spec: sock_path)
    state = {"alive": True, "raise_call": False, "die_on_call": False}

    class FakeClient:
        def __init__(self, name, spec):
            self.timeout = 0

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def tools(self):
            return [{"name": "t"}]

        def call(self, name, args):
            if state["raise_call"]:
                raise RuntimeError("boom")
            if state["die_on_call"]:
                state["alive"] = False
            return {"content": [{"type": "text", "text": "ok"}]}

    monkeypatch.setattr(mcp, "Client", FakeClient)
    monkeypatch.setattr(mcp, "_client_alive", lambda client: state["alive"])

    # Make the server socket's second close raise so the cleanup path is exercised too.
    import socket as socket_module

    original_socket = socket_module.socket

    class SocketProxy:
        def __init__(self, *args, **kwargs):
            self._real = original_socket(*args, **kwargs)
            self._closes = 0

        def __getattr__(self, name):
            return getattr(self._real, name)

        def __enter__(self):
            return self._real.__enter__()

        def __exit__(self, *a):
            return self._real.__exit__(*a)

        def close(self):
            self._closes += 1
            if self._closes > 1:
                raise OSError("already closed")
            self._real.close()

    monkeypatch.setattr(mcp.socket, "socket", SocketProxy)
    result = []
    daemon = threading.Thread(target=lambda: result.append(mcp.serve_daemon("p", {}, 60.0)), daemon=True)
    daemon.start()
    deadline = time.time() + 5.0
    while time.time() < deadline and not sock_path.exists():
        time.sleep(0.01)
    assert sock_path.exists()
    time.sleep(1.1)  # let the accept timeout pass once while the child is alive
    assert mcp._sock_call(sock_path, {"op": "tools"}, 2.0) == {"tools": [{"name": "t"}]}
    assert mcp._sock_call(sock_path, {"op": "call", "tool": "t", "arguments": {}}, 2.0)["result"]["content"]
    state["raise_call"] = True
    with pytest.raises(mcp.McpError, match="boom"):
        mcp._sock_call(sock_path, {"op": "call", "tool": "t", "arguments": {}}, 2.0)
    state["raise_call"] = False
    with pytest.raises(mcp.McpError, match="unknown op"):
        mcp._sock_call(sock_path, {"op": "nonsense"}, 2.0)

    # A client that drops the connection before sending anything hits the empty read and send error paths. The
    # ping is handled after it (connections are accepted in order) and confirms the daemon is back in accept().
    raw = original_socket(socket_module.AF_UNIX, socket_module.SOCK_STREAM)
    raw.connect(str(sock_path))
    raw.close()
    assert mcp._sock_call(sock_path, {"op": "ping"}, 2.0) == {"ok": True}

    import struct

    for garbage in (b"{", b"x" * 2000):
        reset = original_socket(socket_module.AF_UNIX, socket_module.SOCK_STREAM)
        reset.connect(str(sock_path))
        reset.sendall(garbage)
        reset.setsockopt(socket_module.SOL_SOCKET, socket_module.SO_LINGER, struct.pack("ii", 1, 0))
        reset.close()
        assert mcp._sock_call(sock_path, {"op": "ping"}, 2.0) == {"ok": True}

    state["alive"] = False
    reply = mcp._sock_call(sock_path, {"op": "stop"}, 2.0)
    assert reply == {"ok": True}
    daemon.join(5.0)
    assert result == [0]
    assert not sock_path.exists()

    # A call that kills the child releases the socket before replying and stops the daemon.
    state["alive"] = True
    state["die_on_call"] = True
    second = threading.Thread(target=lambda: result.append(mcp.serve_daemon("p", {}, 60.0)), daemon=True)
    second.start()
    deadline = time.time() + 5.0
    while time.time() < deadline and not sock_path.exists():
        time.sleep(0.01)
    reply = mcp._sock_call(sock_path, {"op": "call", "tool": "t", "arguments": {}}, 2.0)
    assert reply["result"]["content"]
    second.join(5.0)
    assert result == [0, 0] and not sock_path.exists()


def test_persistent_client_retries_while_the_daemon_answers_badly(tmp_path, monkeypatch):
    sock = tmp_path / "p.sock"
    monkeypatch.setattr(mcp, "_socket_path", lambda name, spec: sock)
    monkeypatch.setattr(mcp.subprocess, "Popen", lambda *a, **k: sock.write_text("x", encoding="utf-8"))
    monkeypatch.setattr(mcp, "_sock_call", lambda *a, **k: (_ for _ in ()).throw(mcp.McpError("not ready")))
    client = mcp.PersistentClient("p", {}, timeout=0.15)
    with pytest.raises(mcp.McpError, match="did not start in time"):
        client._ensure()
    assert sock.exists()


def test_http_client_wraps_invalid_urls_and_truncated_responses(monkeypatch):
    client = mcp.Http({"url": "not a url"})
    with pytest.raises(mcp.McpError, match="could not reach"):
        client._post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})

    class BadOpener:
        def open(self, req, timeout=None):
            raise http.client.IncompleteRead(b"x")

    monkeypatch.setattr(mcp, "_OPENER", BadOpener())
    client = mcp.Http({"url": "https://example.test/mcp"})
    with pytest.raises(mcp.McpError, match="could not reach"):
        client._post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})


def test_ensure_does_not_unlink_a_freshly_started_daemon_socket(tmp_path, monkeypatch):
    sock = tmp_path / "p.sock"
    sock.write_text("old", encoding="utf-8")
    monkeypatch.setattr(mcp, "_socket_path", lambda *a: sock)

    def answers(self):
        if sock.exists() and sock.read_text(encoding="utf-8") == "old":
            sock.unlink()
            sock.write_text("new", encoding="utf-8")
        return False

    monkeypatch.setattr(mcp.PersistentClient, "_answers", answers)
    monkeypatch.setattr(mcp.subprocess, "Popen", lambda *a, **k: SimpleNamespace())
    client = mcp.PersistentClient("p", {}, timeout=0.01)
    with sock.open(encoding="utf-8"):  # keep the old inode from being reused by the new file
        with pytest.raises(mcp.McpError, match="did not start"):
            client._ensure()
        assert sock.exists() and sock.read_text(encoding="utf-8") == "new"


def test_http_client_wraps_an_oauth_refresh_failure(monkeypatch):
    client = mcp.Http({"url": "https://example.test/mcp"}, name="docs")
    monkeypatch.setattr(
        mcp.mcp_oauth,
        "access_token",
        lambda *a, **k: (_ for _ in ()).throw(mcp.mcp_oauth.OAuthError("token endpoint down")),
    )
    with pytest.raises(mcp.McpError, match="refresh"):
        client._post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})


def test_stdio_close_waits_after_killing(monkeypatch):
    import subprocess

    stdio: Any = object.__new__(mcp.Stdio)
    waits = []

    class Proc:
        stdin = None

        def wait(self, timeout=None):
            waits.append(timeout)
            if len(waits) == 1:
                raise subprocess.TimeoutExpired("x", timeout or 1.0)
            return -9

        def kill(self):
            self.killed = True

    stdio.proc = proc = Proc()
    stdio.close()
    assert proc.killed and len(waits) == 2


def test_persistent_client_reaps_an_exited_daemon():
    client = mcp.PersistentClient("p", {})
    waits = []

    class Proc:
        def poll(self):
            return 0

        def wait(self):
            waits.append(True)
            return 0

    client._proc = Proc()
    client.__exit__(None, None, None)
    assert waits == [True] and client._proc is None

    class Running(Proc):
        def poll(self):
            return None

    running = Running()
    client._proc = running
    client._reap()
    assert client._proc is running and waits == [True]


def test_http_media_type_is_case_insensitive(monkeypatch):
    class Response:
        headers: ClassVar[dict[str, str]] = {"Content-Type": "Text/Event-Stream"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def __iter__(self):
            return iter([b'data: {"jsonrpc":"2.0","id":1,"result":{"tools":[]}}\n', b"\n"])

        def read(self):
            return b""

    class Opener:
        def open(self, req, timeout=None):
            return Response()

    monkeypatch.setattr(mcp, "_OPENER", Opener())
    client = mcp.Http({"url": "https://example.test/mcp"})
    client._post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert next(iter(client.inbox))["result"] == {"tools": []}
