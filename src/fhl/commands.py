"""Built-in slash commands that are messages: /init and /review. Typed as `/name more words`, they send their
text to the model, with the words put in at `$ARGUMENTS` (or after it). They decide nothing for the model: they
are what the person would type, kept."""

from pathlib import Path
from typing import Any

BUILTIN = {
    "init": (
        "write an AGENTS.md for this repository",
        (
            "Look through this repository and write an AGENTS.md at its root for coding agents that work here: "
            "how to set it up, build, lint and run the tests (the exact commands), how the code is laid out, and "
            "the conventions and rules that matter here. Keep it short and specific to this repository. If there "
            "is an AGENTS.md already, improve it rather than starting over.\n\n$ARGUMENTS"
        ),
    ),
    "review": (
        "review the uncommitted changes",
        (
            "Review my uncommitted changes (`git diff` and `git diff --staged`, and new files) as a careful "
            "reviewer would: bugs, missed cases, and anything that does not do what it seems to mean, most "
            "important first, each with the file and line. Do not change any file.\n\n$ARGUMENTS"
        ),
    ),
}


def _gone(taken: Any) -> set[str]:
    return {str(t).lstrip("/") for t in taken}


def available(cwd: Path | None = None, project: bool = True, taken: Any = ()) -> list[dict[str, str]]:
    """Each built-in message command: name (without the /), description, kind "builtin" and empty path. Names in
    *taken* (fhl's own commands) are left out: those keep their meaning."""
    gone = _gone(taken)
    return [
        {"name": name, "description": about, "kind": "builtin", "path": ""}
        for name, (about, _) in sorted(BUILTIN.items())
        if name not in gone
    ]


def expand(cwd: Path | None = None, text: str = "", project: bool = True, taken: Any = ()) -> str | None:
    """The message a built-in `/name words` stands for, or None when no such command is here."""
    head, _, rest = text.strip().partition(" ")
    if not head.startswith("/"):
        return None
    name, args = head[1:].lower(), rest.strip()
    if name not in BUILTIN or name in _gone(taken):
        return None
    body = BUILTIN[name][1]
    if "$ARGUMENTS" in body:
        body = body.replace("$ARGUMENTS", args)
    elif args:
        body = body.rstrip() + "\n\n" + args
    return body.strip()
