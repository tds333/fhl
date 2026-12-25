"""The working directory bash starts in and relative paths resolve against."""

import os
from pathlib import Path
from typing import Any


def resolve_workdir(cfg: dict[str, Any], fallback: Path | None = None) -> Path:
    path = Path(cfg.get("workdir") or (fallback if fallback is not None else os.getcwd()))
    try:
        return path.expanduser().resolve()
    except OSError, RuntimeError:
        # Leave an unusable path to fail when bash starts, as a tool error, not while building tool specs.
        return path
