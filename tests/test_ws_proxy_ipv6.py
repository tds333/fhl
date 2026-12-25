"""An HTTP CONNECT target brackets IPv6 literals before appending the port."""

import io

import pytest

from fhl.runtime import wsclient


class ProxySocket:
    def __init__(self, response=b"HTTP/1.1 200 Connection established\r\n\r\n"):
        self.response = io.BytesIO(response)
        self.sent = b""

    def sendall(self, data):
        self.sent += data

    def recv(self, n):
        return self.response.read(n)


@pytest.mark.parametrize(
    "host, authority", [("2001:db8::1", "[2001:db8::1]:443"), ("api.example.test", "api.example.test:443")]
)
def test_proxy_connect_uses_an_unambiguous_authority(monkeypatch, host, authority):
    sock = ProxySocket()
    monkeypatch.setattr(wsclient, "_proxy_for", lambda *args: "http://proxy.example.test:8080")
    monkeypatch.setattr(wsclient, "connect_tcp", lambda *args, **kwargs: sock)
    assert wsclient._connect(host, 443, "wss", 1) is sock
    assert sock.sent.decode().splitlines()[:2] == [f"CONNECT {authority} HTTP/1.1", f"Host: {authority}"]


def test_https_proxy_reports_the_tls_socket_to_the_callback(monkeypatch):
    from types import SimpleNamespace

    raw, wrapped = ProxySocket(), ProxySocket()
    seen = []
    monkeypatch.setattr(wsclient, "_proxy_for", lambda *args: "https://user:pass@proxy.example.test:8443")
    monkeypatch.setattr(wsclient, "connect_tcp", lambda *args, **kwargs: raw)
    monkeypatch.setattr(
        wsclient.ssl,
        "create_default_context",
        lambda: SimpleNamespace(wrap_socket=lambda sock, server_hostname: wrapped),
    )
    assert wsclient._connect("api.example.test", 443, "wss", 1, seen.append) is wrapped
    assert seen == [raw, wrapped]
    assert b"Proxy-Authorization: Basic" in wrapped.sent


def test_https_proxy_without_a_callback_still_returns_the_tls_socket(monkeypatch):
    from types import SimpleNamespace

    raw, wrapped = ProxySocket(), ProxySocket()
    monkeypatch.setattr(wsclient, "_proxy_for", lambda *args: "https://proxy.example.test:8443")
    monkeypatch.setattr(wsclient, "connect_tcp", lambda *args, **kwargs: raw)
    monkeypatch.setattr(
        wsclient.ssl,
        "create_default_context",
        lambda: SimpleNamespace(wrap_socket=lambda sock, server_hostname: wrapped),
    )
    assert wsclient._connect("api.example.test", 443, "wss", 1) is wrapped
