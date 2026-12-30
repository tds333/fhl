"""The per-session runtime configuration file.

New sessions keep it in session_config.json. Older sessions used config.json; reading falls back to that name so
they keep their settings. Writes always go to the new name.
"""

import json
from pathlib import Path
from typing import Any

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


def normalize(cfg: dict[str, Any]) -> dict[str, Any]:
    """Accept the legacy key on read, preferring an explicit api_format."""
    if "provider" in cfg:
        cfg.setdefault("api_format", cfg.pop("provider"))
    return cfg


def read(d: Path) -> dict[str, Any]:
    source = path(d)
    data = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{source.name} must be a JSON object")  # noqa: TRY004
    cfg = normalize(data)
    if isinstance(cfg.get("_doc"), dict):
        normalize(cfg["_doc"])
    return cfg


def write(d: Path, cfg: dict[str, Any]) -> None:
    write_path(d).write_text(json.dumps(cfg, indent=1) + "\n", encoding="utf-8")
