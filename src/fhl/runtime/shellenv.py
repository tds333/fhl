"""The environment bash commands get (`shell_environment_policy`). Standard library only.

fhl does not sandbox commands, so this is not a security boundary; it keeps API keys and tokens out of commands
for people who ask for that, so the model does not see them in a command's output by accident.
"""

import fnmatch
import shutil
from pathlib import Path
from typing import Any

CORE_ENV = {
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "LOGNAME",
    "PATH",
    "SHELL",
    "TERM",
    "TMPDIR",
    "USER",
    "TZ",
    "FHL_CONFIG_HOME",
    "FHL_DATA_HOME",
    "FHL_CACHE_HOME",
    "FHL_SESSION",
}
DEFAULT_ENV_EXCLUDES = ("*KEY*", "*SECRET*", "*TOKEN*")


def command_shell() -> str:
    """The shell that runs the model's commands: bash when installed, else POSIX sh."""
    return shutil.which("bash") or shutil.which("sh") or "bash"


def command_shell_name() -> str:
    """The name of the shell commands run in: bash, or sh when bash is unavailable."""
    return Path(command_shell()).name


def filter_env(env: dict[str, str], env_policy: dict[str, Any] | None = None) -> dict[str, str]:
    """Subprocess environment filtering according to `shell_environment_policy`.

    Defaults to inherit="all" with ignore_default_excludes=True so user workflows keep working out of the box;
    setting ignore_default_excludes=False drops variables matching *KEY*, *SECRET*, *TOKEN* (case-insensitive).
    """
    if not isinstance(env_policy, dict) or not env_policy:
        return dict(env)
    inherit = str(env_policy.get("inherit") or "all").lower()
    if inherit == "none":
        out: dict[str, str] = {}
    elif inherit == "core":
        out = {k: v for k, v in env.items() if k in CORE_ENV}
    else:
        out = dict(env)
    ignore_defaults = env_policy.get("ignore_default_excludes", True)

    def patterns(value: Any) -> list[str]:
        values = [value] if isinstance(value, str) else value if isinstance(value, list) else []
        return [item.upper() for item in values if isinstance(item, str)]

    excludes = list(DEFAULT_ENV_EXCLUDES) if ignore_defaults is False else []
    excludes += patterns(env_policy.get("exclude"))
    if excludes:
        out = {k: v for k, v in out.items() if not any(fnmatch.fnmatchcase(k.upper(), p) for p in excludes)}
    only = patterns(env_policy.get("include_only"))
    if only:
        out = {k: v for k, v in out.items() if any(fnmatch.fnmatchcase(k.upper(), p) for p in only)}
    extra = env_policy.get("set")
    if isinstance(extra, dict):
        for k, v in extra.items():
            if isinstance(k, str) and v is not None:
                out[k] = str(v)
    return out
