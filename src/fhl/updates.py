"""Newer releases: a daily check in the background and one line in the terminal that names `fhl update`.
Only the interactive terminal session calls this; headless runs never do."""

import json
import os
import re
import sys
import threading
import time
import urllib.request
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Any

import fhl
from fhl import cli
from fhl import config as fhl_config
from fhl.runtime import auth

INDEX = f"https://pypi.org/pypi/{cli.DIST}/json"
DAY_S = 24 * 3600
MAX_VERSION_LENGTH = 128
__version__ = package_version("fhl")


def _version(text: Any) -> tuple[int, ...] | None:
    """A final release as numbers; None for anything else, which is then neither compared nor shown."""
    if not isinstance(text, str) or len(text) > MAX_VERSION_LENGTH:
        return None
    if not re.fullmatch(r"[0-9]+(\.[0-9]+)+", text):
        return None
    parts = [int(part) for part in text.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _state() -> dict[str, Any]:
    """What the last check left: {"checked": time, "latest": version}."""
    try:
        data = json.loads((auth.data_home() / "update.json").read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _checked_today(state: dict[str, Any]) -> bool:
    at = state.get("checked")
    return isinstance(at, (int, float)) and 0 <= time.time() - at < DAY_S


def _claim_check() -> bool:
    """Take today's check. One of several sessions gets it: the lock covers the look and the write."""
    with fhl_config._settings_lock():
        state = _state()
        if _checked_today(state):
            return False
        fhl_config._atomic_write_json(auth.data_home() / "update.json", {**state, "checked": time.time()})
        return True


def enabled() -> bool:
    """Not turned off by the person, and not a source checkout, which `fhl update` cannot upgrade.
    Invalid settings must not silently re-enable a background request the person opted out of."""
    try:
        configured = fhl_config.read_settings().get("update_check") is not False
    except fhl_config.SettingsError:
        return False
    return (
        configured
        and not os.environ.get("FHL_NO_UPDATE_CHECK")
        and cli.update_command(Path(sys.prefix), Path(fhl.__file__)) is not None
    )


def newer() -> str | None:
    """The latest release the last check saw, when it is newer than this one."""
    latest = _state().get("latest")
    found, current = _version(latest), _version(__version__)
    return latest if found and current and found > current else None


def check_later(*, stop: threading.Event | None = None) -> threading.Thread | None:
    """Check once, or keep checking daily until the interactive session ends."""
    if not enabled() or (stop is None and _checked_today(_state())):
        return None

    def check() -> None:
        try:
            if not _claim_check():
                return
            with urllib.request.urlopen(INDEX, timeout=10) as resp:
                latest = json.load(resp)["info"]["version"]
            if _version(latest):
                with fhl_config._settings_lock():
                    fhl_config._atomic_write_json(auth.data_home() / "update.json", {**_state(), "latest": latest})
        except Exception:  # noqa: BLE001, S110  (offline, or a bad index: the next day asks again)
            pass

    def work() -> None:
        if stop is not None and stop.is_set():
            return
        check()
        # A full-day monotonic wait can miss time spent asleep. The shared timestamp and lock, not this
        # wake-up interval, decide when one of the running terminals can contact PyPI again.
        while stop is not None and not stop.wait(15 * 60):
            if not enabled():
                return
            if not _checked_today(_state()):
                check()

    thread = threading.Thread(target=work, name="fhl-update-check", daemon=True)
    thread.start()
    return thread


def notice() -> str | None:
    """The line for the start of a session."""
    latest = newer()
    return f"fhl {latest} is available: fhl update" if latest and enabled() else None
