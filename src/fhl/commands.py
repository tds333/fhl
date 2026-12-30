"""Slash commands that are messages: the person's skills by name. Typed as `/name more words`, they send their
text to the model, with a note to read the skill first. They decide nothing for the model: they are what the person
would type, kept."""

import re
from pathlib import Path
from typing import Any

from fhl import session

NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
INLINE = re.compile(r"(?<!\S)/([a-z0-9][a-z0-9_-]{0,39})(?![\w/.-])", re.IGNORECASE)


def _gone(taken: Any) -> set[str]:
    return {str(t).lstrip("/") for t in taken}


def available(
    cwd: Path | None = None, project: bool = True, taken: Any = (), cfg: dict[str, Any] | None = None
) -> list[dict[str, str]]:
    """Each message command: the person's skills by name (a skill the folder has and the person trusts). A later
    skill replaces an earlier one of the same name. Names in *taken* (fhl's own commands) are left out: those keep
    their meaning."""
    found: dict[str, dict[str, str]] = {}
    if cwd is not None:
        for skill in session.skills(cwd, project, cfg):
            name = skill["name"].lower()
            if skill["user_invocable"] and NAME.fullmatch(name):
                found[name] = {
                    "name": name,
                    "description": skill["description"][:200] or "a skill",
                    "kind": "skill",
                    "path": skill["path"],
                }
    gone = _gone(taken)
    return sorted((c for c in found.values() if c["name"] not in gone), key=lambda c: c["name"])


def expand(
    cwd: Path | None = None, text: str = "", project: bool = True, taken: Any = (), cfg: dict[str, Any] | None = None
) -> str | None:
    """The message a `/name words` command or a `/skill` named in the text stands for, or None when nothing in it
    is a command or skill here."""
    parts = text.split(maxsplit=1)
    if not parts:
        return None
    if not parts[0].startswith("/"):
        return expand_inline(cwd, text, project, taken, cfg)
    name, args = parts[0][1:].lower(), parts[1].strip() if len(parts) == 2 else ""
    commands = available(cwd, project, taken, cfg)
    command = next((c for c in commands if c["name"] == name), None)
    if command is None:
        return expand_inline(cwd, text, project, taken, cfg)
    return _with_skills(args, inline_names(text.strip()), commands, leading=name)


def prose(text: str) -> str:
    """Hide code from both completion and expansion, including unfinished examples while typing."""
    if "`" not in text and "~~~" not in text:
        return text
    lines = []
    fence = ticks = ""
    for line in text.split("\n"):
        if fence:
            marker = line.strip()
            if marker.startswith(fence) and not marker.strip(fence[0]):
                fence = ""
            lines.append("")
            continue
        opener = re.match(r"\s*(`{3,}|~{3,})", line)
        if opener:
            fence, ticks = opener[1], ""
            lines.append("")
            continue
        parts = re.split(r"(`+)", line)
        for i, part in enumerate(parts):
            if i % 2:
                ticks = "" if ticks == part else ticks or part
            elif ticks:
                parts[i] = ""
        lines.append("".join(parts))
    return "\n".join(lines)


def inline_names(text: str) -> list[str]:
    return list(dict.fromkeys(m[1].lower() for m in INLINE.finditer(prose(text))))


def _with_skills(text: str, names: list[str], commands: list[dict[str, str]], leading: str = "") -> str:
    skills = {c["name"]: c for c in commands if c["kind"] == "skill"}

    def note(name: str) -> str:
        return f"Use the `{name}` skill: read {skills[name]['path']} first and follow it."

    notes = [note(n) for n in names if n in skills and n != leading]
    if leading:
        text = (note(leading) + "\n\n" + text).rstrip()
    return text.rstrip() + "\n\n" + "\n".join(notes) if notes else text


def expand_inline(
    cwd: Path | None, text: str, project: bool = True, taken: Any = (), cfg: dict[str, Any] | None = None
) -> str | None:
    """The text with a note naming each skill mentioned as `/name` (outside code), or None when it names none here."""
    names = inline_names(text) if cwd is not None and "/" in text else []
    if not names:
        return None
    out = _with_skills(text, names, available(cwd, project, taken, cfg))
    return out if out != text else None
