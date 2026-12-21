"""Git, endpoint and settings-validation helpers shared by the runtime."""

import os
import re
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fhl import attachments, session


class WorkbenchError(ValueError):
    def __init__(self, message: str, status: int = 400, *, code: str = "workbench") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def require(condition: Any, message: str, status: int = 400) -> None:
    if not condition:
        raise WorkbenchError(message, status)


def run(cwd: Path, args: list[str], timeout: int = 20) -> str:
    try:
        result = subprocess.run(
            args,
            check=False,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env={
                **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
                "GIT_LITERAL_PATHSPECS": "1",
                "GIT_TERMINAL_PROMPT": "0",
            },
        )
    except subprocess.TimeoutExpired:
        raise WorkbenchError("The operation timed out. Check the terminal before trying it again.", 409) from None
    except OSError:
        raise WorkbenchError(f"Could not start {args[0]}. Is it installed?", 409) from None
    require(result.returncode == 0, (result.stderr or result.stdout or "The operation failed.")[-4000:], 409)
    return result.stdout[:1_000_000]


GIT = [*session.GIT, "-c", "credential.interactive=false"]


# What reading a repository never needs, and what its own config could otherwise make a read start: hooks (a status
# that refreshes the index runs post-index-change), a signature check (log.showSignature runs gpg.program), an
# external diff. A refresh only reads, so it takes no optional lock and writes no index either.
def git(cwd: Path, *args: str, timeout: int = 20) -> str:
    """Git for what the person asked for (commit, push, merge...): their hooks, signing and credentials apply."""
    return run(cwd, [*GIT, *args], timeout)


def in_related_worktree(cwd: Path, path: Path) -> bool:
    """Allow a resolved reply file only in another live, registered worktree of cwd's repository."""

    def identity(folder: Path) -> tuple[Path, Path] | None:
        lines = git(folder, "rev-parse", "--show-toplevel", "--git-common-dir", timeout=2).splitlines()
        if len(lines) != 2 or not all(lines):
            return None
        return (folder / lines[0]).resolve(), (folder / lines[1]).resolve()

    try:
        listing = git(cwd, "worktree", "list", "--porcelain", "-z", timeout=2)
        # NUL framing preserves spaces, quotes and Unicode; truncated output must not grant access.
        if not listing.endswith("\0\0"):
            return False
        for block in listing.split("\0\0"):
            fields = {}
            for field in block.split("\0"):
                key, _, value = field.partition(" ")
                fields[key] = value
            raw = fields.get("worktree")
            if not raw or "bare" in fields or "prunable" in fields:
                continue
            root = Path(raw).resolve()
            if root not in path.parents:
                continue
            source = identity(cwd)
            if not source or root == source[0]:
                continue
            # A stale registration or a replaced/symlinked directory is not an authorization.
            return identity(root) == (root, source[1])
    except WorkbenchError, OSError, ValueError, RuntimeError:
        return False
    return False


def endpoint(value: Any) -> str:
    require(isinstance(value, str), "An endpoint must be a URL.")
    try:
        parsed = urlsplit(value)
        require(
            parsed.scheme in ("http", "https")
            and parsed.hostname
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment,
            "Use an http(s) endpoint without credentials, query parameters or fragments.",
        )
        require(
            parsed.scheme == "https" or parsed.hostname in ("127.0.0.1", "localhost", "::1"),
            "Remote endpoints must use HTTPS. HTTP is allowed only on loopback.",
        )
    except ValueError:
        raise WorkbenchError("Invalid endpoint URL.") from None
    return value.rstrip("/")


def validate_advanced(values: dict) -> None:
    for key, value in values.items():
        if value is None:
            continue
        if key == "compaction":
            from fhl.runtime.compaction import validate

            validate(value)
        elif key == "api_base":
            endpoint(value)
        elif key == "gateway":
            require(
                isinstance(value, dict) and set(value) <= {"api_base", "api_key_env", "accounts", "anthropic_api_base"},
                "Gateway uses api_base, api_key_env, accounts and optional anthropic_api_base.",
            )
            endpoint(value.get("api_base"))
            if "anthropic_api_base" in value:
                endpoint(value["anthropic_api_base"])
            accounts = value.get("accounts", {})
            require(
                isinstance(accounts, dict)
                and len(accounts) <= 100
                and all(isinstance(k, str) and isinstance(v, str) for k, v in accounts.items()),
                "Gateway accounts must map model prefixes to account names.",
            )
            key_env = value.get("api_key_env", "OPENAI_API_KEY")
            require(
                isinstance(key_env, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key_env),
                "Choose the environment variable containing the gateway key.",
            )
        elif key == "provider":
            from fhl.runtime import providers

            require(value in providers.PROVIDERS, "Unknown provider.")
        elif key == "auth":
            require(value in ("auto", "chatgpt", "api_key", "google", "none"), "Unknown authentication method.")
        elif key == "api_key_env":
            require(
                isinstance(value, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value),
                "Choose the environment variable containing the API key.",
            )
        elif key == "service_tier":
            require(
                isinstance(value, str) and 0 < len(value) <= 100 and not any(c.isspace() for c in value),
                "Service tier must be a nonempty name, or null to leave it unspecified.",
            )
        elif key in ("context_window", "max_output_tokens"):
            require(type(value) is int and 1 <= value <= 100_000_000, f"Invalid {key} token limit.")
        elif key == "image_max_bytes":
            require(
                type(value) is int and attachments.OUTPUT_MIN <= value <= attachments.OUTPUT_MAX,
                "Invalid image byte limit.",
            )
        elif key == "model_options":
            require(isinstance(value, dict) and len(value) <= 200, "Model options must be an object of model IDs.")
            allowed = {
                "context_window",
                "max_output_tokens",
                "image_max_bytes",
                "reasoning_effort",
                "request_extra",
                "service_tier",
            }
            for model, options in value.items():
                require(
                    isinstance(model, str)
                    and 0 < len(model) <= 1000
                    and isinstance(options, dict)
                    and set(options) <= allowed,
                    "Invalid model options.",
                )
                validate_advanced(options)
        elif key in ("request_extra", "shell_environment_policy"):
            require(isinstance(value, dict), f"{key} must be a JSON object.")
        elif key in ("bash_timeout_s", "retry_budget_s"):
            require(type(value) in (int, float) and 1 <= value <= 86400, f"{key} must be 1–86400 seconds.")
        elif key in ("request_max_retries", "stream_max_retries"):
            require(type(value) is int and 0 <= value <= 100, f"{key} must be 0–100 retries.")
        elif key == "stream_idle_timeout_ms":
            require(type(value) is int and 1 <= value <= 86400000, f"{key} must be 1–86400000 milliseconds.")
        elif key == "unbounded_connection_retries":
            require(type(value) is bool, f"{key} must be true or false.")
        else:
            require(isinstance(value, str) and len(value) <= 1000, f"Invalid {key}.")
