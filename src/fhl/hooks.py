"""Human-side lifecycle hooks, configured only in ~/.config/fhl/config.json (never from a repository).

Hooks let the person wire notifications, audit logs or policy checks without changing the model's tools or prompt:

    {"hooks": {
        "pre_bash":  [{"command": "~/.config/fhl/hooks/check.sh", "timeout_s": 10}],
        "post_bash": ["~/.config/fhl/hooks/log.sh"],
        "post_turn": ["~/.config/fhl/hooks/notify.sh"]
    }}

Each hook receives a JSON event object on stdin. A non-zero exit from `pre_bash` blocks the command and returns its
stderr (or stdout) to the model as the refusal reason; other hooks are observational and never fail a turn.
fhl waits for the hook command itself; processes it starts in the background keep running after it exits.
"""

import json
import os
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from fhl import config as fhl_config

EVENTS = ("on_session_start", "on_session_end", "pre_bash", "post_bash", "post_turn")
DEFAULT_TIMEOUT_S = 15.0
MAX_TIMEOUT_S = 120.0


def _clamp_timeout(raw: Any) -> float:
    try:
        value = float(raw)
    except TypeError, ValueError:
        return DEFAULT_TIMEOUT_S
    return max(1.0, min(value, MAX_TIMEOUT_S))


def _specs(raw: Any, event: str) -> list[dict[str, Any]]:
    if not isinstance(raw, dict):
        return []
    entries = raw.get(event)
    if isinstance(entries, (str, dict)):
        entries = [entries]
    if not isinstance(entries, list):
        return []
    out: list[dict[str, Any]] = []
    for item in entries:
        if isinstance(item, str) and item.strip():
            out.append({"command": item.strip(), "timeout_s": DEFAULT_TIMEOUT_S})
        elif isinstance(item, dict) and isinstance(item.get("command"), str) and item["command"].strip():
            t = _clamp_timeout(item.get("timeout_s", DEFAULT_TIMEOUT_S))
            out.append({"command": item["command"].strip(), "timeout_s": t})
    return out


def configured(event: str) -> list[dict[str, Any]]:
    """Hook specs for *event* from user config.json: [{"command": str, "timeout_s": float}, ...]."""
    return _specs(fhl_config.load_settings().get("hooks"), event)


def _read_stream(stream: Any, *, strip: bool = True) -> str:
    """Read up to 64 KiB from a temporary file stream."""
    try:
        stream.seek(0)
        text = stream.read(64 * 1024).decode("utf-8", "replace")
        return text.strip() if strip else text
    except OSError:
        return ""


def _run_shell_json(
    command: str, payload: dict[str, Any], timeout_s: float, cwd: Path | None = None
) -> tuple[int, str, str]:
    """Run *command* with *payload* JSON on stdin via temporary files so background children never stall EOF."""
    body = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    # Files, not pipes: run() waits for EOF on captured pipes, which a background process the hook started
    # keeps open long after the hook itself exited, so the hook would be waited on until its timeout.
    with tempfile.TemporaryFile() as stdin, tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        stdin.write(body)
        stdin.seek(0)
        proc = subprocess.Popen(
            command,
            shell=True,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            cwd=str(cwd) if cwd and cwd.is_dir() else None,
            start_new_session=True,
        )
        try:
            returncode = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
            raise
        return returncode, _read_stream(stdout, strip=False), _read_stream(stderr, strip=True)


def run_event(
    event: str,
    payload: dict[str, Any],
    cwd: Path | None = None,
    *,
    blocking: bool = False,
    specs: list[dict[str, Any]] | None = None,
) -> str | None:
    """Run all hooks for *event* (*specs*, or the configured ones). When *blocking* is True, the first non-zero exit
    returns its reason."""
    if specs is None:
        specs = configured(event)
    if not specs:
        return None
    full_payload = {"event": event, **payload}
    for spec in specs:
        try:
            returncode, out, err = _run_shell_json(spec["command"], full_payload, spec["timeout_s"], cwd=cwd)
            reason = (err or out.strip())[:1000] if blocking and returncode != 0 else ""
        except subprocess.TimeoutExpired:
            if blocking:
                return f"hook timed out after {spec['timeout_s']:g}s"
            continue
        except OSError as exc:
            if blocking:
                return f"hook could not run ({exc})"
            continue
        if blocking and returncode != 0:
            return reason or f"hook exited with status {returncode}"
    return None


def attach(agent: Any, session_dir: Path, cwd: Path) -> None:
    """Wire user hooks onto *agent* without making runtime/ depend on hooks.py."""
    sid = session_dir.name
    # Hooks are read once when the session starts; changing them takes a new session.
    raw = fhl_config.load_settings().get("hooks")
    specs = {event: _specs(raw, event) for event in EVENTS}
    agent.hook_specs = specs

    def pre_bash(command: str) -> str | None:
        return run_event(
            "pre_bash",
            {"session": sid, "cwd": str(cwd), "command": command},
            cwd=cwd,
            blocking=True,
            specs=specs["pre_bash"],
        )

    def post_bash(command: str, exit_code: int, duration_s: float) -> None:
        run_event(
            "post_bash",
            {
                "session": sid,
                "cwd": str(cwd),
                "command": command,
                "exit_code": exit_code,
                "duration_s": round(duration_s, 3),
            },
            cwd=cwd,
            blocking=False,
            specs=specs["post_bash"],
        )

    agent.pre_bash_hook = pre_bash
    agent.post_bash_hook = post_bash
    run_event(
        "on_session_start",
        {"session": sid, "cwd": str(cwd)},
        cwd=cwd,
        blocking=False,
        specs=specs["on_session_start"],
    )
