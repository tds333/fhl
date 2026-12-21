"""Every model picker shares safe errors and short, offline discovery requests."""

import argparse
import inspect
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import pytest

from fhl import cli
from fhl import config as fhl_config
from fhl.runtime import auth

PRIVATE = "fixture-private-response"

@pytest.fixture
def model_service():
    release = threading.Event()
    paths = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            srv = cast(Any, self.server)
            paths.append(self.path)
            if srv.silent:
                release.wait(15)
                return
            data = json.dumps({"type": "error", "error": {
                "type": "authentication_error", "message": PRIVATE}}).encode()
            self.send_response(srv.status, PRIVATE)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    config = cast(Any, server)
    config.status = 401
    config.silent = False
    config.base = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        assert all(path.startswith("/v1/models") for path in paths), paths

def command():
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
    return subprocess.run([sys.executable, "-m", "fhl", "models"],
                          capture_output=True, text=True, env=env, timeout=12, check=False)

def test_chatgpt_cli_bounds_signin_and_model_requests(monkeypatch, capsys):
    fhl_config.write_settings({"provider": "openai-responses", "auth": "chatgpt"})
    calls = []

    def record(name, original, result):
        def wrapped(*args, **kwargs):
            bound = inspect.signature(original).bind(*args, **kwargs)
            bound.apply_defaults()
            calls.append((name, bound.arguments["timeout"]))
            return result
        return wrapped

    monkeypatch.setattr(auth.Store, "has_login", lambda self: True)
    monkeypatch.setattr(auth.Store, "access_token", record("token", auth.Store.access_token, "fixture-only"))
    monkeypatch.setattr(auth, "list_models", record("list", auth.list_models, []))
    monkeypatch.setattr(fhl_config, "refresh_models", record("metadata", fhl_config.refresh_models, []))
    assert cli.cmd_models(argparse.Namespace(provider=None, sync=False)) == 0
    assert calls == [("token", 60), ("list", 5), ("metadata", 5)]
    assert not capsys.readouterr().err

