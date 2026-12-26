"""The command line and headless renderer import optional modules only when they are used."""

import os
import subprocess
import sys
from pathlib import Path


def test_cli_and_headless_ui_leave_lazy_modules_unloaded():
    code = """
import sys
from fhl import cli

assert "fhl.config" not in sys.modules
assert "fhl.runtime.agent" not in sys.modules
assert "fhl.bundled" not in sys.modules

from rich.console import Console
from fhl import ui

renderer = ui.Renderer(Console(stderr=True), draw_spinner=False)
for name in ("prompt_toolkit", "fhl.tui", "fhl.inputs", "fhl.terminal_theme"):
    assert name not in sys.modules, f"{name} was imported"
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    result = subprocess.run([sys.executable, "-c", code], check=False, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
