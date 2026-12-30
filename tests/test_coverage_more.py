"""Offline tests for error paths in CLI, catalog, MCP, and attachments."""

import contextlib
import fcntl
from types import SimpleNamespace

import pytest

from fhl import cli, config, mcp, mcp_oauth, style, terminal_theme, tui
from fhl.runtime import auth, imagefiles


def test_startup_picker_refreshes_and_closes_terminal_theme(monkeypatch):
    import prompt_toolkit.input
    import prompt_toolkit.output

    events = []
    inp = SimpleNamespace(raw_mode=lambda: contextlib.nullcontext())
    out = object()
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(config, "load_settings", dict)
    monkeypatch.setattr(prompt_toolkit.input, "create_input", lambda: inp)
    monkeypatch.setattr(prompt_toolkit.output, "create_output", lambda: out)
    monkeypatch.setattr(tui, "redraw_questions", lambda: events.append("redraw"))
    monkeypatch.setattr(style, "terminal_background", None)

    class Theme:
        def __init__(self, pt_input, pt_output, changed):
            assert pt_input is inp and pt_output is out
            self.changed = changed

        def set_auto(self, enabled):
            events.append(("auto", enabled))

        def refresh(self):
            self.changed("dark")

        def close(self):
            events.append("close")

    def select(title, rows, **kwargs):
        assert title == "Choose" and rows == [("one", "")]
        assert kwargs["input"] is inp and kwargs["output"] is out
        assert kwargs["style"].get_attrs_for_style_str("") is not None
        return 0

    monkeypatch.setattr(terminal_theme, "TerminalTheme", Theme)
    monkeypatch.setattr(tui, "select", select)
    assert cli.startup_select("Choose", [("one", "")]) == 0
    assert events == [("auto", True), "redraw", "close"]


def test_cli_login_reports_stdio_and_oauth_errors(monkeypatch, capsys):
    assert cli.main(["mcp", "add", "local", "--", "fake-command"]) == 0
    assert cli.main(["mcp", "login", "local"]) == 2
    assert "not reached over HTTP" in capsys.readouterr().err
    assert cli.main(["mcp", "add", "remote", "--url", "https://example.test/mcp"]) == 0
    monkeypatch.setattr(mcp_oauth, "login", lambda *a, **kw: (_ for _ in ()).throw(mcp_oauth.OAuthError("offline")))
    assert cli.main(["mcp", "login", "remote"]) == 1
    assert "remote: offline" in capsys.readouterr().err


def test_http_reports_oauth_failure_after_unauthorized_response(monkeypatch):
    transport = mcp.Http({"url": "https://example.test/mcp"}, "docs")
    monkeypatch.setattr(
        transport, "_post", lambda message: (_ for _ in ()).throw(mcp.McpError("unauthorized", 401, "Bearer"))
    )
    monkeypatch.setattr(mcp_oauth, "renew", lambda *a, **kw: (_ for _ in ()).throw(mcp_oauth.OAuthError("offline")))
    with pytest.raises(mcp.McpError, match="Could not refresh the sign-in: offline"):
        transport.send({"method": "initialize"})


def test_second_daemon_exits_when_lock_is_already_held():
    spec = {"command": "unused"}
    path = mcp._socket_path("docs", spec)
    lock = auth.data_home() / "mcp" / f"{path.stem}.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert mcp.serve_daemon("docs", spec) == 0
    assert not path.exists()


def test_catalog_background_failure_to_save_retry_marker_is_silent(monkeypatch):
    monkeypatch.setattr(config, "CATALOG_AUTO", True)
    monkeypatch.setattr(config, "_catalog_job", None)
    monkeypatch.setattr(config, "catalog_due", lambda: True)
    monkeypatch.setattr(config, "sync_catalog", lambda **kw: 0)
    monkeypatch.setattr(config, "_atomic_write_json", lambda *a: (_ for _ in ()).throw(OSError("read only")))
    job = config.sync_catalog_later()
    assert job is not None
    job.join(timeout=5)
    assert not job.is_alive()


@pytest.mark.parametrize(("efforts", "expected"), [(["none"], "none"), (["persistent"], "high")])
def test_effort_fallback_when_no_fixed_level_is_offered(efforts, expected):
    assert config.fit_effort("high", efforts) == expected


def test_capture_freezes_pending_anthropic_inline_image_and_rejects_bad_data(tmp_path):
    import base64

    from test_anthropic_images import PNG

    agent = SimpleNamespace(h=tmp_path, cfg={}, provider=SimpleNamespace(name="anthropic"))
    image = lambda data: {
        "role": "user",
        "content": [
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(data).decode()},
            }
        ],
    }
    valid = imagefiles.capture(agent, image(PNG))
    assert valid[0]["content"][0]["source"]["url"].startswith("fhl-image:")
    invalid = imagefiles.capture(agent, image(b"not an image"))
    assert invalid[0]["content"][0]["text"] == "[harness] image not sent: invalid or oversized image attachment."


def test_price_picker_shows_missing_for_invalid_catalog_values(monkeypatch):
    from fhl import ui

    monkeypatch.setitem(ui.PRICING, "coverage-test", {"input": float("nan"), "output": -1})
    assert ui.standard_prices(["coverage-test"]) == {"coverage-test": ["—", "—"]}


def test_rewind_beyond_visible_users_keeps_timeline():
    from fhl.export import after_rewinds

    entries = [{"kind": "user", "text": "hello"}, {"kind": "rewind", "users": 10}]
    assert list(after_rewinds(entries)) == [entries[0]]


def test_image_candidate_skips_embedded_image_extension():
    from fhl.inputs import _iter_image_candidates

    assert list(_iter_image_candidates("file.pngx.png")) == [("file.pngx.png", True)]


def test_capture_leaves_non_base64_pending_image_unchanged(tmp_path):
    agent = SimpleNamespace(h=tmp_path, cfg={}, provider=SimpleNamespace(name="anthropic"))
    pending = {"role": "user", "content": [{"type": "image", "source": None}]}
    assert imagefiles.capture(agent, pending) == [pending]


def test_prune_reasoning_ignores_removed_items_not_in_the_transcript():
    from fhl.runtime.providers import Responses

    items = [{"type": "reasoning", "id": "retained"}]
    transformations = [{"type": "reasoning", "id": "already-gone", "action": "removed"}]
    assert Responses.prune_transformations(items, transformations) == 0
    assert items == [{"type": "reasoning", "id": "retained"}]


def test_submit_preserves_prior_session_if_setup_fails(tmp_path):
    from test_agent_edges import real_agent

    _, agent = real_agent(tmp_path)
    original = dict(agent.meta)
    agent.sync = lambda: (_ for _ in ()).throw(ValueError("setup failed"))
    with pytest.raises(ValueError, match="setup failed"):
        agent.submit("new turn")
    assert agent.meta == original


def test_persistent_turn_stops_if_transcript_edit_changes_deadline(tmp_path):
    from test_agent_edges import real_agent

    _, agent = real_agent(tmp_path, reasoning_effort="persistent")
    deadline = {"type": "reasoning_deadline", "deadline": "2026-12-29T00:00:00Z"}
    agent.items = [deadline]
    agent.load_transcript_if_edited = lambda **kw: agent.items.clear()
    status, summary = agent.run_turn(interactive=False)
    assert status == "error"
    assert "edited transcript changed the Persistent deadline" in summary


def test_daemon_cleanup_survives_lock_close_error(monkeypatch, tmp_path):
    import builtins

    lockfiles = []

    class LockFile:
        def __init__(self, path, mode):
            self.file = builtins.open(path, mode)  # noqa: SIM115  (daemon owns the lock until cleanup)
            self.closes = 0
            lockfiles.append(self)

        def fileno(self):
            return self.file.fileno()

        def close(self):
            self.closes += 1
            self.file.close()
            raise OSError("close failed")

    class Client:
        def __init__(self, *args):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    sock = tmp_path / "daemon.sock"
    monkeypatch.setattr(mcp, "_socket_path", lambda *a: sock)
    monkeypatch.setattr(mcp, "open", LockFile, raising=False)
    monkeypatch.setattr(mcp, "Client", Client)
    assert mcp.serve_daemon("docs", {}, idle_s=0) == 0
    assert lockfiles[0].closes >= 1
    assert not sock.exists()


def test_compaction_does_not_duplicate_a_retained_persistent_deadline(tmp_path, monkeypatch):
    from fakes import FakeResponses, say
    from test_compaction import history
    from test_persistent import DEADLINE, native

    server = FakeResponses([[say("checkpoint")]])
    try:
        home, mod = native(
            tmp_path,
            monkeypatch,
            server.url,
            compaction={"enabled": True, "threshold_tokens": 2000, "keep_recent_tokens": 200},
        )
        agent = mod.Agent(home)
        agent.start()
        agent.items = [*history(), DEADLINE]
        agent.save_transcript()
        assert agent.compact_context(force=True)
        assert agent.items.count(DEADLINE) == 1
        assert agent.items[-1] == DEADLINE
    finally:
        server.close()
