"""Plan-limit readers for the services that can report them (Codex/Claude-style app servers and npm install)."""

import io
import json
import subprocess

import pytest

from fhl import limits


class FakeProc:
    def __init__(self, stdout_lines):
        self.stdin = io.StringIO()
        self.stdout = io.StringIO("".join(line + "\n" for line in stdout_lines))
        self.killed = False
        self.waited = False

    def kill(self):
        self.killed = True

    def wait(self):
        self.waited = True


def test_find_codex_prefers_path_then_known_install_locations(tmp_path, monkeypatch):
    monkeypatch.setattr(limits.shutil, "which", lambda name: "/usr/bin/codex" if name == "codex" else None)
    assert limits.find_codex() == "/usr/bin/codex"

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(limits.shutil, "which", lambda name: "/usr/bin/node" if name == "node" else None)
    node = tmp_path / "node"
    node.write_text("")
    codex = tmp_path / "codex"
    codex.write_text("")
    codex.chmod(0o755)
    monkeypatch.setattr(limits.os.path, "realpath", lambda p: str(node))
    assert limits.find_codex() == str(codex)

    monkeypatch.setattr(limits.os, "access", lambda p, mode: False)
    assert limits.find_codex() is None


def test_find_npm_uses_path_or_the_node_sibling(tmp_path, monkeypatch):
    monkeypatch.setattr(limits.shutil, "which", lambda name: "/usr/bin/npm" if name == "npm" else None)
    assert limits.find_npm() == "/usr/bin/npm"
    monkeypatch.setattr(limits.shutil, "which", lambda name: "/usr/bin/node" if name == "node" else None)
    monkeypatch.setattr(limits.os.path, "realpath", lambda p: str(tmp_path / "node"))
    sibling = tmp_path / "npm"
    sibling.write_text("")
    sibling.chmod(0o755)
    assert limits.find_npm() == str(sibling)
    sibling.unlink()
    assert limits.find_npm() is None


def test_install_codex_handles_missing_npm_timeouts_errors_and_results(monkeypatch):
    monkeypatch.setattr(limits, "find_npm", lambda: None)
    assert limits.install_codex() == {
        "ok": False,
        "detail": "npm was not found. Install Node.js first, then try again.",
    }

    monkeypatch.setattr(limits, "find_npm", lambda: "/usr/bin/npm")

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs.get("timeout", 1))

    monkeypatch.setattr(limits.subprocess, "run", timeout)
    assert limits.install_codex() == {"ok": False, "detail": "The installation did not finish in time."}

    def fail(*args, **kwargs):
        raise OSError("cannot run npm")

    monkeypatch.setattr(limits.subprocess, "run", fail)
    assert limits.install_codex() == {"ok": False, "detail": "cannot run npm"}

    monkeypatch.setattr(
        limits.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(
            a[0], 0, stdout="", stderr="one\ntwo\nthree\nfour\nfive\nsix\nseven"
        ),
    )
    monkeypatch.setattr(limits, "find_codex", lambda: "/usr/bin/codex")
    got = limits.install_codex()
    assert got == {"ok": True, "detail": "two\nthree\nfour\nfive\nsix\nseven"}

    monkeypatch.setattr(
        limits.subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 1, stdout="failed output", stderr=""),
    )
    assert limits.install_codex() == {"ok": False, "detail": "failed output"}


def test_rpc_exchanges_json_lines_and_kills_the_server(monkeypatch):
    proc = FakeProc(
        [
            json.dumps({"id": 0, "result": {"ok": True}}),
            "not json",
            json.dumps({"id": 1, "result": {"answer": 1}}),
            json.dumps({"id": 2, "result": {"answer": 2}}),
        ]
    )
    seen = []
    monkeypatch.setattr(limits.subprocess, "Popen", lambda command, **kw: (seen.append((command, kw)), proc)[1])
    result = limits._rpc(["/bin/codex", "app-server"], [("first", {"x": 1}), ("second", None)], 3)
    assert result == [{"id": 1, "result": {"answer": 1}}, {"id": 2, "result": {"answer": 2}}]
    assert seen[0][0] == ["/bin/codex", "app-server"]
    sent = [json.loads(line) for line in proc.stdin.getvalue().splitlines()]
    assert sent[0]["method"] == "initialize"
    assert sent[1] == {"method": "initialized"}
    assert sent[2] == {"id": 1, "method": "first", "params": {"x": 1}}
    assert sent[3] == {"id": 2, "method": "second"}
    assert proc.killed and proc.waited


def test_rpc_reports_a_server_that_ends_without_answering(monkeypatch):
    proc = FakeProc([])
    monkeypatch.setattr(limits.subprocess, "Popen", lambda *a, **kw: proc)
    with pytest.raises(OSError, match="closed before it answered"):
        limits._rpc(["codex"], [], 1)


def test_codex_windows_clamps_and_skips_bad_entries():
    snapshot = {
        "primary": {"usedPercent": 150, "windowDurationMins": 300, "resetsAt": 123.5},
        "secondary": {"usedPercent": -4, "windowDurationMins": -1, "resetsAt": 0},
        "tertiary": "ignored",
    }
    assert limits._codex_windows(snapshot) == [
        {"id": "primary", "used_percent": 100.0, "minutes": 300, "resets_at": 123.5},
        {"id": "secondary", "used_percent": 0.0, "minutes": None, "resets_at": None},
    ]
    assert limits._codex_windows({}) == []


@pytest.mark.parametrize("case", ["missing", "oserror", "signed_out", "error", "empty", "fallback", "ok"])
def test_chatgpt_reports_each_state(monkeypatch, case):
    monkeypatch.setattr(limits, "find_npm", lambda: "/usr/bin/npm")
    if case == "missing":
        monkeypatch.setattr(limits, "find_codex", lambda: None)
        got = limits.chatgpt()
        assert got["state"] == "missing" and got["can_install"] is True
        return
    monkeypatch.setattr(limits, "find_codex", lambda: "/usr/bin/codex")
    if case == "oserror":
        monkeypatch.setattr(limits, "_rpc", lambda *a: (_ for _ in ()).throw(OSError("boom")))
        got = limits.chatgpt()
        assert got["state"] == "error" and got["detail"] == "boom"
        return
    if case in ("signed_out", "error", "empty"):
        error = (
            {"message": "401 Unauthorized\nsecond line"}
            if case == "signed_out"
            else ({"message": "other failure"} if case == "error" else None)
        )
        payload = {"error": error} if error is not None else {"result": {"rateLimits": {"planType": "plus"}}}
        monkeypatch.setattr(limits, "_rpc", lambda *a: [{"result": {}}, payload])
        got = limits.chatgpt()
        if case == "signed_out":
            assert got["state"] == "signed_out" and got["detail"] == "401 Unauthorized"
        elif case == "error":
            assert got["state"] == "error" and got["detail"] == "other failure"
        else:
            assert got["state"] == "error" and got["detail"] == "Codex returned no limits for this account."
        return
    snapshot = {"planType": "plus", "primary": {"usedPercent": 25, "windowDurationMins": 300, "resetsAt": 99}}
    if case == "fallback":
        limits_payload = {"result": {"rateLimits": snapshot}}
    else:
        limits_payload = {"result": {"rateLimitsByLimitId": {"codex": snapshot}}}
    monkeypatch.setattr(limits, "_rpc", lambda *a: [{"result": {}}, limits_payload])
    got = limits.chatgpt()
    assert got["state"] == "ok" and got["plan"] == "plus"
    assert got["windows"] == [{"id": "primary", "used_percent": 25.0, "minutes": 300, "resets_at": 99.0}]


def test_read_caches_by_service_and_install_clears_the_cache(monkeypatch):
    calls = []
    now = [1000.0]
    monkeypatch.setattr(limits, "_cache", {})
    monkeypatch.setattr(limits.time, "time", lambda: now[0])
    monkeypatch.setitem(limits.READERS, "demo", lambda: (calls.append(1), {"state": "ok"})[1])
    monkeypatch.setitem(limits.INSTALLERS, "demo", lambda: (calls.append("install"), {"ok": True})[1])
    assert limits.read("unknown") is None
    assert limits.install("unknown") == {"ok": False, "detail": "Nothing to install for this service."}
    first = limits.read("demo")
    assert first is not None and first["checked"] == 1000.0 and calls == [1]
    assert limits.read("demo") == first and calls == [1]
    now[0] = 1011.0
    cached = limits.read("demo")
    assert cached is not None and cached["checked"] == 1000.0 and calls == [1]
    now[0] = 1061.0
    refreshed = limits.read("demo")
    assert refreshed is not None and refreshed["checked"] == 1061.0 and calls == [1, 1]
    forced = limits.read("demo", fresh=True)
    assert forced is not None and forced["checked"] == 1061.0 and calls == [1, 1, 1]
    assert limits.install("demo") == {"ok": True} and calls[-1] == "install"
    again = limits.read("demo")
    assert again is not None and again["checked"] == 1061.0 and calls.count(1) == 4


def test_find_codex_without_node_checks_the_known_places(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(limits.shutil, "which", lambda name: None)
    assert limits.find_codex() is None


def test_rpc_ignores_json_lines_that_are_not_a_matching_reply(monkeypatch):
    proc = FakeProc(
        [
            json.dumps({"id": 0, "result": {}}),
            json.dumps(["list"]),
            json.dumps({"id": 5}),
            json.dumps({"id": 1, "result": 1}),
        ]
    )
    monkeypatch.setattr(limits.subprocess, "Popen", lambda *a, **kw: proc)
    assert limits._rpc(["/bin/codex"], [("first", None)], 3) == [{"id": 1, "result": 1}]
