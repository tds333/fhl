"""MCP protocol framing, socket calls and result helpers."""

import io
import queue
import urllib.error
from collections import deque
from types import SimpleNamespace
from typing import Any, cast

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

    monkeypatch.setattr(mcp, "_sock_call", lambda *a, **k: (_ for _ in ()).throw(mcp.McpError("stale")))
    monkeypatch.setattr(mcp.subprocess, "Popen", lambda *a, **k: calls.append(a))
    client = Ensure("p", {})
    with pytest.raises(mcp.McpError, match="did not start"):
        client._ensure()
    assert calls and not sock.exists()
