"""Platform fallbacks at import time: no fcntl, Windows errno, and package metadata missing."""

import os
import subprocess
import sys
from pathlib import Path


def test_modules_import_without_fcntl_windows_errno_or_package_metadata():
    code = r"""
import builtins, errno, importlib, importlib.metadata, sys
real_import = builtins.__import__

def fake_import(name, *args, **kwargs):
    if name == "fcntl":
        raise ImportError("no fcntl")
    return real_import(name, *args, **kwargs)

builtins.__import__ = fake_import
import fhl.config as config
import fhl.session as session
import fhl.runtime.auth as auth
assert config.fcntl is None and session.fcntl is None and auth.fcntl is None

errno.WSAEWOULDBLOCK = 10035
sys.modules.pop("fhl.runtime.tcp", None)
import fhl.runtime.tcp as tcp
assert 10035 in tcp._PENDING

def missing_version(name):
    raise importlib.metadata.PackageNotFoundError(name)

importlib.metadata.version = missing_version
sys.modules.pop("fhl.runtime.auth", None)
import fhl.runtime.auth as auth2
assert auth2._version == "" and auth2.USER_AGENT == "fhl"
sys.modules.pop("fhl.runtime.agent", None)
import fhl.runtime.agent as agent_mod
assert agent_mod.fcntl is None and agent_mod.VERSION == ""
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    subprocess.run([sys.executable, "-c", code], check=True, env=env)
