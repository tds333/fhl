"""Sessions on disk and the context the first message carries (environment, AGENTS.md).

A session is a runtime directory under $FHL_DATA_HOME/sessions/<id>/ with the runtime's usual layout (prompt.md,
session_config.json (older sessions: config.json), transcript.json, log/, .state/) plus session.json (cwd,
created, mode).
"""

import contextlib
import json
import os
import platform
import re
import subprocess
import time
import uuid
from collections.abc import Generator
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

from fhl import bundled, safepath
from fhl import config as fhl_config
from fhl.runtime import auth, imagefiles, sessionconfig, shellenv

TRASHED_AT = ".trashed-at"
# Appended to the system prompt in interactive sessions only; headless runs use prompt.md unchanged.
INTERACTIVE_NOTE = (
    "\nThis is an interactive session with a person. A reply without a tool call ends your turn and is "
    "shown to them; their next message continues the session.\n"
)
PROJECT_FILE = "AGENTS.md"
INSTRUCTION_FALLBACKS: list[str] = []  # setting `instruction_fallbacks`: read when a directory has no AGENTS.md


def sessions_dir() -> Path:
    return auth.data_home() / "sessions"


def create(
    cwd: Path,
    *,
    interactive: bool,
    overrides: dict[str, Any] | None = None,
    settings: dict[str, Any] | None = None,
) -> Path:
    sid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    d = sessions_dir() / sid
    d.mkdir(parents=True)
    sync_bundled_skills()
    prompt = bundled.read("prompt.md")
    (d / "prompt.md").write_text(prompt + (INTERACTIVE_NOTE if interactive else ""), encoding="utf-8")
    config = fhl_config.new_config(cwd, interactive=interactive, overrides=overrides, settings=settings)
    # Decided once, when the session starts: a folder the person has not said they trust keeps its AGENTS.md and
    # project skills out of the context, wherever the session was started from.
    config.setdefault("project_instructions", trust(cwd) is True)
    # Copied once like the other settings: a session keeps its own list, and editing it there changes that session only.
    global_settings = fhl_config.load_settings()
    config.setdefault("disabled_skills", list(global_settings.get("disabled_skills") or []))
    skill_settings = settings if settings is not None else global_settings
    config.setdefault("manual_skills", list(skill_settings.get("manual_skills") or []))
    sessionconfig.write(d, config)
    info = {
        "id": sid,
        "cwd": str(cwd),
        "project": str(cwd),
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "interactive": interactive,
    }
    (d / "session.json").write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
    return d


def info(d: Path) -> dict[str, Any]:
    try:
        data = json.loads((d / "session.json").read_text(encoding="utf-8"))
    except FileNotFoundError, ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    try:
        meta = json.loads((d / ".state" / "meta.json").read_text(encoding="utf-8"))
    except FileNotFoundError, ValueError:
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    data["turns"] = meta.get("turn", 0)
    try:
        data["updated"] = (d / ".state" / "meta.json").stat().st_mtime if meta else (d / "session.json").stat().st_mtime
    except OSError:
        return {}
    # when the person last sent a message: what lists are ordered by, so a session does not move while it works
    try:
        records = json.loads((d / "messages.json").read_text(encoding="utf-8"))
        data["asked"] = float(records[-1]["time"]) if records else 0.0
        data["has_messages"] = bool(records)
    except FileNotFoundError, ValueError, KeyError, TypeError, IndexError:
        data["asked"], data["has_messages"] = 0.0, False
    data["asked"] = data["asked"] or data["updated"]
    data["title"] = data.get("title") or first_user_text(d)
    data["path"] = d
    data["meta"] = meta
    return data


def _transcript_items(d: Path) -> list[dict[str, Any]]:
    """Read transcript.json whether wrapped in {"items": [...]} or edited as a bare list."""
    try:
        data = json.loads((d / "transcript.json").read_text(encoding="utf-8"))
    except FileNotFoundError, ValueError, OSError:
        return []
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    return [it for it in items if isinstance(it, dict)]


def first_user_text(d: Path) -> str:
    """The person's first words in the session, without the context block that precedes them."""
    for it in _transcript_items(d):
        if it.get("role") == "user":
            content = it.get("content") or []
            # Chat Completions keeps a message without images as a bare string, the other APIs as a list of parts
            if isinstance(content, str):
                text = content
            elif isinstance(content, list):
                text = "".join(c["text"] for c in content if isinstance(c, dict) and isinstance(c.get("text"), str))
            else:
                text = ""
            text = text.strip()
            if text.startswith("<context>"):
                text = text.split("</context>", 1)[1] if "</context>" in text else ""
            text = text.strip()
            return clip_title(text.splitlines()[0]) if text else ""
    return ""


def clip_title(line: str, limit: int = 80) -> str:
    """A first line too long to be a title, ended at a word with an ellipsis: cut mid-word, it reads as a fault."""
    if len(line) <= limit:
        return line
    cut = line[: limit - 1]
    space = cut.rfind(" ")
    if space > limit // 2:  # text without spaces (Chinese, a path) is cut where it is
        cut = cut[:space]
    return cut.rstrip(" ,;:-") + "…"


def all_sessions() -> list[dict[str, Any]]:
    """Every session the person has sent a message in, or that has run a model call; the one they wrote to last
    first."""
    root = sessions_dir()
    if not root.is_dir():
        return []
    found = [info(d) for d in root.iterdir() if d.is_dir() and (d / "session.json").exists()]
    return sorted((s for s in found if s.get("turns") or s.get("has_messages")), key=lambda s: s["asked"], reverse=True)


def matching_sessions(prefix: str) -> list[Path]:
    root = sessions_dir()
    return [d for d in root.iterdir() if d.is_dir() and d.name.startswith(prefix)] if root.is_dir() else []


def find(prefix: str) -> Path | None:
    matches = matching_sessions(prefix)
    return matches[0] if len(matches) == 1 else None


def _fork_context(items: list[dict[str, Any]], context: str) -> bool:
    """Replace generated context in place so conversation rewinds keep the destination's instructions."""
    for i, item in enumerate(items):
        if item.get("role") != "user":
            continue
        content = item.get("content")
        blocks = content if isinstance(content, list) else [{"text": content}]
        block = next((b for b in blocks if isinstance(b, dict) and isinstance(b.get("text"), str)), None)
        if block is None:
            return False
        text = str(block["text"])
        if text.startswith("I ran this command myself:\n$ "):
            continue
        # Only the first question can have a generated prefix. Later examples are user content.
        prefix, end, message = text.partition("\n</context>\n\n")
        if not end or not prefix.startswith("<context>\n<environment>"):
            return False
        # With earlier shared shell output, put context before it so rewinding the question retains it.
        updated = message if i else context + message
        parts = [{**b, "text": updated} if b is block else b for b in blocks]
        items[i] = {**item, "content": updated if isinstance(content, str) else parts}
        return i == 0
    return False


def fork(
    d: Path,
    items: list[dict[str, Any]] | None = None,
    messages: list[dict[str, Any]] | None = None,
    rewind_users: int | None = None,
    *,
    destination: Path | None = None,
    model_overrides: dict[str, Any] | None = None,
) -> Path:
    """Copy a conversation without changing the source. A different destination gets its own
    project context and trust, and no file checkpoints from the source folder."""
    import shutil

    from fhl.runtime.agent import Agent

    if items is None:
        items = _transcript_items(d)
    src = info(d)
    new = create(
        destination or Path(src.get("cwd") or Path.cwd()),
        interactive=bool(src.get("interactive", True)),
        # Legacy workspaces had no project instructions, even if their saved config is missing.
        overrides={"project_instructions": False}
        if destination is None and src.get("project", src.get("cwd")) is None
        else None,
    )
    src_config = sessionconfig.path(d)
    if src_config.exists():
        cfg = sessionconfig.read(d)
        if destination is not None:
            defaults = sessionconfig.read(new)
            cfg.update(workdir=str(destination), project_instructions=defaults["project_instructions"])
            apply_run_overrides(cfg, model_overrides or {})
        sessionconfig.write(new, cfg)
    context = None
    if destination is not None:
        settings = sessionconfig.read(new)
        context = context_block(destination, project=settings["project_instructions"], cfg=settings)
    files = ["prompt.md"]
    folders = ["images", imagefiles.DIRECTORY]
    if destination is None:
        files.append("snapshots.json")
        folders.append("snapshots.git")
    for name in files:
        if (d / name).exists():
            shutil.copy2(d / name, new / name)
    for name in folders:
        if (d / name).is_dir():
            shutil.copytree(d / name, new / name)
    (new / "log").mkdir(exist_ok=True)
    if (d / "log" / "journal.jsonl").exists():
        shutil.copy2(d / "log" / "journal.jsonl", new / "log" / "journal.jsonl")
    old_outputs, new_outputs = d / "log" / "outputs", new / "log" / "outputs"
    if old_outputs.is_dir():
        shutil.copytree(old_outputs, new_outputs)
        journal = new / "log" / "journal.jsonl"
        if journal.exists():
            lines = []
            for line in journal.read_text(encoding="utf-8").split("\n"):
                try:
                    event = json.loads(line)
                except ValueError:
                    lines.append(line)
                    continue
                output = event.get("output") if isinstance(event, dict) else None
                if isinstance(output, str):
                    try:
                        rel = Path(output).relative_to(old_outputs)
                    except ValueError:
                        pass
                    else:
                        event["output"] = str(new_outputs / rel)
                        line = json.dumps(event, ensure_ascii=False)
                lines.append(line)
            journal.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    meta = {}
    try:
        meta = json.loads((d / ".state" / "meta.json").read_text(encoding="utf-8"))
        if not isinstance(meta, dict):
            meta = {}
    except FileNotFoundError, ValueError:
        pass
    if rewind_users is not None:  # what came after, taken back as a rewind takes it back
        with open(new / "log" / "journal.jsonl", "a", encoding="utf-8") as f:
            f.write(
                json.dumps(
                    {"ts": round(time.time(), 3), "turn": meta.get("turn", 0), "kind": "rewind", "users": rewind_users}
                )
                + "\n"
            )
    if messages is None:
        try:
            messages = json.loads((d / "messages.json").read_text(encoding="utf-8"))
        except FileNotFoundError, ValueError:
            messages = []
    if destination is not None:
        messages = [dict(record, commit=None) for record in messages]
    (new / ".state").mkdir(exist_ok=True)
    meta = {**meta, "status": "idle", "finish_summary": None}
    fhl_config._atomic_write_json(new / ".state" / "meta.json", meta)
    copy = Agent(new)  # writes the transcript with its hash and last good copy
    copy.log_to_stderr = False
    copy.start()
    copy.items = list(items)
    if context is not None and not _fork_context(copy.items, context):
        # Keep the new context outside any question that can be removed by rewind.
        copy.items.insert(0, copy.provider.user([{"type": "input_text", "text": context}]))
        for record in messages:
            record["items"] = record.get("items", 0) + 1
    fhl_config._atomic_write_json(new / "messages.json", messages)
    copy.save_transcript()
    copy.save_meta()
    title = src.get("title") or "Untitled"
    set_title(new, title if title.endswith("(branch)") else f"{title} (branch)")
    return new


@contextlib.contextmanager
def _file_lock(d: Path, name: str, *, shared: bool = False) -> Generator[None]:
    if fcntl is None:
        yield
        return
    # A session that never ran has no locks yet. Create them only inside the managed session folder.
    lock = safepath.check_within(sessions_dir(), d / ".state" / name)
    lock.parent.mkdir(exist_ok=True)
    with os.fdopen(os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+") as f:
        try:
            fcntl.flock(f, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError:
            if name == "checkpoint.lock":
                raise RuntimeError("A file checkpoint or deletion is in progress. Try again shortly.") from None
            raise RuntimeError("the model is working in that session in another fhl; stop it there first") from None
        yield


def checkpointing(d: Path) -> contextlib.AbstractContextManager[None]:
    # Several text turns can finish before their checkpoints. Don't block the next model call.
    return _file_lock(d, "checkpoint.lock", shared=True)


@contextlib.contextmanager
def locked(d: Path) -> Generator[None]:
    """Keep the session idle, including checkpoint callbacks still writing after a text reply."""
    with _file_lock(d, "session.lock"), _file_lock(d, "checkpoint.lock"):
        yield


def trash(d: Path) -> Path:
    """Take a session out of every list by moving it to trash/ under fhl's home:
    not deleted, so a mistake can be undone by moving it back. Refused while a turn runs in it elsewhere."""
    with locked(d):
        return _move_to_trash(d)


def _move_to_trash(d: Path) -> Path:
    import shutil

    target = auth.data_home() / "trash" / d.name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target = target.with_name(f"{d.name}-{int(time.time())}")
    # Write the timestamp before the session becomes visible to gc.
    (d / TRASHED_AT).touch()
    shutil.move(str(d), str(target))
    return target


def _write_title(d: Path, title: str) -> None:
    path = d / "session.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["title"] = title
    fhl_config._atomic_write_json(path, data)


@contextlib.contextmanager
def _title_lock(d: Path) -> Generator[None]:
    with _file_lock(d, "title.lock"):
        yield


def set_title(d: Path, title: str) -> None:
    with _title_lock(d):
        _write_title(d, title)


TITLE_PROMPT = (
    "You name conversations. Given the start of one, reply with a title for it and nothing else: at most "
    "six words, in the language the person writes in, without quotes, Markdown or a full stop. Do not "
    "call a tool."
)


def auto_titles() -> bool:
    return fhl_config.load_settings().get("session_titles", "auto") != "off"


def auto_title(d: Path) -> str | None:
    """Name a session after its first exchange, with one small call to its own model, and keep the name. Nothing is
    done when the person named it already, or when the call fails: the first line of their message stays the name.
    The model of the session never sees this call, and its tokens are not in the session's cost."""
    import tempfile

    from fhl import export
    from fhl.runtime.agent import Agent

    if json.loads((d / "session.json").read_text(encoding="utf-8")).get("title"):
        return None
    entries = list(export.timeline(d))
    asked = next((e["text"] for e in entries if e["kind"] == "user" and not e.get("queued")), "").strip()
    said = next((e["text"] for e in entries if e["kind"] == "assistant"), "").strip()
    if not asked:
        return None
    cfg = sessionconfig.read(d)
    with tempfile.TemporaryDirectory(prefix="fhl-title-") as td:
        h = Path(td) / "title"
        h.mkdir()
        cfg.update(
            {"workdir": td, "reasoning_effort": "low", "max_turns": 1, "status_line": False, "progress_updates": False}
        )
        sessionconfig.write(h, cfg)
        (h / "prompt.md").write_text(TITLE_PROMPT, encoding="utf-8")
        agent = Agent(h)
        agent.log_to_stderr = False
        try:
            agent.start()
            text = f"The person wrote:\n{asked[:2000]}" + (f"\n\nThe reply began:\n{said[:1000]}" if said else "")
            agent.items = [agent.provider.user([{"type": "input_text", "text": text}])]
            _, calls, reply = agent.provider.digest(agent.call_model(), False)
        except Exception:  # noqa: BLE001  -- a name is a nicety: any failure leaves the session as it was
            return None
    title = clean_title(reply)
    if not title or calls:
        return None
    try:
        with _title_lock(d):
            if json.loads((d / "session.json").read_text(encoding="utf-8")).get("title"):
                return None  # named by the person meanwhile: theirs stays
            _write_title(d, title)
    except OSError, RuntimeError, ValueError:
        return None
    return title


def clean_title(reply: str) -> str:
    line = next((x for x in (reply or "").strip().splitlines() if x.strip()), "")
    for _ in range(2):  # **Title: "x"**: the wrapping, the label, the wrapping again
        line = line.strip().lstrip("#").strip().strip("*_`\"'“”‘’「」『』").strip()
        line = re.sub(r"^(title|标题)\s*[:：]\s*", "", line, flags=re.IGNORECASE)
    return line.rstrip(".。!！").strip()[:80]


def apply_run_overrides(config: dict[str, Any], overrides: dict[str, Any]) -> None:
    """Apply --model and --effort to a resumed session for this run. A new model brings its own context window and
    output limits, as /model and a new session give it; repeating the saved model keeps the session's settings."""
    if not overrides:
        return
    model = overrides.get("model")
    previous = config.get("model")
    if model and str(model) != previous:
        config.update(fhl_config.model_changes({**config, **overrides}, str(model), previous_model=previous))
    config.update(overrides)


def export_markdown(d: Path, max_output_lines: int = 60) -> str:
    """The whole session as Markdown, from its journal: every message, command, output, patch and context edit,
    including what the model later removed from its own context."""
    s = info(d)
    meta = s.get("meta") or {}
    cfg: dict[str, Any] = {}
    try:
        cfg = sessionconfig.read(d)
    except FileNotFoundError, ValueError:
        pass
    out = [
        f"# {s.get('title') or d.name}",
        "",
        (
            f"fhl session `{d.name}` · {s.get('cwd')} · {cfg.get('api_format', 'openai-responses')} "
            f"{cfg.get('model')} · started {s.get('created')}"
        ),
        "",
    ]
    fence = "````"
    open_console = False
    from fhl import export

    known = export._known_calls(d)
    bash_command = ""
    for ev in export.after_rewinds(export.journal(d)):
        kind = ev.get("kind")
        if open_console and kind in ("user", "assistant", "tool_call", "transcript_edit", "interrupt"):
            out += [fence, ""]
            open_console = False
        if kind == "user" and not ev.get("context_only"):
            text = export.user_text(str(ev.get("text", "")))
            out += ["## You" + (" (queued while the model worked)" if ev.get("queued") else ""), "", text, ""]
        elif kind == "user":
            out += ["## You (shared)", "", f"{fence}text", str(ev.get("text", "")), fence, ""]
        elif kind == "assistant" and ev.get("text"):
            text = str(ev["text"])
            if len(text) == export.OLD_TEXT_CUT:
                text = known.get("text:" + text) or text
            out += ["## Model", "", text, ""]
        elif kind == "tool_call":
            args = export._args(str(ev.get("args") or ""), known)
            if ev.get("tool") == "bash":
                bash_command = str(args.get("command", ""))
                out += [f"{fence}console", f"$ {bash_command}"]
                open_console = True
            elif ev.get("tool") == "apply_patch":
                out += [f"{fence}diff", str(args.get("patch", "")).strip(), fence, ""]
            elif ev.get("tool") == "finish":
                out += [f"**Finished:** {args.get('summary', '')}", ""]
            else:
                out += [f"`{ev.get('tool')}` {json.dumps(args)}", ""]
        elif kind == "tool_result" and ev.get("tool") == "bash":
            if not open_console:
                out += [f"{fence}console"]
            raw = ""
            try:
                raw = Path(str(ev.get("output"))).read_text(encoding="utf-8", errors="replace")
            except OSError, ValueError:
                pass
            prefix = f"$ {bash_command}\n" if bash_command else None
            text = raw[len(prefix) :] if prefix and raw.startswith(prefix) else raw.split("\n", 1)[-1]
            bash_command = ""
            body = text.rstrip("\n").splitlines()
            if len(body) > max_output_lines:
                body = (
                    body[: max_output_lines // 2]
                    + [f"… {len(body) - max_output_lines} lines …"]
                    + body[-max_output_lines // 2 :]
                )
            status = "killed (timeout)" if ev.get("killed") else f"exit {ev.get('exit_code')}"
            out += [*body, f"[{status}, {ev.get('duration_s')}s]", fence, ""]
            open_console = False
        elif kind == "transcript_edit" and ev.get("viewed"):
            from fhl.ui import viewed_note

            out += [f"> ◉ The model viewed {viewed_note(ev['viewed'])}", ""]
        elif kind == "transcript_edit":
            who = "You edited" if ev.get("when") == "between turns" else "The model edited"
            from fhl.ui import edit_note

            note = edit_note({**ev, "before": ev.get("items_before"), "after": ev.get("items_after")})
            out += [f"> ↺ {who} the context: {note}", ""]
        elif kind == "interrupt":
            out += ["> ⏹ interrupted", ""]
    if open_console:
        out += [fence, ""]
    m = meta
    if m:
        cached = 100 * m.get("cached_tokens", 0) / m["input_tokens"] if m.get("input_tokens") else 0
        out += [
            "---",
            "",
            f"{m.get('model_calls', 0)} model calls · {m.get('tool_calls', 0)} tool calls · input "
            f"{m.get('input_tokens', 0):,} tokens ({cached:.0f}% cached) · output {m.get('output_tokens', 0):,} · "
            + (f"${m.get('cost_usd', 0):.2f} at API prices" if m.get("cost_known", True) else "cost unknown"),
            "",
        ]
    return "\n".join(out)


def resume_cwd(d: Path, current: Path, recorded: Any = None) -> Path:
    """The folder a resumed session works in: its recorded cwd when that still exists, else *current*."""
    if recorded is None:
        recorded = info(d).get("cwd")
    if isinstance(recorded, (str, Path)) and str(recorded):
        where = Path(recorded).expanduser()
        if where.is_absolute() and where != current and where.is_dir():
            return where
    return current


def for_cwd(cwd: Path, interactive_only: bool = True) -> list[dict[str, Any]]:
    """Sessions started in *cwd* (the interactive ones, unless told otherwise), most recently used first."""
    root = sessions_dir()
    if not root.is_dir():
        return []
    found = [info(d) for d in root.iterdir() if d.is_dir()]
    return sorted(
        (
            s
            for s in found
            if s.get("cwd") == str(cwd)
            and (s.get("turns") or s.get("has_messages"))
            and (s.get("interactive") or not interactive_only)
        ),
        key=lambda s: s["asked"],
        reverse=True,
    )


# ---- context for the first message ------------------------------------------------------------------------------- #
# Git run by fhl itself in a folder nobody has looked at yet: a repository's own .git/config can name a command
# (core.fsmonitor) that `git ls-files` or `git status` would run, so opening a folder would run code from it.
GIT = ("git", "-c", "core.fsmonitor=false")


def git_root(cwd: Path) -> Path | None:
    try:
        out = subprocess.run(
            [*GIT, "rev-parse", "--show-toplevel"], check=False, cwd=cwd, capture_output=True, text=True, timeout=5
        )
    except OSError, subprocess.SubprocessError:
        return None
    return Path(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip() else None


def project_key(cwd: Path) -> str:
    """What a trust decision is recorded for: the repository a folder is in, or the folder itself."""
    return str(git_root(cwd.resolve()) or cwd.resolve())


def trust(cwd: Path) -> bool | None:
    """True or False once the person has said whether they trust this folder (`projects` in the user config), else
    None."""
    projects = fhl_config.load_settings().get("projects")
    level = projects.get(project_key(cwd)) if isinstance(projects, dict) else None
    # a value edited by hand into something else is asked about again, rather than stopping every session
    return {"trusted": True, "untrusted": False}.get(level) if isinstance(level, str) else None


def set_trust(cwd: Path, trusted: bool) -> None:
    with fhl_config._settings_lock():
        data = fhl_config.read_settings()
        projects = dict(data["projects"]) if isinstance(data.get("projects"), dict) else {}
        projects[project_key(cwd)] = "trusted" if trusted else "untrusted"
        data["projects"] = projects
        fhl_config.write_settings(data)


def project_files(cwd: Path) -> list[Path]:
    """The instructions files in `project_dirs(cwd)`, outermost first: per directory the first of `AGENTS.md`, a
    configured fallback, and `.agents/AGENTS.md`."""
    found = []
    fallbacks = fhl_config.load_settings().get("instruction_fallbacks", INSTRUCTION_FALLBACKS)
    if not isinstance(fallbacks, list):
        fallbacks = INSTRUCTION_FALLBACKS
    names = [PROJECT_FILE]
    for name in fallbacks:
        # plain, visible file names only: no separators, `.`/`..`, hidden names or absolute paths
        if (
            isinstance(name, str)
            and name
            and Path(name).name == name
            and not name.startswith(".")
            and "\\" not in name
            and name not in names
        ):
            names.append(name)
    candidates = [Path(name) for name in names] + [Path(".agents") / PROJECT_FILE]
    own = user_file()
    own = own.resolve() if own else None
    for d in project_dirs(cwd):
        for rel in candidates:
            f = d / rel
            if f.is_file():
                # the person's own ~/.agents/AGENTS.md is already the user instructions, not a project's
                if own is None or f.resolve() != own:
                    found.append(f)
                break
    return found


def environment(cwd: Path) -> str:
    system = platform.system()
    os_name = f"macOS {platform.mac_ver()[0]}" if system == "Darwin" else f"{system} {platform.release()}"
    shell = Path(os.environ.get("SHELL") or "sh").name
    runner = shellenv.command_shell_name()
    runner_note = f"{runner} -c; bash is not installed" if runner == "sh" else f"{runner} -c"
    lines = [
        f"cwd: {cwd}",
        f"os: {os_name} ({platform.machine()})",
        f"user shell: {shell} (commands run in {runner_note})",
        f"date: {time.strftime('%Y-%m-%d')}",
    ]
    root = git_root(cwd)
    if root:
        lines.append(f"git repository: {root}")
    return "\n".join(lines)


def user_file() -> Path | None:
    """The person's own instructions for every session: the shared `~/.agents/AGENTS.md`."""
    f = Path.home() / ".agents" / PROJECT_FILE
    return f if f.is_file() else None


def front_matter(text: str) -> dict[str, str]:
    """The `key: value` lines between the two `---` lines that open a SKILL.md; a value may be quoted, or run over
    indented lines after `>` or `|`. Nothing else of YAML is read: a skill needs its name and description only."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out: dict[str, str] = {}
    key = None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if key and line[:1] in (" ", "\t"):
            out[key] = (out[key] + " " + line.strip()).strip()
            continue
        name, sep, value = line.partition(":")
        if not sep or not name.strip() or name.lstrip().startswith("#"):
            continue
        key, value = name.strip(), value.strip()
        out[key] = "" if value in (">", "|", ">-", "|-") else value.strip("\"'")
    return out


def project_dirs(cwd: Path) -> list[Path]:
    """The directories project instructions and skills come from, outermost first: inside $HOME, cwd up to $HOME;
    outside $HOME, cwd up to the repository root (or cwd itself when there is none)."""
    cwd = cwd.resolve()
    home = Path.home().resolve()
    stop = home if cwd.is_relative_to(home) else (git_root(cwd) or cwd).resolve()
    dirs = []
    p = cwd
    while True:
        dirs.append(p)
        if p == stop:
            break
        parent = p.parent
        if parent == p:
            break
        p = parent
    return list(reversed(dirs))


BUNDLED_SKILLS_MANIFEST = ".bundled.json"


def _write_atomic(target: Path, data: bytes) -> None:
    """Write *data* through a sibling temp file and rename, so a concurrent reader never sees a partial file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, target)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def sync_bundled_skills() -> list[str]:
    """Copy the bundled skills into $FHL_DATA_HOME/skills, rewriting files whose content changed and removing files
    an earlier fhl copied that are no longer bundled. Files fhl did not copy are left alone; the person's own skills
    belong in `~/.agents/skills`. Failures writing there leave what already exists in use; returns the relative paths
    that could not be written or removed."""
    root = auth.data_home() / "skills"
    wanted = bundled.directory("skills")
    manifest = root / BUNDLED_SKILLS_MANIFEST
    previous: set[str] = set()
    try:
        raw = json.loads(manifest.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            previous = {str(rel) for rel in raw}
    except OSError, ValueError:
        pass
    copied: set[str] = set()
    failed: list[str] = []
    for rel, data in wanted.items():
        target = root / rel
        try:
            if target.read_bytes() == data:
                copied.add(rel)
                continue
        except OSError:
            pass
        try:
            _write_atomic(target, data)
        except OSError:
            failed.append(rel)
            continue
        copied.add(rel)
    for rel in previous - set(wanted):
        target = root / rel
        try:
            target.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            failed.append(rel)
        parent = target.parent
        while parent != root and parent.is_relative_to(root):
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
    if copied or previous:
        managed = set(copied) | (set(failed) & previous)
        payload = json.dumps(sorted(managed))
        try:
            if not manifest.exists() or manifest.read_text(encoding="utf-8") != payload:
                _write_atomic(manifest, payload.encode("utf-8"))
        except OSError:
            failed.append(BUNDLED_SKILLS_MANIFEST)
    return failed


def skill_dirs(cwd: Path, project: bool = True) -> list[Path]:
    """Where skills are looked for: the bundled skills copied to `$FHL_DATA_HOME/skills`, the person's own
    `~/.agents/skills`, then (in a folder they trust) `.agents/skills` in the same directories as project
    instructions. A later directory replaces an earlier one of the same name."""
    dirs = [auth.data_home() / "skills", Path.home() / ".agents" / "skills"]
    seen = {d.resolve() for d in dirs}
    if project:
        for base in project_dirs(cwd):
            d = base / ".agents" / "skills"
            resolved = d.resolve()
            if resolved not in seen:
                seen.add(resolved)
                dirs.append(d)
    return dirs


def disabled_skill_names(cfg: dict[str, Any] | None = None) -> set[str]:
    """Skill names switched off: the session config's list when it has the key, else config.json's."""
    if cfg is not None and "disabled_skills" in cfg:
        raw = cfg["disabled_skills"]
    else:
        raw = fhl_config.load_settings().get("disabled_skills")
    return {str(name).lower() for name in raw or []}


def skills(cwd: Path, project: bool = True, cfg: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Skills as the Agent Skills format has them: a directory with a SKILL.md that opens with a name and a
    description. One entry per name; a later directory (the project's, then the person's) replaces an earlier one
    (the bundled copy)."""
    found: dict[str, dict[str, Any]] = {}
    for root in skill_dirs(cwd, project):
        for f in sorted(root.glob("*/SKILL.md")) if root.is_dir() else []:
            try:
                meta = front_matter(f.read_text(encoding="utf-8", errors="replace")[:8000])
            except OSError:
                continue
            name = meta.get("name") or f.parent.name
            found[name] = {
                "name": name,
                "description": " ".join((meta.get("description") or "").split())[:500],
                "path": str(f),
                "model_invocation": not _front_matter_bool(meta.get("disable-model-invocation"), default=False),
                "user_invocable": _front_matter_bool(meta.get("user-invocable"), default=True),
            }
    disabled = disabled_skill_names(cfg)
    raw_manual = (
        cfg["manual_skills"]
        if cfg is not None and "manual_skills" in cfg
        else fhl_config.load_settings().get("manual_skills")
    )
    manual = {str(name).lower() for name in raw_manual or []}
    for skill in found.values():
        if skill["name"].lower() in manual:
            skill["model_invocation"] = False
    return [s for s in found.values() if s["name"].lower() not in disabled]


def _front_matter_bool(value: str | None, *, default: bool) -> bool:
    """A boolean frontmatter value; true/yes/on/1 and false/no/off/0, case-insensitive, else *default*."""
    if value is None:
        return default
    text = value.strip().lower()
    if text in ("true", "yes", "on", "1"):
        return True
    if text in ("false", "no", "off", "0"):
        return False
    return default


def context_block(
    cwd: Path,
    max_chars: int = 40000,
    project: bool = True,
    mcp_names: list[str] | None = None,
    cfg: dict[str, Any] | None = None,
) -> str:
    """Environment and instructions, sent once at the start of a session as part of the first message: the person's
    own AGENTS.md, the project's, where the skills are, and which MCP servers there are. *project* is False in a
    folder the person does not trust, whose AGENTS.md and skills are then left out.
    Nothing is added for what is not there, so a session without these files starts as it always did."""
    parts = [f"<environment>\n{environment(cwd)}\n</environment>"]
    mine = user_file()
    for f, tag in ([(mine, "user_instructions")] if mine else []) + [
        (f, "project_instructions") for f in (project_files(cwd) if project else [])
    ]:
        text = f.read_text(encoding="utf-8", errors="replace")
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n…[truncated; full file: {f}]"
        parts.append(f'<{tag} path="{f}">\n{text.strip()}\n</{tag}>')
    listed = [s for s in skills(cwd, project, cfg) if s["model_invocation"]]
    if listed:
        rows = "\n".join(f"- {s['name']}: {s['description']} ({s['path']})" for s in listed)
        parts.append(
            "<skills>\nInstructions the person keeps for particular kinds of task, one file each. Read a "
            f"file when your task matches its description.\n{rows}\n</skills>"
        )
    from fhl import mcp

    names = list(mcp.servers(fhl_config.load_settings())) if mcp_names is None else mcp_names
    if names:
        parts.append(mcp.note(names, own_command() + " mcp"))
    return "<context>\n" + "\n".join(parts) + "\n</context>\n\n"


def own_command() -> str:
    """How a command the model runs reaches this fhl: `fhl` when that name on PATH is this installation,
    else this interpreter (a source checkout, or a PATH without the installation's directory). The standalone
    bundled CLI is the program itself, not a Python that takes `-m`."""
    import shlex
    import shutil
    import sys

    found = shutil.which("fhl")
    if found and Path(found).resolve().parent == Path(sys.executable).parent:
        return "fhl"
    if getattr(sys, "frozen", False):
        return shlex.quote(sys.executable)
    return f"{shlex.quote(sys.executable)} -m fhl"
