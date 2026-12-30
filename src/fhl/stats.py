"""Token use over a period: fhl sessions, and for comparison Codex and Claude Code from their local logs.

Codex: ~/.codex/sessions/**/rollout-*.jsonl, the last `token_count` event of each rollout (cumulative usage; input
includes cached). Claude Code: ~/.claude/projects/*/*.jsonl, assistant entries' `message.usage`, deduplicated by
message ID and request ID (input excludes cache reads and writes, which are added here). Costs are estimates at API
prices from the runtime's price table; models without a price are counted but not priced.
"""

import json
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fhl import session
from fhl.runtime import sessionconfig
from fhl.runtime.agent import PRICING, base_model, cached_pricing


@dataclass
class Totals:
    sessions: set[str] = field(default_factory=set)
    calls: int = 0
    input: int = 0  # all input tokens, cached included
    cached: int = 0
    written: int = 0
    output: int = 0
    cost: float = 0.0
    unpriced: int = 0  # input tokens of models without a price

    def add(
        self,
        sid: str,
        model: str | None,
        calls: int,
        inp: int,
        cached: int,
        written: int,
        out: int,
        cost: float | None = None,
        api_base: str | None = None,
    ) -> None:
        self.sessions.add(sid)
        self.calls += calls
        self.input += inp
        self.cached += cached
        self.written += written
        self.output += out
        if cost is None:
            cost = estimate(model, inp, cached, written, out, api_base=api_base)
        if cost is None:
            self.unpriced += inp
        else:
            self.cost += cost


def estimate(
    model: str | None, inp: int, cached: int, written: int, out: int, *, api_base: str | None = None
) -> float | None:
    name = str(model or "")
    pr = PRICING.get(name) or PRICING.get(base_model(name)) or cached_pricing(name, api_base=api_base)
    if not pr:
        return None
    plain = max(inp - cached - written, 0)
    return (
        plain * pr["input"]
        + cached * pr["cached_input"]
        + written * pr.get("cache_write", pr["input"])
        + out * pr["output"]
    )


def _lines(path: Path) -> Iterable[dict[str, Any]]:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict):
                    yield event
    except OSError:
        return


def fhl(since: float, by: dict[str, Totals]) -> None:
    for s in session.all_sessions():
        if s["updated"] < since:
            continue
        m = s.get("meta") or {}
        try:
            config = json.loads(sessionconfig.path(s["path"]).read_text(encoding="utf-8"))
        except OSError, ValueError:
            config = {}
        model = config.get("model") if isinstance(config, dict) else None
        api_base = config.get("api_base") if isinstance(config, dict) else None
        cost = float(m.get("cost_usd") or 0) if m.get("cost_known", True) else None
        by.setdefault(f"fhl|{model}", Totals()).add(
            s["id"],
            model,
            int(m.get("model_calls") or 0),
            int(m.get("input_tokens") or 0),
            int(m.get("cached_tokens") or 0),
            int(m.get("cache_write_tokens") or 0),
            int(m.get("output_tokens") or 0),
            cost,
            api_base=api_base if isinstance(api_base, str) else None,
        )


def codex(since: float, by: dict[str, Totals], root: Path | None = None) -> None:
    root = root or Path.home() / ".codex" / "sessions"
    for path in root.glob("**/rollout-*.jsonl") if root.is_dir() else []:
        if path.stat().st_mtime < since:
            continue
        model, total, calls = None, None, 0
        for ev in _lines(path):
            payload = ev.get("payload")
            payload = payload if isinstance(payload, dict) else {}
            info = payload.get("info")
            if ev.get("type") == "turn_context" and payload.get("model"):
                model = payload["model"]
            elif ev.get("type") == "event_msg" and payload.get("type") == "token_count" and isinstance(info, dict):
                calls += 1
                usage = info.get("total_token_usage")
                if isinstance(usage, dict) and usage:
                    total = usage
        if isinstance(total, dict) and total:
            by.setdefault(f"Codex|{model}", Totals()).add(
                path.stem,
                model,
                calls,
                int(total.get("input_tokens") or 0),
                int(total.get("cached_input_tokens") or 0),
                int(total.get("cache_write_input_tokens") or 0),
                int(total.get("output_tokens") or 0),
            )


def claude_code(since: float, by: dict[str, Totals], root: Path | None = None) -> None:
    root = root or Path.home() / ".claude" / "projects"
    for path in root.glob("*/*.jsonl") if root.is_dir() else []:
        if path.stat().st_mtime < since:
            continue
        seen: set[tuple[Any, Any]] = set()
        for ev in _lines(path):
            msg = ev.get("message")
            msg = msg if isinstance(msg, dict) else {}
            u = msg.get("usage")
            if ev.get("type") != "assistant" or not isinstance(u, dict) or not u:
                continue
            key = (msg.get("id"), ev.get("requestId"))
            if key in seen:
                continue
            seen.add(key)
            read, written = int(u.get("cache_read_input_tokens") or 0), int(u.get("cache_creation_input_tokens") or 0)
            model = msg.get("model")
            by.setdefault(f"Claude Code|{model}", Totals()).add(
                path.stem,
                model,
                1,
                int(u.get("input_tokens") or 0) + read + written,
                read,
                written,
                int(u.get("output_tokens") or 0),
            )


def collect(days: float) -> dict[str, Totals]:
    since = time.time() - days * 86400
    by: dict[str, Totals] = {}
    fhl(since, by)
    codex(since, by)
    claude_code(since, by)
    return by


def report(by: dict[str, Totals], by_model: bool) -> list[str]:
    groups: dict[str, Totals] = {}
    for key, t in by.items():
        tool, model = key.split("|", 1)
        name = f"{tool} · {model}" if by_model else tool
        g = groups.setdefault(name, Totals())
        g.sessions |= t.sessions
        for f in ("calls", "input", "cached", "written", "output", "cost", "unpriced"):
            setattr(g, f, getattr(g, f) + getattr(t, f))
    width = max([len(n) for n in groups] + [8])
    rows = [f"{'':{width}}  sessions   calls     input  cached    output  est. cost at API prices"]
    for name, g in sorted(groups.items(), key=lambda kv: -kv[1].input):
        cached = f"{100 * g.cached / g.input:.0f}%" if g.input else "-"
        cost = f"${g.cost:,.2f}" + (" + unpriced" if g.unpriced else "")
        rows.append(
            f"{name:{width}}  {len(g.sessions):>8}  {g.calls:>6}  {g.input / 1e6:>7.2f}M  {cached:>6}  "
            f"{g.output / 1e6:>7.3f}M  {cost}"
        )
    return rows
