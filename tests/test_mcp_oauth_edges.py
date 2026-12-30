"""OAuth discovery and sign-in failures, without external services."""

import urllib.error
from unittest.mock import patch

import pytest

from fhl import mcp_oauth as oauth

URL = "https://example.test/mcp"
ISSUER = "https://example.test"


@pytest.mark.parametrize("error", [urllib.error.URLError("offline"), TimeoutError("timed out"), OSError("offline")])
def test_fetch_reports_connection_failures(error):
    with (
        patch.object(oauth._OPENER, "open", side_effect=error),
        pytest.raises(oauth.OAuthError, match="could not reach"),
    ):
        oauth._fetch(URL)


def test_challenge_rejects_a_server_that_does_not_ask_for_login(monkeypatch):
    monkeypatch.setattr(oauth, "_fetch", lambda *a, **kw: (200, {}, {}))
    with pytest.raises(oauth.OAuthError, match="HTTP 200.*does not ask for a sign-in"):
        oauth.challenge(URL)


@pytest.mark.parametrize(
    ("metadata", "message"),
    [
        ({"authorization_servers": "https://example.test"}, "expected a list"),
        ({"authorization_servers": ["https://example.test?query=1"]}, "issuer cannot contain a query"),
    ],
)
def test_discover_rejects_invalid_resource_metadata(monkeypatch, metadata, message):
    monkeypatch.setattr(oauth, "_fetch", lambda *a, **kw: (200, {}, metadata))
    with pytest.raises(oauth.OAuthError, match=message):
        oauth.discover(URL)


def test_discover_tries_fallback_metadata_and_uses_supported_scopes(monkeypatch):
    visited = []

    def fetch(url):
        visited.append(url)
        if url.endswith("oauth-protected-resource/mcp"):
            return 404, {}, None
        if url.endswith("oauth-protected-resource"):
            return 200, {}, {"authorization_servers": [ISSUER], "scopes_supported": ["read", "write"]}
        if url.endswith("oauth-authorization-server"):
            return 404, {}, None
        return (
            200,
            {},
            {"issuer": ISSUER, "authorization_endpoint": ISSUER + "/auth", "token_endpoint": ISSUER + "/token"},
        )

    monkeypatch.setattr(oauth, "_fetch", fetch)
    found = oauth.discover(URL)
    assert found["scope"] == "read write"
    assert visited == [
        ISSUER + "/.well-known/" + suffix
        for suffix in (
            "oauth-protected-resource/mcp",
            "oauth-protected-resource",
            "oauth-authorization-server",
            "openid-configuration",
        )
    ]


def test_discover_reports_missing_server_and_unsupported_pkce(monkeypatch):
    monkeypatch.setattr(oauth, "_fetch", lambda *a, **kw: (404, {}, None))
    with pytest.raises(oauth.OAuthError, match="found no OAuth server"):
        oauth.discover(URL)
    responses = iter(
        [
            (200, {}, {"authorization_servers": [ISSUER]}),
            (
                200,
                {},
                {
                    "issuer": ISSUER,
                    "authorization_endpoint": ISSUER + "/auth",
                    "token_endpoint": ISSUER + "/token",
                    "code_challenge_methods_supported": ["plain"],
                },
            ),
        ]
    )
    monkeypatch.setattr(oauth, "_fetch", lambda *a, **kw: next(responses))
    with pytest.raises(oauth.OAuthError, match="does not support PKCE with S256"):
        oauth.discover(URL)


@pytest.fixture
def login_setup(monkeypatch):
    found = {
        "issuer": ISSUER,
        "scope": "",
        "authorization_endpoint": ISSUER + "/auth?existing=1",
        "token_endpoint": ISSUER + "/token",
        "registration_endpoint": ISSUER + "/register",
    }
    monkeypatch.setattr(oauth, "discover", lambda *a: found)
    monkeypatch.setattr(oauth.secrets, "token_urlsafe", lambda n: "verifier" if n == 64 else "state")
    return found


@pytest.mark.parametrize(
    "registration", [(400, {}, {"error": "denied", "error_description": "not allowed"}), (200, {}, {}), (200, {}, None)]
)
def test_login_rejects_bad_client_registration(monkeypatch, login_setup, registration):
    monkeypatch.setattr(oauth, "_fetch", lambda *a, **kw: registration)
    with pytest.raises(oauth.OAuthError, match="client registration answered HTTP"):
        oauth.login("docs", {"url": URL}, header="", open_browser=False)
    assert oauth.entry("docs", URL) is None


def test_login_reports_missing_registration_and_listener_failure(monkeypatch, login_setup):
    login_setup["registration_endpoint"] = None
    with pytest.raises(oauth.OAuthError, match="does not allow registering a client"):
        oauth.login("docs", {"url": URL}, header="", open_browser=False)
    monkeypatch.setattr(oauth, "_CallbackServer", lambda *a: (_ for _ in ()).throw(OSError("busy")))
    with pytest.raises(oauth.OAuthError, match="could not listen"):
        oauth.login("docs", {"url": URL}, header="", open_browser=False)


@pytest.mark.parametrize(
    ("result", "message"),
    [
        (None, "no sign-in came back"),
        ({"state": "wrong", "code": "x"}, "wrong state"),
        (
            {"state": "state", "error": "denied", "error_description": "not allowed"},
            "server refused the sign-in: denied not allowed",
        ),
    ],
)
def test_login_rejects_missing_invalid_or_denied_callback(monkeypatch, login_setup, result, message):
    class Callback:
        server_address = ("127.0.0.1", 1234)

        def __init__(self, *args):
            self.result = result

        def server_close(self):
            pass

    monkeypatch.setattr(oauth, "_CallbackServer", Callback)
    with pytest.raises(oauth.OAuthError, match=message):
        oauth.login(
            "docs",
            {"url": URL, "oauth": {"client_id": "client"}},
            header="",
            timeout=0,
            open_browser=False,
            say=lambda _: None,
        )
    assert oauth.entry("docs", URL) is None


def test_login_uses_configured_secret_and_rejects_bad_token_response(monkeypatch, login_setup):
    class Callback:
        server_address = ("127.0.0.1", 1234)

        def __init__(self, *args):
            self.result = {"state": "state", "code": "code"}

        def server_close(self):
            pass

    monkeypatch.setattr(oauth, "_CallbackServer", Callback)
    requests = []
    monkeypatch.setattr(
        oauth, "_fetch", lambda url, **kw: requests.append((url, kw)) or (400, {}, {"error": "invalid_grant"})
    )
    monkeypatch.setenv("OAUTH_TEST_SECRET", "test-secret")
    with pytest.raises(oauth.OAuthError, match="token endpoint answered HTTP 400: invalid_grant"):
        oauth.login(
            "docs",
            {"url": URL, "oauth": {"client_id": "client", "client_secret": "${OAUTH_TEST_SECRET}"}},
            header="",
            open_browser=False,
            say=lambda _: None,
        )
    assert requests[0][1]["form"]["client_secret"] == "test-secret"
    assert oauth.entry("docs", URL) is None


def test_refresh_connection_failure_keeps_saved_token(monkeypatch):
    saved = {
        "url": URL,
        "access_token": "old",
        "refresh_token": "refresh",
        "client_id": "client",
        "token_endpoint": ISSUER + "/token",
    }
    oauth._save({"docs": saved})
    monkeypatch.setattr(oauth, "_fetch", lambda *a, **kw: (_ for _ in ()).throw(oauth.OAuthError("offline")))
    with pytest.raises(oauth.OAuthError, match="refresh"):
        oauth.refresh("docs", URL)
    assert oauth.entry("docs", URL) == saved


def test_forget_unknown_server_preserves_other_signins():
    oauth._save({"other": {"access_token": "keep"}})
    assert oauth.forget("missing") is False
    assert oauth._load() == {"other": {"access_token": "keep"}}


@pytest.mark.parametrize("replacement", [None, {"access_token": "new", "expires_at": 2000}])
def test_access_token_rechecks_login_after_waiting_for_lock(monkeypatch, replacement):
    stale = {"access_token": "old", "expires_at": 1001}
    entries = iter([stale, replacement])
    monkeypatch.setattr(oauth, "entry", lambda *a: next(entries))
    monkeypatch.setattr(oauth.time, "time", lambda: 1000)
    assert oauth.access_token("docs", URL) == ("new" if replacement else None)


@pytest.mark.parametrize("path", ["/favicon.ico?code=x", "/callback?state=x"])
def test_callback_ignores_requests_without_a_callback_result(path):
    import threading
    import urllib.request

    server = oauth._CallbackServer(("127.0.0.1", 0), oauth._Callback)
    worker = threading.Thread(target=server.handle_request)
    worker.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}{path}", timeout=5) as response:
            assert response.status == 200
        worker.join(timeout=5)
        assert server.result is None
    finally:
        server.server_close()
        worker.join(timeout=5)


@pytest.mark.parametrize("missing", ["client_id", "token_endpoint"])
def test_refresh_without_saved_endpoint_fields_returns_none(monkeypatch, missing):
    saved = {
        "url": URL,
        "access_token": "old",
        "refresh_token": "refresh",
        "client_id": "client",
        "token_endpoint": ISSUER + "/token",
    }
    del saved[missing]
    oauth._save({"docs": saved})
    monkeypatch.setattr(oauth, "_fetch", lambda *a, **kw: pytest.fail("must not fetch"))
    assert oauth.refresh("docs", URL) is None


@pytest.mark.parametrize("status", [429, 500, 503])
def test_refresh_propagates_a_transient_http_failure(monkeypatch, status):
    saved = {
        "url": URL,
        "access_token": "old",
        "refresh_token": "refresh",
        "client_id": "client",
        "token_endpoint": ISSUER + "/token",
    }
    oauth._save({"docs": saved})
    monkeypatch.setattr(oauth, "_fetch", lambda *a, **kw: (status, {}, {"error": "temporarily_unavailable"}))
    with pytest.raises(oauth.OAuthError, match="refresh"):
        oauth.refresh("docs", URL)
    assert oauth.entry("docs", URL) == saved


def test_discover_accepts_a_null_optional_registration_endpoint(monkeypatch):
    def fetch(url):
        if "oauth-protected-resource" in url:
            return 200, {}, {"authorization_servers": [ISSUER]}
        if "oauth-protected-resource/mcp" in url:
            return 404, {}, None
        return (
            200,
            {},
            {
                "issuer": ISSUER,
                "authorization_endpoint": ISSUER + "/auth",
                "token_endpoint": ISSUER + "/token",
                "registration_endpoint": None,
            },
        )

    monkeypatch.setattr(oauth, "_fetch", fetch)
    assert oauth.discover(URL)["registration_endpoint"] is None


def test_fetch_wraps_http_client_errors():
    import http.client

    with (
        patch.object(oauth._OPENER, "open", side_effect=http.client.IncompleteRead(b"x")),
        pytest.raises(oauth.OAuthError, match="could not reach"),
    ):
        oauth._fetch(URL)
