"""Keep-alive connections reused between API calls (standard library only).

Every request used to build a urllib opener that sent `Connection: close`, so each model call, token refresh and
cache keep-alive paid for a new DNS lookup, TCP connection and TLS handshake. Connections are pooled per (scheme,
host) and reused only after a response body was read to its end and the server did not signal that it would close.
CONNECT tunnels (HTTPS through a proxy) are not pooled.
"""

import atexit
import hashlib
import http.client
import os
import select
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from .tcp import connect_tcp

IDLE_TTL_S = 300.0
MAX_IDLE_PER_ORIGIN = 4
DRAIN_TIMEOUT_S = 0.1
DRAIN_MAX_BYTES = 65536

_PoolKey = tuple[Any, ...]
_idle: dict[_PoolKey, list[tuple[float, Any]]] = {}
_lock = threading.Lock()


def close_idle() -> None:
    """Close every idle pooled connection."""
    with _lock:
        entries = list(_idle.values())
        _idle.clear()
    for conns in entries:
        for _since, conn in conns:
            _close_quietly(conn)


atexit.register(close_idle)


def _close_quietly(conn: Any) -> None:
    try:
        conn.close()
    except Exception:  # noqa: BLE001, S110
        pass


def _usable(conn: Any) -> bool:
    sock = conn.sock
    if sock is None:
        return False
    try:
        readable, _, _ = select.select([sock], [], [], 0)
    except OSError, ValueError:
        return False
    return not readable


def _sweep_locked(now: float) -> list[Any]:
    expired: list[Any] = []
    for key, entries in list(_idle.items()):
        kept = []
        for since, conn in entries:
            if now - since > IDLE_TTL_S:
                expired.append(conn)
            else:
                kept.append((since, conn))
        if kept:
            _idle[key] = kept
        else:
            del _idle[key]
    return expired


def _take(key: _PoolKey) -> Any:
    now = time.monotonic()
    expired: list[Any] = []
    conn = None
    with _lock:
        expired = _sweep_locked(now)
        entries = _idle.get(key)
        while entries:
            _since, candidate = entries.pop()
            if _usable(candidate):
                conn = candidate
                break
            expired.append(candidate)
        if entries is not None and not entries:
            _idle.pop(key, None)
    for stale in expired:
        _close_quietly(stale)
    return conn


def _put(key: _PoolKey, conn: Any) -> None:
    now = time.monotonic()
    expired: list[Any] = []
    with _lock:
        expired = _sweep_locked(now)
        entries = _idle.setdefault(key, [])
        if len(entries) >= MAX_IDLE_PER_ORIGIN or not _usable(conn):
            expired.append(conn)
        else:
            entries.append((now, conn))
        if not entries:
            _idle.pop(key, None)
    for stale in expired:
        _close_quietly(stale)


def drain(response: Any) -> None:
    """Read a finished response body to its end so its connection can be pooled.

    Stream readers stop at the last event, before the body's end marker; without this the connection is incomplete
    and is discarded. Bounded in time and bytes so a server that keeps sending after the last event cannot hold up
    the next call; an unfinished body simply leaves the connection unpoolable."""
    if response.isclosed() or getattr(response, "will_close", True):
        return
    conn = getattr(response, "_conn", None)
    sock = getattr(conn, "sock", None)
    if sock is None:
        return
    try:
        old_timeout = sock.gettimeout()
    except OSError:
        return
    deadline = time.monotonic() + DRAIN_TIMEOUT_S
    total = 0
    try:
        while total < DRAIN_MAX_BYTES and not response.isclosed():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(remaining)
            chunk = response.read1(min(8192, DRAIN_MAX_BYTES - total))
            if not chunk:
                break
            total += len(chunk)
    except OSError, http.client.HTTPException, ValueError:
        pass
    finally:
        try:
            sock.settimeout(old_timeout)
        except OSError:
            pass


class _KeepAliveResponse(http.client.HTTPResponse):
    """Returns its connection to the pool once the response was read to its end."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._conn: Any = None
        self._pool_key: _PoolKey | None = None
        self._chunked_done = False
        super().__init__(*args, **kwargs)

    def _get_chunk_left(self) -> int | None:
        left = http.client.HTTPResponse._get_chunk_left(self)  # ty: ignore[missing-attribute]
        if left is None and self.chunked:
            self._chunked_done = True
        return left

    def _body_complete(self) -> bool:
        if self.chunked:
            return self._chunked_done
        return self.length == 0

    def close(self) -> None:
        try:
            super().close()
        finally:
            self._recycle()

    def _recycle(self) -> None:
        conn, key = self._conn, self._pool_key
        self._conn = None
        if conn is None:
            return
        if key is not None and not self.will_close and conn.sock is not None and self._body_complete():
            _put(key, conn)
        else:
            _close_quietly(conn)


class _ConnMixin:
    response_class = _KeepAliveResponse

    def _configure(self, track: Callable[[Any], Any] | None, check_cancel: Callable[[], None] | None) -> None:
        self._track = track
        self._check_cancel = check_cancel
        self._pool_key: _PoolKey | None = None
        self._raw_tracked: Any = None
        self._create_connection = self._new_sock

    def _new_sock(self, address: Any, timeout: Any, source_address: Any = None) -> Any:
        sock = connect_tcp(address, timeout, source_address, check_cancel=self._check_cancel)
        if self._track and getattr(self, "_tunnel_host", None):
            # A proxy CONNECT runs on the raw socket, before TLS can wrap (and detach) it.
            self._raw_tracked = sock = self._track(sock)
        return sock

    def _connected(self) -> None:
        # Track only the socket that does the I/O: TLS detaches the TCP socket it wraps, so registering it early
        # would leave a dead handle and call track twice. A tunnel's raw socket was already tracked above.
        sock = self.sock
        if self._track and sock is not None and sock is not self._raw_tracked:
            self.sock = self._track(sock)

    def getresponse(self) -> Any:
        response: Any = super().getresponse()  # ty: ignore[missing-attribute]
        response._conn = self
        response._pool_key = self._pool_key
        return response


class _PooledHTTPConnection(_ConnMixin, http.client.HTTPConnection):
    def __init__(
        self,
        host: str,
        *,
        timeout: Any,
        track: Callable[[Any], Any] | None,
        check_cancel: Callable[[], None] | None,
    ) -> None:
        super().__init__(host, timeout=timeout)
        self._configure(track, check_cancel)

    def connect(self) -> None:
        super().connect()
        self._connected()


class _PooledHTTPSConnection(_ConnMixin, http.client.HTTPSConnection):
    def __init__(
        self,
        host: str,
        *,
        timeout: Any,
        track: Callable[[Any], Any] | None,
        check_cancel: Callable[[], None] | None,
        context: Any = None,
    ) -> None:
        super().__init__(host, timeout=timeout, context=context)
        self._configure(track, check_cancel)

    def connect(self) -> None:
        super().connect()
        self._connected()


class _HandlerMixin:
    scheme = "http"
    track: Callable[[Any], Any] | None = None
    check_cancel: Callable[[], None] | None = None

    def _open(self, req: urllib.request.Request, conn_class: type, context: Any = None, tls_id: Any = None) -> Any:
        host = req.host
        if not host:
            raise urllib.error.URLError("no host given")
        headers = dict(req.unredirected_hdrs)
        headers.update(req.headers)
        headers = {name.title(): val for name, val in headers.items()}
        tunnel = getattr(req, "_tunnel_host", None)
        tunnel_headers: dict[str, str] = {}
        proxy_auth = None
        if tunnel:
            proxy_auth = headers.pop("Proxy-Authorization", None)
            if proxy_auth is not None:
                tunnel_headers["Proxy-Authorization"] = proxy_auth
            # A tunnel is only good for the same proxy, target, TLS setup and proxy credentials.
            proxy_id = hashlib.sha256(proxy_auth.encode()).hexdigest() if proxy_auth else None
            key: _PoolKey | None = (
                self.scheme,
                host,
                tls_id,
                tunnel,
                getattr(req, "_tunnel_port", None),
                proxy_id,
            )
        elif issubclass(conn_class, http.client.HTTPSConnection):
            key = (self.scheme, host, tls_id)
        else:
            key = (self.scheme, host)
        for attempt in range(2):
            conn = _take(key) if key is not None and attempt == 0 else None
            reused = conn is not None
            try:
                if conn is None:
                    kwargs: dict[str, Any] = {
                        "timeout": req.timeout,
                        "track": self.track,
                        "check_cancel": self.check_cancel,
                    }
                    if issubclass(conn_class, http.client.HTTPSConnection):
                        kwargs["context"] = context
                    conn = conn_class(host, **kwargs)
                    conn.set_debuglevel(getattr(self, "_debuglevel", 0))
                    if tunnel:
                        # http.client refuses set_tunnel once the socket exists; a reused connection already has it.
                        conn.set_tunnel(tunnel, headers=tunnel_headers)
                else:
                    conn.timeout = req.timeout
                    conn._track = self.track
                    conn._check_cancel = self.check_cancel
                    if conn.sock is not None:
                        timeout = (
                            req.timeout
                            if req.timeout is None or isinstance(req.timeout, (int, float))
                            else socket.getdefaulttimeout()
                        )
                        conn.sock.settimeout(timeout)
                        if self.track:
                            self.track(conn.sock)
                conn._pool_key = key
            except OSError as err:
                if conn is not None:
                    _close_quietly(conn)
                raise urllib.error.URLError(err) from None
            except BaseException:
                if conn is not None:
                    _close_quietly(conn)
                raise
            try:
                try:
                    conn.request(
                        req.get_method(),
                        req.selector,
                        req.data,
                        headers,
                        encode_chunked=req.has_header("Transfer-encoding"),
                    )
                except OSError as err:
                    raise urllib.error.URLError(err) from None
                response = conn.getresponse()
            except BaseException as exc:
                _close_quietly(conn)
                if reused and attempt == 0 and isinstance(exc, (OSError, http.client.HTTPException)):
                    continue
                raise
            response.url = req.get_full_url()
            response.msg = response.reason
            return response
        raise AssertionError("unreachable")  # pragma: no cover


class HTTPHandler(_HandlerMixin, urllib.request.HTTPHandler):
    scheme = "http"

    def __init__(
        self, *, track: Callable[[Any], Any] | None = None, check_cancel: Callable[[], None] | None = None
    ) -> None:
        super().__init__()
        self.track = track
        self.check_cancel = check_cancel

    def http_open(self, req: urllib.request.Request) -> Any:
        return self._open(req, _PooledHTTPConnection)


class HTTPSHandler(_HandlerMixin, urllib.request.HTTPSHandler):
    scheme = "https"

    def __init__(
        self,
        *,
        track: Callable[[Any], Any] | None = None,
        check_cancel: Callable[[], None] | None = None,
        context: Any = None,
    ) -> None:
        super().__init__(context=context)
        self.track = track
        self.check_cancel = check_cancel
        self._provided_context = context

    def https_open(self, req: urllib.request.Request) -> Any:
        context = getattr(self, "_context", None)
        if self._provided_context is not None:
            tls_id: Any = self._provided_context
        else:
            # urllib creates a fresh default context per handler; key by what defines it instead.
            tls_id = (
                "default",
                os.environ.get("SSL_CERT_FILE"),
                os.environ.get("SSL_CERT_DIR"),
                getattr(ssl, "_create_default_https_context", None),
            )
        return self._open(req, _PooledHTTPSConnection, context=context, tls_id=tls_id)


def handlers(
    *, track: Callable[[Any], Any] | None = None, check_cancel: Callable[[], None] | None = None
) -> tuple[HTTPHandler, HTTPSHandler]:
    """An HTTP and an HTTPS handler sharing the idle connection pool."""
    return HTTPHandler(track=track, check_cancel=check_cancel), HTTPSHandler(track=track, check_cancel=check_cancel)
