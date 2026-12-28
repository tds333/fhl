"""Agent lifecycle helpers: cancellation, inbox, config reload, metadata, failure text and main."""

import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from fhl.runtime import agent, providers


def bare_agent(**attrs):
    obj: Any = object.__new__(agent.Agent)
    obj._cancel_lock = threading.Lock()
    obj._cancel = threading.Event()
    obj._proc = None
    obj._resp = None
    obj._abort = None
    obj._inbox = []
    obj._inbox_lock = threading.Lock()
    obj._steer = None
    obj._last_wire = None
    obj._flocked = False
    obj.log_dir = Path("/tmp")
    obj.meta = {"turn": 1, "cost_usd": 0, "model_calls": 0, "tool_calls": 0, "crashes": 0}
    obj.cfg = {}
    obj.login_hint = "`fhl login`"
    for key, value in attrs.items():
        setattr(obj, key, value)
    return obj


def test_cancel_abort_and_observe_errors(monkeypatch):
    called = []
    obj = bare_agent()
    obj._cancel.set()
    obj._set_abort(lambda: called.append("abort"))
    assert called == ["abort"]

    def broken_abort():
        called.append("broken")
        raise RuntimeError("display gone")

    obj._set_abort(broken_abort)

    monkeypatch.setattr(agent.os, "killpg", lambda pid, sig: (_ for _ in ()).throw(ProcessLookupError()))
    obj._proc = SimpleNamespace(pid=1)
    obj._resp = SimpleNamespace(close=lambda: (_ for _ in ()).throw(RuntimeError("close failed")))
    obj._abort = lambda: (_ for _ in ()).throw(ValueError("abort failed"))
    obj.cancel()
    assert obj._cancel.is_set()

    obj._abort = None
    obj._resp = SimpleNamespace(
        fp=SimpleNamespace(
            raw=SimpleNamespace(_sock=SimpleNamespace(shutdown=lambda how: (_ for _ in ()).throw(RuntimeError())))
        ),
        close=lambda: (_ for _ in ()).throw(RuntimeError("close failed")),
    )
    obj.cancel()

    observer = SimpleNamespace(observer=lambda kind, data: (_ for _ in ()).throw(RuntimeError("observer failed")))
    agent.Agent.observe(cast(Any, observer), "x", y=1)


def test_unqueue_inbox_cases():
    obj = bare_agent()
    obj._inbox = [("a", []), ("a", [{"type": "image"}]), ("b", [])]
    assert agent.Agent.unqueue(obj, "a") is True
    assert obj._inbox == [("a", []), ("b", [])]
    obj._steer = lambda text: None
    assert agent.Agent.unqueue(obj, "a") is False
    assert agent.Agent.unqueue(obj, "missing") is False
    obj._inbox = [("a", [{"type": "image"}])]
    assert agent.Agent.unqueue(obj, "a") is True


def test_sessionconfig_path_prefers_new_then_legacy(tmp_path):
    from fhl.runtime import sessionconfig

    assert sessionconfig.path(tmp_path) == tmp_path / "session_config.json"
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    assert sessionconfig.path(tmp_path) == tmp_path / "config.json"
    (tmp_path / "session_config.json").write_text("{}", encoding="utf-8")
    assert sessionconfig.path(tmp_path) == tmp_path / "session_config.json"
    assert sessionconfig.write_path(tmp_path) == tmp_path / "session_config.json"


def test_load_config_writes_session_config_name_when_missing(tmp_path):
    obj = bare_agent(h=tmp_path, notes=[], state_dir=tmp_path / ".state", transcript_sha="abc")
    obj.load_config()
    assert (tmp_path / "session_config.json").is_file()
    assert not (tmp_path / "config.json").exists()


def test_load_config_reads_legacy_name_and_prefers_the_new_one(tmp_path):
    obj = bare_agent(h=tmp_path, notes=[], state_dir=tmp_path / ".state", transcript_sha="abc")
    (tmp_path / "config.json").write_text(json.dumps({"model": "legacy"}), encoding="utf-8")
    obj.load_config()
    assert obj.cfg["model"] == "legacy"
    (tmp_path / "session_config.json").write_text(json.dumps({"model": "new"}), encoding="utf-8")
    obj.load_config()
    assert obj.cfg["model"] == "new"


def test_load_config_and_sync_variants(tmp_path, monkeypatch):
    obj = bare_agent(h=tmp_path, notes=[], state_dir=tmp_path / ".state", transcript_sha="abc")
    (tmp_path / "session_config.json").write_text("[]", encoding="utf-8")
    obj.cfg = {"keep": True}
    obj.load_config()
    assert "session_config.json must be a JSON object" in obj.notes[-1]

    (tmp_path / "session_config.json").write_text(json.dumps({"progress_updates": "yes"}), encoding="utf-8")
    obj.load_config()
    assert "progress_updates must be true or false" in obj.notes[-1]
    (tmp_path / "session_config.json").write_text(json.dumps({"compaction": {"enabled": "bad"}}), encoding="utf-8")
    obj.load_config()
    assert "session_config.json is not valid JSON" in obj.notes[-1]
    (tmp_path / "session_config.json").write_text(json.dumps({"model": "m"}), encoding="utf-8")
    obj.load_config()
    assert obj.cfg["model"] == "m"

    obj.state_dir.mkdir()
    (obj.state_dir / "meta.json").write_text(json.dumps({"transcript_sha": "other"}), encoding="utf-8")
    (tmp_path / "transcript.json").write_text("{}", encoding="utf-8")
    assert obj.sync() is False
    (tmp_path / "transcript.json").unlink()
    assert obj.sync() is False

    data = b'{"items": []}'
    (tmp_path / "transcript.json").write_bytes(data)
    (obj.state_dir / "meta.json").write_text(json.dumps({"transcript_sha": agent.sha(data)}), encoding="utf-8")
    loaded = []
    obj.load_state = lambda: loaded.append(True)
    obj.context_est = 5
    assert obj.sync() is True
    assert loaded == [True] and obj.context_est is None


def test_failure_text_large_rate_limit_and_detail(tmp_path, monkeypatch):
    monkeypatch.setattr(agent._providers, "api_key_env", lambda cfg, prov: "KEY")
    obj = bare_agent(cfg={"api_base": "https://host.example/v1", "model": "m"}, meta={"auth": "api_key"})
    obj.provider = SimpleNamespace(name=providers.RESPONSES)
    exc = cast(Any, SimpleNamespace(status=413, body="too large", code=None, retried_s=0))
    text = agent.Agent.failure_text(obj, exc)
    assert "too large" in text and "HTTP 413" in text
    exc = cast(Any, SimpleNamespace(status=429, body="slow down", code=None, retried_s=12))
    text = agent.Agent.failure_text(obj, exc)
    assert "limiting requests" in text and "after retrying" in text
    text = agent.Agent.failure_text(obj, agent.ModelError(401, "unauthorised"))
    assert "did not accept the API key" in text

    assert agent.error_detail('{"error": {"code": 1}, "detail": "outer"}') == "outer"
    assert agent._innermost("prefix {broken") == "prefix {broken"
    assert (
        agent._innermost('prefix {"error": {"message": "no details"}}') == 'prefix {"error": {"message": "no details"}}'
    )
    out = []
    agent._edit_tokens(42, out)
    assert out == [("o", "42")]


def test_agent_main_error_handling(tmp_path, monkeypatch):
    class Busy:
        state_loaded = False

        def __init__(self, *a):
            self.state_dir = tmp_path
            self.meta = {"crashes": 0}

        def log(self, text):
            self.logged = text

        def run(self):
            raise agent.SessionBusy("busy")

    monkeypatch.setattr(agent, "Agent", Busy)
    assert agent.main() == 2

    class Crash(Busy):
        def run(self):
            raise RuntimeError("boom")

        def save_transcript(self, good=True):
            raise RuntimeError("disk")

        def save_meta(self):
            raise RuntimeError("disk")

    monkeypatch.setattr(agent, "Agent", Crash)
    assert agent.main() == 1
    assert (tmp_path / "last_error.txt").read_text().startswith("Traceback")
