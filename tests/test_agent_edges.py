"""Focused branch coverage for agent bookkeeping, retries, compaction and bash tool edges."""

import base64
import json
import subprocess
import time
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fakes import load_runtime, make_session, say
from test_agent_lifecycle import bare_agent

from fhl.runtime import agent


def real_agent(tmp_path, name="s", **config):
    base = tmp_path / name
    base.mkdir(parents=True, exist_ok=True)
    h = make_session(base, "https://example.invalid/v1", auth="none", **config)
    mod = load_runtime(h)
    obj = mod.Agent(h)
    obj.log_to_stderr = False
    obj.start()
    return mod, obj


def response(*items, **extra):
    return {
        "output": list(items),
        "status": "completed",
        "usage": {"input_tokens": 10, "output_tokens": 2},
        **extra,
    }


def test_models_json_and_cached_pricing_branches(tmp_path, monkeypatch):
    path = tmp_path / "models.json"
    path.write_text(json.dumps({"schema": 1}), encoding="utf-8")
    agent._models_json.cache_clear()
    assert agent._models_json(str(path)) is None
    path.write_text(json.dumps({"schema": 2, "services": {}}), encoding="utf-8")
    agent._models_json.cache_clear()
    assert agent._models_json(str(path)) == {"schema": 2, "services": {}}

    from fhl.runtime import auth

    cache = auth.cache_home() / "models.json"
    cache.write_text(
        json.dumps(
            {
                "schema": 2,
                "services": {
                    "a": {"models": {"alias": "not-a-dict", "m": {"pricing": {"input": 1}}}},
                    "b": {"models": {"m": {"pricing": {"input": 1}}}},
                },
                "catalog": {"services": {"host": {"m": {"pricing": {"input": 2}}}}},
            }
        ),
        encoding="utf-8",
    )
    agent._models_json.cache_clear()
    assert agent.cached_pricing("m") == {"input": 1}
    assert agent.cached_pricing("m", api_base="https://host/v1") == {"input": 2}
    assert agent.cached_pricing("alias", api_base="https://host/v1") is None
    agent._models_json.cache_clear()


def test_image_part_image_size_and_error_detail_edges():
    assert agent.image_part(b"not an image") is None
    head = b"\xff\xd8\xff\xe0\x00\x02" + b"\x00" * 8
    size = agent.image_size(base64.b64encode(head).decode())
    assert "w" not in size and "h" not in size
    assert agent.error_detail('{"error": {}}') == '{"error": {}}'
    assert agent.error_detail('{"error": 42}') == '{"error": 42}'
    assert agent.error_detail("<title>Oops</title>") == "Oops"


def test_agent_init_falls_back_when_the_user_name_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(agent.getpass, "getuser", lambda: (_ for _ in ()).throw(RuntimeError("no user")))
    obj = agent.Agent(tmp_path / "session")
    assert obj.user == "the current user"


def test_switch_api_rejects_unconvertible_and_closes_the_old_provider(tmp_path, monkeypatch):
    closed = []
    obj = bare_agent(
        h=tmp_path,
        items=[],
        cfg={"model": "old-model", "api_format": "old"},
        provider=SimpleNamespace(name="old"),
        request_ends=[],
        meta={},
        notes=[],
        edited_pending=True,
    )
    obj.load_transcript_if_edited = lambda when="": None
    monkeypatch.setattr(agent._images, "capture", lambda a: [])
    monkeypatch.setattr(agent._providers, "convert", lambda items, old, new: None)
    with pytest.raises(ValueError, match="cannot move from old"):
        obj.switch_api("new-model", "new")

    class OldProvider:
        name = "old"

        def close(self):
            closed.append(True)

    obj.provider = OldProvider()
    monkeypatch.setattr(agent._providers, "convert", lambda items, old, new: [])
    monkeypatch.setattr(
        agent._providers, "get", lambda name: SimpleNamespace(name=name, image_part="an input_image part")
    )
    obj.load_prompt = lambda: None
    obj.journal = lambda *a, **k: None
    obj.save_transcript = lambda: None
    obj.save_meta = lambda: None
    ws_closed = []

    class WS:
        def close(self):
            ws_closed.append(True)

    obj._ws_off, obj._no_stream_options = True, True
    obj._ws_conn = ("url", {}, WS(), 0.0)
    obj.switch_api("new-model", "new")
    assert closed == [True] and obj.cfg["model"] == "new-model"
    assert obj._ws_off is False and obj._no_stream_options is False
    assert obj._ws_conn is None and ws_closed == [True]


def test_save_transcript_without_provider_and_recover_turn_nonmatching_outputs(tmp_path):
    state = tmp_path / ".state"
    state.mkdir()
    obj = bare_agent(
        h=tmp_path,
        items=[],
        meta={},
        state_dir=state,
        edited_pending=False,
        transcript_sha="",
        saved_len=0,
        saved_bytes=0,
    )
    obj.save_transcript()
    assert json.loads((tmp_path / "transcript.json").read_text()) == {"items": []}

    out_dir = tmp_path / "outputs"
    out_dir.mkdir()
    (out_dir / "t003_c1.txt").write_text("x")
    (out_dir / "notes.txt").write_text("x")
    obj.out_dir = out_dir
    obj.log_dir = tmp_path / "log"
    obj.log_dir.mkdir()
    assert obj._recover_turn() == 3


def test_steered_keeps_messages_that_were_not_queued(tmp_path):
    picked = []
    obj = bare_agent(_inbox=[], observer=None, journal=lambda *a, **k: picked.append((a, k)))
    obj.steered(["missing"])
    assert picked and picked[0][1] == {"text": "missing", "queued": True, "steered": True}


def test_agent_send_request_gives_up_after_a_network_error_without_wait(tmp_path):
    obj = bare_agent(
        cfg={"api_base": "https://example.invalid/v1"},
        _response_started=False,
        _retry_waited=0.0,
        _cancel=__import__("threading").Event(),
    )
    obj._check_cancel = lambda: None
    obj.log = lambda msg: None
    obj._retry_limit = lambda key: 2
    obj._send_once = lambda token, kind: (_ for _ in ()).throw(ConnectionError("offline"))
    obj._backoff = lambda *a, **k: False
    with pytest.raises(agent.ModelError):
        obj._send_request("tok", "api_key")


def test_call_model_auth_error_retry_and_stream_terminal_paths(tmp_path, monkeypatch):
    mod, obj = real_agent(tmp_path, "auth-retry")
    obj._sleep = lambda seconds: None
    monkeypatch.setattr(mod.random, "uniform", lambda a, b: 1.0)
    state = {"auth": 0}

    def credentials(force_refresh=False):
        state["auth"] += 1
        if state["auth"] <= 2:
            raise mod._auth.AuthError("expired token")
        return "tok", "api_key"

    obj.credentials = credentials
    object.__setattr__(obj.provider, "send", lambda agent, token, kind: response(say("ok")))
    assert obj.call_model()["output"][0]["type"] == "message"

    mod2, obj2 = real_agent(tmp_path, "overloaded")
    obj2.credentials = lambda force_refresh=False: ("tok", "api_key")
    mod2.provider_error = None

    def send_failure(agent, token, kind):
        raise mod2.StreamFailure("server_overloaded", json.dumps({"error": {"code": "server_overloaded"}}))

    monkeypatch.setattr(obj2.provider, "send", send_failure)
    with pytest.raises(mod2.ModelError):
        obj2.call_model()

    mod3, obj3 = real_agent(tmp_path, "local-refused")
    obj3.cfg["api_base"] = "http://127.0.0.1:9/v1"
    obj3.credentials = lambda force_refresh=False: ("tok", "api_key")
    obj3._send_request = lambda token, kind: (_ for _ in ()).throw(ConnectionRefusedError("Connection refused"))
    with pytest.raises(mod3.ModelError, match="127.0.0.1"):
        obj3.call_model()

    mod4, obj4 = real_agent(tmp_path, "auth-giveup", stream_max_retries=1)
    obj4._sleep = lambda seconds: None
    obj4.credentials = lambda force_refresh=False: (_ for _ in ()).throw(mod4._auth.AuthError("expired"))
    with pytest.raises(mod4.ModelError):
        obj4.call_model()


def test_call_model_websocket_fallback_and_normal_backoff_stops(tmp_path, monkeypatch):
    mod, obj = real_agent(tmp_path, "ws-stop", stream_max_retries=0)
    obj.credentials = lambda force_refresh=False: ("tok", "api_key")
    obj._last_transport = "websocket"
    obj._ws_off = False
    obj._backoff = lambda *a, **k: False

    def send_rate(agent, token, kind):
        agent._last_transport = "websocket"
        raise mod.StreamFailure("overloaded", json.dumps({"error": {"code": "overloaded"}}), 0.5)

    monkeypatch.setattr(obj.provider, "send", send_rate)
    with pytest.raises(mod.ModelError):
        obj.call_model()

    mod2, obj2 = real_agent(tmp_path, "normal-stop", stream_max_retries=2)
    obj2.credentials = lambda force_refresh=False: ("tok", "api_key")
    obj2._backoff = lambda *a, **k: False

    def send_cut(agent, token, kind):
        raise mod2.StreamInterrupted("cut")

    monkeypatch.setattr(obj2.provider, "send", send_cut)
    with pytest.raises(mod2.ModelError):
        obj2.call_model()


def test_compact_context_skips_empty_task_and_rejects_tiny_window(tmp_path, monkeypatch):
    from test_compaction import agent as compaction_agent

    a, mod = compaction_agent(tmp_path / "empty")
    with monkeypatch.context() as patch:
        patch.setattr(
            mod._compaction, "prepare", lambda items, keep: {"history": [], "previous": "", "prefix": [], "kept": []}
        )
        assert a.compact_context(force=True) is False

    b, _ = compaction_agent(tmp_path / "tiny")
    b.cfg["context_window"] = 1200
    assert b.compact_context(force=True) is False
    records = [json.loads(line) for line in (b.log_dir / "journal.jsonl").read_text().splitlines()]
    failed = [r for r in records if r.get("kind") == "compaction_failed"]
    assert failed and "not enough context space" in failed[-1]["error"]


def test_tool_bash_timeout_validation_and_kill_errors(tmp_path, monkeypatch):
    mod, obj = real_agent(tmp_path, "bash-edges")
    bad = obj.tool_bash({"command": "echo hi", "timeout_s": "soon"}, 1)
    assert "timeout_s must be a number" in bad

    class Proc:
        pid = 12345

        def __init__(self, waits):
            self.waits = list(waits)
            self.returncode = 0

        def wait(self, timeout=None):
            action = self.waits.pop(0) if self.waits else 0
            if isinstance(action, BaseException):
                raise action
            return action

        def poll(self):
            return None

    out_file = {"stdout": None}

    def popen(*args, **kwargs):
        out_file["stdout"] = kwargs.get("stdout")
        return out_file["proc"]

    monkeypatch.setattr(agent.subprocess, "Popen", popen)

    obj._cancel.set()
    out_file["proc"] = Proc([0])
    monkeypatch.setattr(agent.os, "killpg", lambda pid, sig: (_ for _ in ()).throw(ProcessLookupError()))
    with pytest.raises(mod.Cancelled):
        obj.tool_bash({"command": "echo hi"}, 1)
    obj._cancel.clear()

    out_file["proc"] = Proc([KeyboardInterrupt(), 0])
    with pytest.raises(KeyboardInterrupt):
        obj.tool_bash({"command": "echo hi"}, 2)

    out_file["proc"] = Proc([subprocess.TimeoutExpired("cmd", 1), 0])
    result = obj.tool_bash({"command": "echo hi"}, 3)
    assert "killed after" in result

    obj.post_bash_hook = lambda cmd, rc, dur: (_ for _ in ()).throw(RuntimeError("hook failed"))
    out_file["proc"] = Proc([0])
    assert "exit 0" in obj.tool_bash({"command": "echo hi"}, 4)

    def big_popen(*args, **kwargs):
        stream = kwargs.get("stdout")
        assert stream is not None
        stream.write(b"x" * 5_000_000)
        return Proc([0])

    obj.cfg["tool_output_max_chars"] = 10_000_000
    monkeypatch.setattr(agent.subprocess, "Popen", big_popen)
    big = obj.tool_bash({"command": "big"}, 5)
    assert "bytes omitted here" in big


def test_wait_command_breaks_on_finished_process_and_refresh_failure(tmp_path):
    messages = []

    class Proc:
        def __init__(self, waits, poll):
            self.waits = list(waits)
            self._poll = poll

        def wait(self, timeout=None):
            action = self.waits.pop(0)
            if isinstance(action, BaseException):
                raise action
            return action

        def poll(self):
            return self._poll

    def make_obj():
        obj = bare_agent(
            cfg={"cache_keepalive_s": 1},
            meta={"last_context_tokens": 1000, "cost_usd": 0.0},
            _last_wire={"wire": True},
            _last_cache_tokens=1000,
            _cache_t0=time.monotonic() - 0.5,
            _cancel=__import__("threading").Event(),
        )
        obj._rates = lambda tokens: {"cached_input": 1, "cache_write": 3}
        obj.log = lambda text: messages.append(text)
        return obj

    obj = make_obj()
    proc = Proc([subprocess.TimeoutExpired("cmd", 1), 0], poll=0)
    assert agent.Agent._wait_command(obj, cast(Any, proc), 10) == 0

    obj = make_obj()
    obj._refresh_cache = lambda p, d: (_ for _ in ()).throw(RuntimeError("refresh failed"))
    proc = Proc([subprocess.TimeoutExpired("cmd", 1), 0], poll=None)
    assert agent.Agent._wait_command(obj, cast(Any, proc), 10) == 0
    assert obj._last_wire is None and messages


def test_refresh_cache_without_a_token_and_session_lock_without_fcntl(tmp_path, monkeypatch):
    journal = []
    accounts = []
    obj = bare_agent(
        _last_wire={"wire": True},
        provider=SimpleNamespace(keepalive=lambda *a: None),
        journal=lambda *a, **k: journal.append((a, k)),
        account=lambda *a, **k: accounts.append((a, k)),
        _cancel=__import__("threading").Event(),
        _cache_t0=0.0,
    )
    obj.credentials = lambda force_refresh=False: (None, "none")
    agent.Agent._refresh_cache(obj, cast(Any, SimpleNamespace(poll=lambda: None)), time.monotonic() + 5)
    assert journal and journal[-1][1]["ok"] is False and not accounts

    monkeypatch.setattr(agent, "fcntl", None)
    with agent.Agent._session_lock(cast(Any, SimpleNamespace())):
        pass


def test_start_closes_a_previous_provider(tmp_path, monkeypatch):
    closed = []
    obj = agent.Agent(tmp_path / "start")
    obj.provider = SimpleNamespace(close=lambda: closed.append(True))
    monkeypatch.setattr(agent._providers, "get", lambda name: SimpleNamespace(name="new", image_part="an image"))
    monkeypatch.setattr(agent, "src_hash", lambda path: "hash")
    obj.start()
    assert closed == [True] and obj.provider.name == "new"


def test_run_turn_repairs_unpaired_calls_and_reports_context_window(tmp_path):
    mod, obj = real_agent(tmp_path, "repair")
    obj.items = [{"type": "function_call", "call_id": "c1", "name": "bash", "arguments": "{}"}]
    calls = iter(
        [
            mod.ModelError(400, '{"error": "No tool output found for function call c1"}'),
            response(say("done")),
        ]
    )

    def call_model():
        value = next(calls)
        if isinstance(value, Exception):
            raise value
        return value

    obj.call_model = call_model
    assert obj.run_turn() == ("done", "done")

    mod2, obj2 = real_agent(tmp_path, "window")
    obj2.cfg["context_window"] = 1000
    obj2.call_model = lambda: (_ for _ in ()).throw(mod2.ModelError(400, "context window is too small"))
    status, message = obj2.run_turn()
    assert status == "context_full" and "of 1,000" in message


def test_run_turn_journals_transformations_and_invalid_tool_arguments(tmp_path):
    _mod, obj = real_agent(tmp_path, "invalid-args")
    bad_call = {"type": "function_call", "id": "fc1", "call_id": "c1", "name": "bash", "arguments": "{bad"}
    first = response(bad_call, input_transformations=[{"type": "deleted"}])
    second = response(say("done"))
    calls = iter([first, second])

    def call_model():
        value = next(calls)
        if isinstance(value, Exception):
            raise value
        return value

    obj.call_model = call_model
    assert obj.run_turn() == ("done", "done")
    records = [json.loads(line) for line in (obj.log_dir / "journal.jsonl").read_text().splitlines()]
    assert any(r.get("kind") == "input_transformations" for r in records)
    tool = next(r for r in records if r.get("kind") == "tool_call")
    assert tool["args"] == "{}"


def test_main_reraises_system_exit_and_survives_save_failures(tmp_path, monkeypatch):
    class Exiting:
        def run(self):
            raise SystemExit(7)

    monkeypatch.setattr(agent, "Agent", Exiting)
    with pytest.raises(SystemExit) as exc:
        agent.main()
    assert exc.value.code == 7

    class Crash:
        state_loaded = True

        def __init__(self):
            self.state_dir = tmp_path
            self.meta = {"crashes": 0, "status": "running", "finish_summary": None}

        def log(self, text):
            self.logged = text

        def run(self):
            raise RuntimeError("boom")

        def save_transcript(self, good=True):
            raise RuntimeError("disk")

        def save_meta(self):
            raise RuntimeError("disk")

    monkeypatch.setattr(agent, "Agent", Crash)
    assert agent.main() == 1
    assert (tmp_path / "last_error.txt").read_text().startswith("Traceback")
