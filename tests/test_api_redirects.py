"""An API call must use the configured endpoint, not a redirect destination."""

import urllib.error
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace

import pytest
from test_runtime import reply, serve

from fhl.runtime import anthropic, auth, providers


@pytest.fixture(scope="module")
def api():
    paths = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            paths.append(self.path)
            if self.path == "/direct":
                reply(self, 200, {"ok": True})
                return
            self.send_response(int(self.path[1:]))
            self.send_header("Location", "/direct")
            self.end_headers()

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.do_GET()

    server, url = serve(Handler)
    try:
        yield url, paths
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("request_kind", ["get", "form", "model"])
def test_api_requests_require_the_final_url(api, status, request_kind):
    url, paths = api
    agent = SimpleNamespace(cfg={}, user_agent="fhl")

    def send(path):
        if request_kind == "get":
            return auth.get_json(url + path, timeout=2)
        if request_kind == "form":
            return auth.post_form(url + path, {}, timeout=2)
        return providers._post(agent, url + path, {}, {}, None)

    assert send("/direct") == {"ok": True}
    paths.clear()
    if request_kind == "model":
        with pytest.raises(providers.HTTPStatusError) as error:
            send(f"/{status}")
        assert error.value.status == status
        assert "final API address" in error.value.body
    else:
        with pytest.raises(urllib.error.HTTPError) as error:
            send(f"/{status}")
        assert error.value.code == status
        error.value.close()
    assert paths == [f"/{status}"]


def test_anthropic_models_stops_at_redirects():
    paths = []

    class Handler(BaseHTTPRequestHandler):
        redirect = True

        def log_message(self, format, *args):
            pass

        def do_GET(self):
            paths.append(self.path)
            if Handler.redirect:
                self.send_response(307)
                self.send_header("Location", "/direct")
                self.end_headers()
                return
            reply(self, 200, {"data": []})

    server, url = serve(Handler)
    try:
        with pytest.raises(urllib.error.HTTPError) as error:
            anthropic.list_models("k", url, timeout=2)
        assert error.value.code == 307
        error.value.close()
        assert paths == ["/v1/models?limit=1000"]
        paths.clear()
        Handler.redirect = False
        assert anthropic.list_models("k", url, timeout=2) == []
        assert paths == ["/v1/models?limit=1000"]
    finally:
        server.shutdown()
        server.server_close()


def test_anthropic_messages_stop_at_redirects():
    paths = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            paths.append(self.path)
            self.send_response(307)
            self.send_header("Location", "/direct")
            self.end_headers()

    server, url = serve(Handler)
    agent = SimpleNamespace(cfg={}, user_agent="fhl")
    try:
        with pytest.raises(providers.HTTPStatusError) as error:
            providers._post(
                agent,
                anthropic.messages_url(url),
                anthropic.headers("k"),
                {"stream": True},
                lambda lines: None,
            )
        assert error.value.status == 307 and "final API address" in error.value.body
        assert paths == ["/v1/messages"]
    finally:
        server.shutdown()
        server.server_close()
