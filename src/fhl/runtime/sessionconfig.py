"""The per-session runtime configuration file.

New sessions keep it in session_config.json. Older sessions used config.json; reading falls back to that name so
they keep their settings. Writes always go to the new name.
"""

from pathlib import Path

CONFIG_NAME = "session_config.json"
LEGACY_NAME = "config.json"


def path(d: Path) -> Path:
    """The file to read in session directory *d*: session_config.json, else an older config.json, else the new name."""
    new = d / CONFIG_NAME
    if new.exists():
        return new
    legacy = d / LEGACY_NAME
    return legacy if legacy.exists() else new


def write_path(d: Path) -> Path:
    """The file to write in session directory *d*."""
    return d / CONFIG_NAME
