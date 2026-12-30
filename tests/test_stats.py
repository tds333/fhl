"""Usage statistics across fhl, Codex and Claude Code local logs."""

import json
import os
import time

import pytest

from fhl import stats
from fhl.runtime.agent import PRICING


def test_estimate_prices_known_and_gateway_models_and_ignores_unknown():
    pr = PRICING["gpt-6.1-sol"]
    expected = (
        850_000 * pr["input"]
        + 100_000 * pr["cached_input"]
        + 50_000 * pr.get("cache_write", pr["input"])
        + 10_000 * pr["output"]
    )
    assert stats.estimate("gpt-6.1-sol", 1_000_000, 100_000, 50_000, 10_000) == pytest.approx(expected)
    assert stats.estimate("gw-gpt-6-astra", 1_000_000, 0, 0, 0) == pytest.approx(
        1_000_000 * PRICING["gpt-6-astra"]["input"]
    )
    assert stats.estimate("no-such-model", 100, 0, 0, 0) is None
    assert stats.estimate(None, 100, 0, 0, 0) is None


def test_totals_add_tracks_priced_and_unpriced_usage():
    totals = stats.Totals()
    totals.add("one", "gpt-6.1-sol", 2, 1000, 100, 50, 20, cost=1.5)
    totals.add("one", "unknown-model", 1, 2000, 10, 5, 30)
    assert totals.sessions == {"one"}
    assert (totals.calls, totals.input, totals.cached, totals.written, totals.output) == (3, 3000, 110, 55, 50)
    assert totals.cost == pytest.approx(1.5)
    assert totals.unpriced == 2000


def test_lines_skips_invalid_json_and_missing_files(tmp_path):
    path = tmp_path / "log.jsonl"
    path.write_text('{"a": 1}\nnot json\n{"b": 2}\n', encoding="utf-8")
    assert list(stats._lines(path)) == [{"a": 1}, {"b": 2}]
    assert list(stats._lines(tmp_path / "missing.jsonl")) == []


def test_fhl_collects_sessions_with_prices_and_unknown_models(tmp_path, monkeypatch):
    good = tmp_path / "good"
    good.mkdir()
    (good / "session_config.json").write_text(json.dumps({"model": "gpt-6.1-sol"}), encoding="utf-8")
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "session_config.json").write_text("{broken", encoding="utf-8")
    sessions = [
        {"id": "old", "updated": 5, "meta": {}, "path": good},
        {
            "id": "good",
            "updated": 50,
            "path": good,
            "meta": {
                "model_calls": 3,
                "input_tokens": 1000,
                "cached_tokens": 100,
                "cache_write_tokens": 50,
                "output_tokens": 20,
                "cost_usd": 1.25,
                "cost_known": True,
            },
        },
        {
            "id": "priced-elsewhere",
            "updated": 50,
            "path": good,
            "meta": {"model_calls": 1, "input_tokens": 100, "output_tokens": 10, "cost_usd": 9.0, "cost_known": False},
        },
        {"id": "bad", "updated": 50, "path": bad, "meta": {"input_tokens": 500, "cost_known": False}},
    ]
    monkeypatch.setattr(stats.session, "all_sessions", lambda: sessions)
    by: dict[str, stats.Totals] = {}
    stats.fhl(30, by)
    assert set(by) == {"fhl|gpt-6.1-sol", "fhl|None"}
    known = by["fhl|gpt-6.1-sol"]
    assert known.sessions == {"good", "priced-elsewhere"}
    assert (known.calls, known.input, known.cached, known.written, known.output) == (4, 1100, 100, 50, 30)
    estimate = stats.estimate("gpt-6.1-sol", 100, 0, 0, 10)
    assert estimate is not None and known.cost == pytest.approx(1.25 + estimate)
    assert by["fhl|None"].unpriced == 500


def test_fhl_reads_a_legacy_config_json(tmp_path, monkeypatch):
    d = tmp_path / "legacy"
    d.mkdir()
    (d / "config.json").write_text(json.dumps({"model": "gpt-6.1-sol"}), encoding="utf-8")
    sessions = [
        {
            "id": "legacy",
            "updated": 50,
            "path": d,
            "meta": {"model_calls": 1, "input_tokens": 100, "output_tokens": 10, "cost_usd": 0.0, "cost_known": True},
        }
    ]
    monkeypatch.setattr(stats.session, "all_sessions", lambda: sessions)
    by: dict[str, stats.Totals] = {}
    stats.fhl(30, by)
    assert set(by) == {"fhl|gpt-6.1-sol"}


def test_codex_reads_latest_token_count_and_skips_old_files(tmp_path):
    root = tmp_path / "sessions"
    root.mkdir()
    recent = root / "rollout-recent.jsonl"
    events = [
        {"type": "turn_context", "payload": {"model": "gpt-5-codex"}},
        {
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {
                        "input_tokens": 100,
                        "cached_input_tokens": 10,
                        "cache_write_input_tokens": 5,
                        "output_tokens": 20,
                    }
                },
            },
        },
        {
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {
                        "input_tokens": 500,
                        "cached_input_tokens": 50,
                        "cache_write_input_tokens": 25,
                        "output_tokens": 80,
                    }
                },
            },
        },
        {"type": "event_msg", "payload": {"type": "token_count", "info": None}},
    ]
    recent.write_text("\n".join(json.dumps(e) for e in events) + "\nnot json\n", encoding="utf-8")
    old = root / "rollout-old.jsonl"
    old.write_text(json.dumps(events[0]) + "\n", encoding="utf-8")
    stamp = time.time() - 10 * 86400
    os.utime(old, (stamp, stamp))
    by: dict[str, stats.Totals] = {}
    stats.codex(time.time() - 86400, by, root=root)
    key = "Codex|gpt-5-codex"
    assert set(by) == {key}
    t = by[key]
    assert t.sessions == {"rollout-recent"}
    assert (t.calls, t.input, t.cached, t.written, t.output) == (2, 500, 50, 25, 80)


def test_claude_code_deduplicates_messages_and_combines_cache_tokens(tmp_path):
    root = tmp_path / "projects"
    project = root / "project"
    project.mkdir(parents=True)
    log = project / "session.jsonl"
    entries = [
        {"type": "user", "message": {"usage": {"input_tokens": 999}}},
        {
            "type": "assistant",
            "requestId": "r1",
            "message": {
                "id": "m1",
                "model": "claude-opus-5-5",
                "usage": {
                    "input_tokens": 100,
                    "cache_read_input_tokens": 20,
                    "cache_creation_input_tokens": 30,
                    "output_tokens": 40,
                },
            },
        },
        {
            "type": "assistant",
            "requestId": "r1",
            "message": {
                "id": "m1",
                "model": "claude-opus-5-5",
                "usage": {
                    "input_tokens": 100,
                    "cache_read_input_tokens": 20,
                    "cache_creation_input_tokens": 30,
                    "output_tokens": 40,
                },
            },
        },
        {
            "type": "assistant",
            "requestId": "r2",
            "message": {
                "id": "m2",
                "model": "claude-opus-5-5",
                "usage": {
                    "input_tokens": 10,
                    "cache_read_input_tokens": 2,
                    "cache_creation_input_tokens": 3,
                    "output_tokens": 4,
                },
            },
        },
    ]
    log.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
    by: dict[str, stats.Totals] = {}
    stats.claude_code(time.time() - 60, by, root=root)
    t = by["Claude Code|claude-opus-5-5"]
    assert t.sessions == {"session"}
    assert (t.calls, t.input, t.cached, t.written, t.output) == (2, 165, 22, 33, 44)


def test_collect_sums_all_sources_and_report_groups_or_splits_by_model(monkeypatch):
    monkeypatch.setattr(
        stats,
        "fhl",
        lambda since, out: out.setdefault("fhl|m1", stats.Totals()).add(
            "s1", "m1", 1, 1_000_000, 500_000, 0, 100_000, cost=2.0
        ),
    )
    monkeypatch.setattr(
        stats,
        "codex",
        lambda since, out: out.setdefault("Codex|m2", stats.Totals()).add(
            "s2", "m2", 2, 500_000, 0, 0, 50_000, cost=None
        ),
    )
    monkeypatch.setattr(
        stats,
        "claude_code",
        lambda since, out: out.setdefault("Claude Code|m3", stats.Totals()).add(
            "s3", "m3", 3, 250_000, 0, 0, 25_000, cost=1.0
        ),
    )
    got = stats.collect(1)
    assert set(got) == {"fhl|m1", "Codex|m2", "Claude Code|m3"}
    rows = stats.report(got, by_model=True)
    assert len(rows) == 4
    assert rows[0].startswith("") and "input" in rows[0]
    assert all(row.startswith(("fhl · m1", "Codex · m2", "Claude Code · m3")) for row in rows[1:])
    # Report by tool merges models; an unpriced model adds the marker; zero input shows "-".
    merged: dict[str, stats.Totals] = {}
    merged.setdefault("fhl|a", stats.Totals()).add("s1", "a", 1, 100, 0, 0, 10, cost=1.0)
    merged.setdefault("fhl|b", stats.Totals()).add("s2", "b", 1, 50, 0, 0, 5)
    grouped = stats.report(merged, by_model=False)
    assert len(grouped) == 2 and " + unpriced" in grouped[1]
    empty = stats.report({"fhl|x": stats.Totals()}, by_model=True)
    assert " - " in empty[1] and "$0.00" in empty[1]


def test_codex_skips_files_without_usage_and_claude_skips_old_files(tmp_path):
    codex_root = tmp_path / "codex"
    codex_root.mkdir()
    (codex_root / "rollout-empty.jsonl").write_text(
        json.dumps({"type": "turn_context", "payload": {"model": "m"}}) + "\n", encoding="utf-8"
    )
    by: dict[str, stats.Totals] = {}
    stats.codex(0, by, root=codex_root)
    assert by == {}

    claude_root = tmp_path / "claude"
    project = claude_root / "project"
    project.mkdir(parents=True)
    log = project / "old.jsonl"
    log.write_text(
        json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 1}}}) + "\n", encoding="utf-8"
    )
    stamp = time.time() - 100
    os.utime(log, (stamp, stamp))
    stats.claude_code(time.time() - 10, by, root=claude_root)
    assert by == {}


def test_codex_and_claude_stats_skip_non_object_jsonl_lines(tmp_path):
    codex_root = tmp_path / "codex"
    codex_root.mkdir()
    (codex_root / "rollout-1.jsonl").write_text(
        "\n".join(
            [
                "null",
                "[1]",
                "42",
                json.dumps({"type": "turn_context", "payload": []}),
                json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": []}}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    claude_root = tmp_path / "claude"
    (claude_root / "p").mkdir(parents=True)
    (claude_root / "p" / "s.jsonl").write_text(
        "\n".join(
            [
                "null",
                "[1]",
                json.dumps({"type": "assistant", "message": "text"}),
                json.dumps({"type": "assistant", "message": {"usage": []}}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    by = {}
    stats.codex(0, by, root=codex_root)
    stats.claude_code(0, by, root=claude_root)
    assert by == {}


def test_codex_stats_ignore_a_non_object_total_token_usage(tmp_path):
    root = tmp_path / "codex"
    root.mkdir()
    (root / "rollout-1.jsonl").write_text(
        json.dumps(
            {
                "type": "event_msg",
                "payload": {"type": "token_count", "info": {"total_token_usage": "bad"}},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    by = {}
    stats.codex(0, by, root=root)
    assert by == {}
