"""The working directory bash starts in and relative paths resolve against."""

import os
from pathlib import Path
from typing import Any


def resolve_workdir(cfg: dict[str, Any]) -> Path:
    return Path(cfg.get("workdir") or os.getcwd())
