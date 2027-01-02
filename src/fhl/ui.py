"""Interactive terminal session and the activity display shared with headless runs.

The display is an observer on the runtime: it never changes what the model sees. What happened scrolls up as items:
your messages (`> …`), the model's replies (`● …`, rendered Markdown), each tool call as `● Bash(…)` with its output
under `⎿`, edits as coloured diffs, and the model's context edits. Interactively, the input area at the bottom
(tui.InputArea) shows what the model is doing right now; Esc or Ctrl-C stops the turn and Ctrl-D quits.
"""

import contextlib
import difflib
import json
import math
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from decimal import ROUND_CEILING, Decimal
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Any, ClassVar, cast

from rich import box
from rich._loop import loop_first
from rich.console import COLOR_SYSTEMS, Console, Group
from rich.containers import Lines
from rich.markdown import (
    CodeBlock,
    Heading,
    HorizontalRule,
    ListItem,
    Markdown,
    TableElement,
)
from rich.padding import Padding
from rich.segment import Segment
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from fhl import (
    attachments,
    brand,
    cli,
    commands,
    connections,
    export,
    hooks,
    meter,
    session,
    style,
    updates,
)
from fhl import config as fhl_config
from fhl.runtime import auth, providers, sessionconfig
from fhl.runtime.agent import PRICING, Agent, Cancelled, SessionBusy, base_model, cached_pricing, image_part, plan_signs
from fhl.runtime.workdir import resolve_workdir
from fhl.snapshots import SnapshotConflict, SnapshotError, Snapshots, warm_async
lazy from fhl import inputs, tui
lazy from fhl.terminal_theme import TerminalTheme

# the commands as /help groups them; the `/` menu lists them in this order
COMMAND_GROUPS = [
    (
        "Conversation",
        {
            "/diff": "file changes since your last message (/diff all: since the first; /diff PATH: one file)",
            "/undo": "put the files back as they were before your last message",
            "/btw": "ask a side question without interrupting the model",
            "/copy": "copy the model's last reply (/copy 2: the one before it; /copy code: a code block in it)",
            "/fork": "copy this conversation here or in another folder (/fork FOLDER, also /branch)",
            "/compact": "summarize older context now (uses the current model)",
            "/context": "open the model's editable transcript in $EDITOR",
            "/thinking": "show the model's reasoning summaries (full) or leave them out",
            "/export": "save this session as a web page (or Markdown: /export notes.md)",
        },
    ),
    (
        "Session",
        {
            "/new": "start a new session here or in another folder (/new FOLDER)",
            "/resume": "switch to an earlier session (ctrl+a: every folder's; ctrl+r renames, ctrl+d deletes)",
            "/rename": "give this session a title",
            "/status": "model, credentials, working directory, context and cost of this session",
            "/quit": "leave (Ctrl-D also works)",
        },
    ),
    (
        "Model",
        {
            "/provider": "switch saved provider connections",
            "/model": "switch the model",
            "/effort": "reasoning effort, among those the model takes",
            "/usage": "this session's tokens and cost (and your ChatGPT plan's page)",
        },
    ),
    (
        "Setup",
        {
            "/login": "pick a provider to sign in to or save its API key",
            "/logout": "remove a saved connection and its unused API key, or the ChatGPT sign-in",
            "/mcp": "your MCP servers and their tools",
            "/skills": "the skills a new session here is told about",
            "/theme": "dark or light colours, or auto (the terminal's)",
            "/vim": "vim keys in the input, or back to the usual ones",
            "/mouse": "turn mouse capture off (the terminal selects) or back on (wheel scrolls, drag copies)",
            "/help": "commands and keys",
        },
    ),
]
COMMANDS = {name: about for _, group in COMMAND_GROUPS for name, about in group.items()}
NEEDS_ARG = {"/btw", "/rename"}
SCROLLBACK_LINES = 5000  # of the conversation, written to the terminal on leaving the full screen
# the words other coding agents use for these, so that habit does not end in "no command"; not in the menu
ALIASES = {"/exit": "/quit", "/branch": "/fork"}
IMAGE_MARKER = r"\[Image #(\d{1,20})\]"
GATEWAY_DOC = "https://tds333.github.io/fhl/gateway/"
# the thread: a turn hangs off one vertical line; each step is a branch, the turn's receipt closes it
DOT, PIPE, BRANCH, CLOSE = "●", " │", " ├─ ", " ╰─ "
INDENT = " │    "  # tool output and diffs, under the thread
FRAMES = meter.SPIN
FAILED_LINES, FAILED_SHOWN = 8, 3  # of a failed command's output; failed commands per run
LINES_SHOWN = 500  # of a command's whole output in ctrl+o, before "… +N lines"
LINE_CHARS = 1 << 16  # of one line of running output kept for the display; the rest is drained unread
DOING_WIDTH = 12  # columns "Thinking…" and "Writing…" share, so the timer and tokens keep their column
TAIL_DELAY_S = 0.5  # a command that ends sooner never shows its line: it would flash the log above
WAIT_NOTE_S = 5.0  # seconds without a byte back before "Waiting for …"
MCP_TIMEOUT_S = 30.0  # for a server to list its tools when /mcp asks
PERMISSION_KEYS = ("project_instructions",)
DIFF_LINES = 400  # of /diff before it says how to narrow it
REPLAY_STEPS = 40  # of a resumed session drawn at first (ctrl+o: all of them)
IRREGULAR = {
    "being": "was",
    "beginning": "began",
    "breaking": "broke",
    "bringing": "brought",
    "building": "built",
    "buying": "bought",
    "catching": "caught",
    "choosing": "chose",
    "coming": "came",
    "cutting": "cut",
    "dealing": "dealt",
    "digging": "dug",
    "doing": "did",
    "drawing": "drew",
    "feeling": "felt",
    "finding": "found",
    "getting": "got",
    "giving": "gave",
    "going": "went",
    "having": "had",
    "hitting": "hit",
    "holding": "held",
    "keeping": "kept",
    "knowing": "knew",
    "laying": "laid",
    "leading": "led",
    "leaving": "left",
    "letting": "let",
    "losing": "lost",
    "making": "made",
    "meaning": "meant",
    "meeting": "met",
    "paying": "paid",
    "putting": "put",
    "reading": "read",
    "running": "ran",
    "saying": "said",
    "seeing": "saw",
    "seeking": "sought",
    "selling": "sold",
    "sending": "sent",
    "setting": "set",
    "shooting": "shot",
    "showing": "showed",
    "sitting": "sat",
    "speaking": "spoke",
    "spending": "spent",
    "splitting": "split",
    "standing": "stood",
    "sticking": "stuck",
    "taking": "took",
    "teaching": "taught",
    "telling": "told",
    "thinking": "thought",
    "understanding": "understood",
    "winning": "won",
    "writing": "wrote",
}
NOT_VERBS = {
    "anything",
    "billing",
    "ceiling",
    "evening",
    "everything",
    "morning",
    "nothing",
    "pricing",
    "something",
    "spring",
    "string",
    "thing",
    "things",
}


def compaction_note(data: dict[str, Any]) -> str:
    if data.get("error"):
        return "Context compaction skipped: " + str(data["error"])
    head = "Context nearly full, compacted as a fallback" if data.get("fallback") else "Context compacted"
    return (
        f"{head}: {int(data.get('tokens_before') or 0):,} → "
        f"~{int(data.get('estimated_tokens_after') or 0):,} tokens; original transcript archived"
    )


def past_tense(title: str) -> str:
    """ "Clarifying the task" -> "Clarified the task": a reasoning step's title once the step is over. Only a leading
    -ing word changes (and one joined to it by "and" or "or"); anything else is left as it is."""
    words = title.split(" ")

    def past(word: str) -> str | None:
        low = word.lower()
        if not low.endswith("ing") or len(low) < 5 or not low.isalpha() or low in NOT_VERBS:
            return None
        for prefix in ("", "re", "un", "over", "out", "mis", "under"):
            if low.startswith(prefix) and low[len(prefix) :] in IRREGULAR:
                done = prefix + IRREGULAR[low[len(prefix) :]]
                break
        else:
            stem = low[:-3]
            done = (
                stem[:-1] + "ied"
                if stem.endswith("y") and stem[-2:-1] not in "aeiou"
                else stem + "d"
                if stem.endswith("e")
                else stem + "ed"
            )
        return done.capitalize() if word[0].isupper() else done

    first = past(words[0]) if words else None
    if first is None:
        return title
    words[0] = first
    for i in range(1, len(words) - 1):
        if words[i] in ("and", "or") and (joined := past(words[i + 1])):
            words[i + 1] = joined
    return " ".join(words)


def size_text(n: int) -> str:
    """A file's size as people read it: "512 bytes", "12 KB", "3.4 MB" (an image under a kilobyte read "0 KB")."""
    return f"{n} bytes" if n < 1024 else f"{n // 1024} KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} MB"


def kfmt(n: float) -> str:
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.1f}K" if n >= 1e3 else f"{int(n)}"


def edit_note(data: dict[str, Any]) -> str:
    """What a context edit did, in tokens: "48.2K → ≈9.6K tokens (-80%)"; in items when no request has reported
    usage yet."""
    t0, t1 = int(data.get("tokens_before") or 0), data.get("tokens_after_est")
    if t0 and t1 is not None:
        note = f"{kfmt(t0)} → ≈{kfmt(t1)} tokens ({100 * (t1 - t0) / t0:+.0f}%)"
    else:
        note = f"{data['before']} → {data['after']} items"
    images = int(data.get("images_after") or 0) - int(data.get("images_before") or 0)
    if images:
        note += f" · {images:+d} image{'s' if abs(images) != 1 else ''}"
    return note


def viewed_note(viewed: list[dict[str, Any]]) -> str:
    """The images a model put into its context to view them: "2 images · 1400×954, 1400×954"."""
    sizes = [f"{v['w']}×{v['h']}" if v.get("w") else f"{v.get('kb', 0)} KB" for v in viewed]
    shown = ", ".join(sizes[:3]) + (f", +{len(sizes) - 3}" if len(sizes) > 3 else "")
    return f"{len(viewed)} image{'s' if len(viewed) != 1 else ''} · {shown}"


def cost_text(agent: Agent, long: bool = True) -> str:
    m = agent.meta
    if not m.get("cost_known", True) or not m["input_tokens"]:
        return ""
    if m.get("auth") == "chatgpt":
        return f"≈${m['cost_usd']:.2f}" + (" at API prices" if long else "")
    return f"${m['cost_usd']:.2f}"


def status_text(agent: Agent) -> str:
    m, cfg = agent.meta, agent.cfg
    cached = f" ({100 * m['cached_tokens'] / m['input_tokens']:.0f}% cached)" if m["input_tokens"] else ""
    cost = f" · {cost_text(agent)}" if cost_text(agent) else ""
    window = cfg.get("context_window")
    used = (
        f"{kfmt(m['last_context_tokens'])}/{kfmt(window)} ({100 * m['last_context_tokens'] / window:.0f}%)"
        if window
        else kfmt(m["last_context_tokens"])
    )
    return (
        f"{cfg['model']} · {cfg.get('reasoning_effort')} · context {used} · "
        f"session in {kfmt(m['input_tokens'])}{cached} out {kfmt(m['output_tokens'])}{cost}"
    )


def context_share(agent: Agent) -> float | None:
    """The share of the context window the last request used, or None before the first one."""
    window, used = agent.cfg.get("context_window"), agent.meta.get("last_context_tokens") or 0
    return min(1.0, used / window) if window and used else None


def connection_text(cfg: dict[str, Any]) -> str:
    """How a connection is named for the person: its built-in service, host, or API format."""
    name = str(cfg.get("api_format") or "openai-responses")
    try:
        prov = providers.get(name)
    except ValueError:
        return name
    base = str(cfg.get("api_base") or prov.api_base).rstrip("/")
    service = fhl_config.service_of(name, base)
    if service:
        return str(fhl_config.SERVICES[service]["label"])
    own = str(prov.api_base or "").rstrip("/")
    if base and base != own:
        return urlparse_host(base)
    return str(providers.API_FORMAT_NAMES.get(name, name))


def footer_parts(agent: Agent) -> tuple[str, str]:
    """The footer around its context bar: model and effort before it, cost after."""
    m, cfg = agent.meta, agent.cfg
    after = []
    if cost_text(agent, long=False) and m.get("cost_usd", 0) >= 0.01:
        after.append(cost_text(agent, long=False))
    head = " · ".join([str(cfg.get("model")), str(cfg.get("reasoning_effort"))])
    return head, " · ".join(after)


def key_text(env: str) -> str:
    """The key a session signs with, named as /status lists the credentials: "NAME saved" or "NAME in the
    environment" ("" for none)."""
    return (
        f"{env} in the environment"
        if env and os.environ.get(env)
        else f"{env} saved"
        if env and providers.api_key(env)
        else ""
    )


NAME_A_KEY = "--api-key-env names one"  # ends what plan_text says of another address that is sent no key


def plan_text(agent: Agent) -> str:
    """How this session signs its requests: which credential, and the service when it is not the provider's own
    (a gateway). Its words match /status's list of credentials, so the two never seem to disagree."""
    api_format = str(agent.cfg.get("api_format") or "openai-responses")
    env = str(agent.cfg.get("api_key_env") or "")
    base = str(agent.cfg.get("api_base") or "").rstrip("/")
    own = str(getattr(providers.get(api_format), "api_base", "") or "").rstrip("/")
    via = f" via {urlparse_host(base)}" if base and own and base != own else ""
    # The provider's own key is not sent to another address, so "set OPENAI_API_KEY" would not help there.
    unnamed = f"no API key{via}: {NAME_A_KEY}" if via and not env else ""
    if api_format == "anthropic":
        key = key_text(env)
        return (
            f"Anthropic API{via} · {key}"
            if key
            else f"Anthropic API · {unnamed}"
            if unnamed
            else "Anthropic API · no key: fhl login anthropic"
        )
    if api_format == "openai-chat":
        return f"{agent.cfg.get('api_base') or 'set api_base'} · {key_text(env) or 'no API key'}"
    kind = agent.meta.get("auth") or ""
    if plan_signs(agent.cfg):
        return f"Using ChatGPT plan · Manage usage: {auth.USAGE_URL}"
    if key_text(env):
        return f"Using {key_text(env)}{via}"
    if kind == "api_key":
        return f"Using an API key{via}"
    return unnamed[0].upper() + unnamed[1:] if unnamed else "Not signed in: /login, or set OPENAI_API_KEY"


def user_item_text(item: Any) -> str:
    """The text of a message the person sent (any provider's format); "" for other items."""
    if not isinstance(item, dict) or item.get("role") != "user":
        return ""
    content = item.get("content")
    if isinstance(content, str):
        return content
    return " ".join(str(b.get("text", "")) for b in content or [] if isinstance(b, dict))


def short_path(p: Path) -> str:
    home = str(Path.home())
    s = str(p)
    return "~" + s[len(home) :] if s == home or s.startswith(home + os.sep) else s


# ---- Markdown in the terminal ------------------------------------------------------------------------------------- #
# headings bold (the first level also italic and underlined) without their #s; code blocks unindented and unboxed;
# "-" and "1." for list items; tables in full boxes; a rule is "---"
class _Heading(Heading):
    def __rich_console__(self, console: Console, options: Any) -> Any:
        self.text.justify = "left"
        yield self.text


class _CodeBlock(CodeBlock):
    def __rich_console__(self, console: Console, options: Any) -> Any:
        code = str(self.text).rstrip()
        if self.lexer_name in ("", "text", "default", "plaintext"):
            yield Text(code, style="markdown.code")
            return
        yield Syntax(code, self.lexer_name, theme=self.theme, word_wrap=True, background_color="default")


class _ListItem(ListItem):
    def render_bullet(self, console: Console, options: Any) -> Any:
        lines = console.render_lines(self.elements, options.update(width=options.max_width - 2), style=self.style)
        for first, line in loop_first(lines):
            yield Segment("- " if first else "  ", console.get_style("markdown.item.bullet", default="none"))
            yield from line
            yield Segment("\n")

    def render_number(self, console: Console, options: Any, number: int, last_number: int) -> Any:
        width = len(str(last_number)) + 2
        lines = console.render_lines(self.elements, options.update(width=options.max_width - width), style=self.style)
        for first, line in loop_first(lines):
            yield Segment(
                f"{number}.".ljust(width) if first else " " * width,
                console.get_style("markdown.item.number", default="none"),
            )
            yield from line
            yield Segment("\n")


class _Table(TableElement):
    def __rich_console__(self, console: Console, options: Any) -> Any:
        table = Table(box=box.SQUARE, show_lines=True, style="markdown.table.border")
        if self.header is not None and self.header.row is not None:
            for column in self.header.row.cells:
                heading = column.content.copy()
                heading.justify = "center"
                table.add_column(heading)
        if self.body is not None:
            for row in self.body.rows:
                table.add_row(*[cell.content for cell in row.cells])
        yield table


class _Rule(HorizontalRule):
    def __rich_console__(self, console: Console, options: Any) -> Any:
        yield Text("---", style="markdown.hr")


class Md(Markdown):
    elements: ClassVar[dict[str, Any]] = {
        **Markdown.elements,
        "heading_open": _Heading,
        "fence": _CodeBlock,
        "code_block": _CodeBlock,
        "list_item_open": _ListItem,
        "table_open": _Table,
        "hr": _Rule,
    }

    def __init__(self, text: str, code_theme: Any = "ansi_dark") -> None:
        # show links as text and address: terminal hyperlinks (OSC 8) came out of the full screen as "8;id=…;https://…"
        super().__init__(clean(text), code_theme=code_theme, hyperlinks=False)


def _draws_nothing(out: Any) -> bool:
    """Whether a block's build has no lines to show yet: a Deferred then yields nothing, not a blank line."""
    if out is None:
        return True
    if isinstance(out, Text):
        return not out.plain
    if isinstance(out, Group):
        return not out.renderables
    return isinstance(out, str) and not out


class Deferred:
    """A renderable built when it is drawn, at the width it is drawn at: the full screen draws its log again when
    the terminal's width changes (a resize, Cmd+/Cmd-), and what was fitted to the old width is fitted anew."""

    def __init__(self, build: Any, tag: str = "") -> None:
        self.build = build
        self.redraw: Any = None  # set by the full screen's log once printed there
        self.tag = tag  # "user": a message of yours, which Alt-↑ and Alt-↓ move between

    def bind(self, redraw: Any) -> None:
        self.redraw = redraw

    def changed(self) -> None:
        """Draw it again where it was printed (the full screen only; elsewhere it is printed once, when final)."""
        if self.redraw:
            self.redraw()

    def __rich_console__(self, console: Console, options: Any) -> Any:
        out = self.build()
        if not _draws_nothing(out):
            yield out


# a run of shell commands is summed up by kind: what it searched, read and listed, and what else it ran
KINDS = {
    "search": ("Searching for", "Searched for", "pattern", "patterns"),
    "read": ("Reading", "Read", "file", "files"),
    "list": ("Listing", "Listed", "directory", "directories"),
    "run": ("Running", "Ran", "shell command", "shell commands"),
}
SEARCH = {"grep", "rg", "ag", "ack", "find", "fd", "git grep"}
READ = {"cat", "head", "tail", "less", "more", "nl", "wc", "bat"}
LIST = {"ls", "tree", "du", "exa", "eza"}

# writes to a file (not to /dev/null or another descriptor): `cat > f << EOF` writes, it does not read
WRITES = re.compile(r"(?<![0-9&])>>?\s*(?!/dev/null\b|&)\S|\btee\b|\bsed\s+(?:-\w+\s+)*-i|\s-(?:delete|exec)\b")


def command_kind(command: str) -> str:
    """search, read, list or run, from the first command that is not a cd or an export. What writes a file is run."""
    if WRITES.search(command):
        return "run"
    for seg in re.split(r"\s*(?:&&|\|\||;|\||\n)\s*", command.strip()):
        words = seg.split()
        if not words or words[0] in ("cd", "export", "set", "source", ".", "pushd", "popd"):
            continue
        first = "git grep" if words[:2] == ["git", "grep"] else words[0]
        return "search" if first in SEARCH else "read" if first in READ else "list" if first in LIST else "run"
    return "run"


def summary_text(commands: list[str], active: bool) -> Text:
    """ "Read 2 files, ran 1 shell command", or while one runs "Reading 2 files, running 1 shell command…"."""
    counts: dict[str, int] = {}
    for c in commands:
        k = command_kind(c)
        counts[k] = counts.get(k, 0) + 1
    t = Text()
    for i, kind in enumerate(k for k in KINDS if k in counts):
        doing, did, one, many = KINDS[kind]
        verb = doing if active else did
        n = counts[kind]
        t.append((verb if i == 0 else ", " + verb[0].lower() + verb[1:]) + " ")
        t.append(str(n), style="bold")
        t.append(" " + (one if n == 1 else many))
    if active:
        t.append("…")
    return t


ESCAPES = re.compile(
    r"\x1b\[[0-9;?<>=]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Z0-9]"
    r"|[\x00-\x08\x0b-\x1f\x7f]"
)


def clean(text: Any) -> str:
    """Text from the model or a command with terminal control sequences removed: written raw, they act on the
    terminal (clear the screen, move the cursor, set the clipboard) instead of being read. Newlines and tabs stay."""
    return ESCAPES.sub("", str(text))


def paste_lines(data: str) -> int:
    """Lines in pasted text as an editor counts them: a newline at the end starts no line of its own."""
    return data.removesuffix("\n").count("\n") + 1


STOPPED = "[stopped]"  # the result of a command the person stopped with Esc, which never sent one


def bash_parts(result: str) -> tuple[str, bool, str]:
    """A bash result as (output, succeeded, status such as "2.0s" or "exit 1 · 2.0s")."""
    body, _, tail = result.rpartition("\n")
    if not tail.startswith("["):
        body, tail = result, ""
    ok = tail.startswith("[exit 0")
    parts = tail.strip("[]").split(", ") if tail else ["not run"]
    return body, ok, " · ".join(parts[1:] if ok else parts)


class Commands:
    """The shell commands between two other things on the thread, shown as one summary line once they are done."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []  # command, result (None while it runs)
        self.details: list[Deferred] = []  # one block per command in the full-screen log
        self.block: Deferred | None = None  # the summary line
        self.printed = False
        self.shown = False  # the activity area showed this run's command line since the last model call/redraw


def tail_lines(body: str, limit: int, hint: str = "") -> list[str]:
    """The last *limit* lines of a command's output, where a failure says why; what is left out is counted first."""
    lines = body.rstrip("\n").splitlines()
    if len(lines) <= limit:
        return lines
    return [f"… +{len(lines) - limit + 1} earlier lines{hint}"] + lines[-(limit - 1) :]


_rich_wrap = Text.wrap


def _wrap(self: Text, console: Console, width: int, **kwargs: Any) -> Lines:
    """Text.wrap, and on the full screen a mark at the end of each line it wrapped, which a copy joins to the next
    (rich wraps a line of the text on its own and does not say where it did)."""
    if not isinstance(console.file, tui.ScreenLog):
        return _rich_wrap(self, console, width, **kwargs)
    out = Lines()
    for piece in self.split(allow_blank=True):
        lines = list(_rich_wrap(piece, console, width, **kwargs))
        if len(lines) > 1:
            source = piece.copy()
            source.expand_tabs(kwargs.get("tab_size", 8))
            text, at = source.plain, 0
            for k, line in enumerate(lines[:-1]):
                shown, after = line.plain.strip(), lines[k + 1].plain.strip()
                if not shown or not after:
                    continue
                at = text.find(shown, at)
                end = at + len(shown) if at >= 0 else -1
                nxt = text.find(after, end) if end >= 0 else -1
                mark = tui.WRAP_JOIN if nxt == end >= 0 else tui.WRAP_SPACE
                at = max(nxt, 0)
                cut = len(line.plain.rstrip())
                head, tail = line.divide([cut]) if cut < len(line) else (line, Text())
                head.append(mark)
                head.append_text(tail)
                lines[k] = head
        out.extend(lines)
    return out


Text.wrap = _wrap  # type: ignore[method-assign]


def gutter(console: Console, mark: Text, body: Any, rest: Text | None = None) -> Text:
    """*body* rendered beside *mark* (before its first line) and *rest* (before the others; blank by default),
    without padding: no trailing spaces, and no blank lines above or below (rich puts them around lists and tables)."""
    rest = rest if rest is not None else Text(" " * mark.cell_len)
    screen = isinstance(console.file, tui.ScreenLog)
    rows = []
    for line in console.render_lines(
        body, console.options.update(width=max(console.width - mark.cell_len, 10)), pad=False
    ):
        segs = [seg for seg in line if not seg.control]
        while segs and not segs[-1].text.rstrip() and not _shaded(segs[-1]):
            segs.pop()
        if segs and not _shaded(segs[-1]):
            segs[-1] = Segment(segs[-1].text.rstrip(), segs[-1].style)
        rows.append(segs)
    while rows and not rows[0]:
        rows.pop(0)
    while rows and not rows[-1]:
        rows.pop()
    out = Text()
    for i, segs in enumerate(rows):
        if i:
            out.append("\n")
        out.append_text(mark if i == 0 else rest)
        if screen:  # a copy starts after it: the thread and the › are not the text
            out.append(tui.TEXT_START)
        for seg in segs:
            out.append(seg.text, seg.style)
    return out


def _shaded(seg: Segment) -> bool:
    bg = seg.style.bgcolor if seg.style else None
    return bg is not None and not bg.is_default


def shimmer(text: str, now: float, p: dict[str, str], theme: str) -> list[tuple[str, str]]:
    """*text* with a slow band of light running along it, in the accent's own hue."""
    return [(f"fg:{c}", ch) for c, ch in zip(meter.shimmer(len(text), now, p, theme == "dark"), text)]


# ----------------------------------------------------------------------------------------------------------------- #
class Spinner:
    """The activity line for headless runs on a terminal (stderr); interactively the input area shows it instead."""

    def __init__(self, stream: Any, draw: bool = True, paint: Any = None) -> None:
        self.stream = stream
        # (frame, words) as the text to write, colours included; without one, the terminal's own magenta and faint
        self.paint = paint or (lambda frame, words: f"\033[35m{frame}\033[0m \033[2m{words}\033[0m")
        self.enabled = draw and bool(getattr(stream, "isatty", lambda: False)())
        self._stop: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self.label: str | None = None
        self.t0 = 0.0

    def start(self, label: str) -> None:
        self.stop()
        self.label, self.t0 = label, time.time()
        if not self.enabled:
            return
        stop, t0 = threading.Event(), self.t0

        def spin() -> None:
            i = 0
            while not stop.wait(0.12):
                self.stream.write(
                    "\r" + self.paint(FRAMES[i % len(FRAMES)], f"{label}… {tui.duration(time.time() - t0)}") + "\033[K"
                )
                self.stream.flush()
                i += 1

        self._stop, self._thread = stop, threading.Thread(target=spin, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.label = None
        if self._thread and self._stop:
            self._stop.set()
            self._thread.join()
            self._thread = self._stop = None
            self.stream.write("\r\033[K")
            self.stream.flush()


class Renderer:
    """Shows what the agent does. *live* (interactive): a tool call is printed once it ends, with its outcome, while
    the input area shows it running; otherwise its header is printed when it starts."""

    THINKING = ("titles", "full", "off")
    TITLE = re.compile(r"^\s*\*\*(.+?)\*\*\s*", re.DOTALL)

    def __init__(
        self,
        console: Console,
        thinking: str = "titles",
        draw_spinner: bool = True,
        *,
        live: bool = False,
        workdir: Path | None = None,
        theme: str | None = None,
    ) -> None:
        self.c = console
        self.live = live
        self.workdir = Path(workdir) if workdir else Path.cwd()
        self.spinner = Spinner(console.file, draw=draw_spinner and not live, paint=self.paint_spinner)
        self.open: str | None = None  # "text" or "reasoning" while streamed lines are in progress
        self.partial = ""  # the streamed line not yet complete
        self.md: list[str] = []  # reply lines waiting for the end of their Markdown block
        self.fence = False  # inside a ``` code block
        self.in_reply = False  # the current reply already has its bullet
        self.thinking = thinking if thinking in self.THINKING else "titles"
        self.summary = ""  # the reasoning summary part being streamed
        self.summary_shown = 0  # where the paragraph after its title starts
        self.printed = False  # anything on screen yet (items are separated by a line)
        self.in_turn = False  # inside a turn: items hang off the thread, gaps are " │"
        self.last_kind: str | None = None
        self.phase: str | None = None  # thinking | writing | tool, for the live activity line
        self.phase_t0 = 0.0
        self.tool: tuple[str, dict[str, Any]] | None = None
        self.title: str | None = None  # the reasoning step under way, shown in the activity line until it ends
        self.last_output: tuple[Any, str] | None = None
        self.group: Commands | None = None  # the shell commands under way (live)
        self.live_blocks = False  # the console can draw a printed block again (the full screen)
        self.expanded = False  # ctrl+o on the full screen: every command with its whole output
        self.stream_chars = 0  # streamed this turn, for the status line's token count
        self.retrying: str | None = None  # why the model call is being tried again, for the activity line
        self.retry_until = 0.0  # when it is tried again, for the line's countdown
        self.heard = False  # a byte of this model call has come back
        self.server = "the server"  # who is waited for, by its host name
        self.tool_file: str | None = None  # where the running command's output is being written
        self.shown_header: tuple[str, str] | None = None  # (command, clock) of the last command shown there
        self.followed: tuple[int, int, int] | None = None  # output stat the expanded view last drew it at
        self.logc: Any = None  # the full screen's LogConsole: lets a retry take a cut reply back
        self.call_state: tuple[Any, ...] | None = None
        self.set_theme(style.detect(theme))

    def paint_spinner(self, frame: str, words: str) -> str:
        """The headless activity line in the theme's colours, as far as this terminal can show them."""
        system = COLOR_SYSTEMS.get(self.c.color_system or "")
        return (
            self.c.get_style("accent").render(frame, color_system=system)
            + " "
            + self.c.get_style("dim").render(words, color_system=system)
        )

    def doing(self) -> str:
        """What the model is doing right now, for the activity line: the reasoning step under way by its title,
        else writing, running a command, or thinking. A call tried again counts down to its next attempt and says
        why; a call nothing has come back for yet says it waits for the server (no model thinks without a byte)."""
        if self.tool and self.tool[0] == "bash":
            return "Running"
        if self.retrying:
            left = math.ceil(self.retry_until - time.time())
            return f"Retrying in {left}s · {self.retrying}" if left > 0 else f"Retrying now · {self.retrying}"
        if self.phase == "thinking" and not self.heard and time.time() - self.phase_t0 > WAIT_NOTE_S:
            return f"Waiting for {self.server} to answer"
        return self.title or {"writing": "Writing"}.get(self.phase or "", "Thinking")

    def output_head(self, limit: int) -> tuple[list[str], int]:
        """The first *limit* lines the running command has written and how many lines follow them, streamed in
        bounded chunks so a huge output is neither kept nor split whole. Trailing newlines start no extra blank
        lines, as in the finished output's rstrip("\\n").splitlines()."""

        def drain(f: Any, scan: Any) -> None:
            while True:  # the rest of a line too long to show
                rest = f.readline(LINE_CHARS)
                if not rest:
                    return
                scan(rest)
                if rest.endswith("\n"):
                    return

        path = self.tool_file
        if not path or limit <= 0:
            return [], 0
        raw_nl = tail_nl = 0
        has_text = False

        def scan(text: str) -> None:
            nonlocal raw_nl, tail_nl, has_text
            raw_nl += text.count("\n")
            body = text.rstrip("\n")
            if body:
                has_text = True
                tail_nl = len(text) - len(body)
            else:
                tail_nl += len(text)

        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                command = str(self.tool[1].get("command", "")) if self.tool and self.tool[0] == "bash" else None
                if command is not None:
                    if f.read(len(f"$ {command}\n")) != f"$ {command}\n":
                        return [], 0
                else:
                    first = f.readline(LINE_CHARS)
                    if first.startswith("$ "):
                        if not first.endswith("\n"):  # the header line is not complete yet, or is a long command
                            drain(f, lambda _text: None)
                    else:
                        f.seek(0)
                lines: list[str] = []
                while len(lines) < limit:
                    line = f.readline(LINE_CHARS)
                    if not line:
                        break
                    scan(line)
                    body = line.rstrip("\n")
                    if not line.endswith("\n"):
                        if len(line) == LINE_CHARS:
                            body += "…"
                        drain(f, scan)
                    lines.append(body)
                while True:
                    chunk = f.read(1 << 20)
                    if not chunk:
                        break
                    scan(chunk)
        except OSError:
            return [], 0
        total = raw_nl - tail_nl + 1 if has_text else 0
        if total > limit:
            return lines[:limit], total - limit
        return lines[:total], 0

    def mark_followed(self) -> None:
        """Record the output stat the running command's expanded block was last drawn at."""
        self.followed = None
        if self.tool_file:
            try:
                st = os.stat(self.tool_file)
            except OSError:
                return
            self.followed = (st.st_size, st.st_mtime_ns, st.st_ino)

    def set_theme(self, name: str) -> None:
        if getattr(self, "theme", None) == name:
            return
        if hasattr(self, "theme"):
            self.c.pop_theme()
        self.theme = name
        self.p = style.PALETTES[name]
        self.syntax = style.syntax_theme(self.p)
        self.c.push_theme(style.rich_theme(self.p))

    # ---- layout helpers ----------------------------------------------------------------------------------------- #
    def gap(self, kind: str, aside: bool = False) -> None:
        # Something said aside (a command typed mid-turn, a notice) leaves a running command's line to finish where it
        # is: ended here it stayed "Running …" for good and the command's output was printed again below.
        if not (aside and self.group and any(c["result"] is None for c in self.group.calls)):
            self.end_group()
        if kind != "reply":
            self.in_reply = False
        if self.printed:
            self.c.print(Text(PIPE, style="rule") if self.in_turn else "")
        self.printed, self.last_kind = True, kind

    def close_turn(self, text: Text) -> None:
        """End the thread with its closing branch: the turn's receipt, or what went wrong."""
        self.close_line()
        self.gap("done")
        self.c.print(Deferred(lambda: gutter(self.c, Text(CLOSE, style="rule"), text)), no_wrap=True, crop=False)
        self.in_turn = False

    def lead(self) -> Text:
        """What a line under the thread starts with: the thread while a turn is open, the same room without one."""
        return Text(PIPE + "  ", style="rule") if self.in_turn else Text("  ")

    def threaded(self, text: Text, lead: Text | None = None) -> Deferred:
        """*text* under the thread, wrapped to the width with the thread running down beside every line of it."""
        lead = lead or self.lead()
        return Deferred(lambda: gutter(self.c, lead, text, lead.copy()))

    def fit(self, text: str, margin: int = 7) -> str:
        return tui.fit(text, max(self.c.width - margin, 20))

    def rel(self, path: str) -> str:
        try:
            p = Path(path)
            return str(p.relative_to(self.workdir)) if p.is_absolute() and p.is_relative_to(self.workdir) else path
        except ValueError:
            return path

    def elbow(self, lines: list[str], style_: str = "dim", indent: str = INDENT) -> Text:
        t = Text()
        for i, line in enumerate(lines):
            t.append("\n" if i else "")
            t.append(indent, style="rule")
            t.append(self.fit(clean(line), len(INDENT) + 1), style=style_)
        return t

    # ---- streamed text ------------------------------------------------------------------------------------------ #
    def close_line(self) -> None:
        self.spinner.stop()
        if self.open:
            if self.partial:
                self.emit(self.partial, self.open)
            self.partial, self.open = "", None
        self.flush_md()

    def flush_md(self) -> None:
        if not self.md:
            return
        text, self.md, self.fence = "\n".join(self.md), [], False
        self.reply(text)

    def reply(self, text: str, mark_style: str = "") -> None:
        rest = Text(PIPE + "  ", style="rule")
        if self.in_reply:
            self.c.print(Text(PIPE, style="rule"))
            mark = rest
        else:
            self.gap("reply")
            self.in_reply = True
            mark = Text(BRANCH, style="rule")
            if mark_style:
                mark.append("✓ ", style=mark_style)
        self.c.print(Deferred(lambda: gutter(self.c, mark, Md(text, self.syntax), rest)), no_wrap=True, crop=False)
        self.last_kind = "reply"

    def write(self, text: str, kind: str) -> None:
        """Streamed text is shown a line at a time, as each line completes."""
        if self.open != kind:
            self.close_line()
            self.open = kind
        if kind == "text":
            self.phase = "writing"
        if not self.spinner.enabled:
            self.spinner.label = self.spinner.label or ("writing" if kind == "text" else "thinking")
        else:
            self.spinner.stop()
        self.partial += text
        while "\n" in self.partial:
            line, self.partial = self.partial.split("\n", 1)
            self.emit(line, kind)

    def emit(self, line: str, kind: str) -> None:
        """Reply text is rendered as Markdown a block at a time: at a blank line, or when a code fence closes."""
        if kind == "reasoning":
            self.flush_md()
            if line.strip():
                self.c.print(self.threaded(Text(clean(line), style="dim italic"), Text(PIPE + " ", style="rule")))
            return
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            self.md.append(line)
            self.fence = not self.fence
            if not self.fence:
                self.flush_md()
        elif self.fence:
            self.md.append(line)
        elif not stripped:
            self.flush_md()
        else:
            self.md.append(line)

    def retry(self, data: dict[str, Any], *, fallback: bool = False) -> None:
        """A model call is tried again. What the failed attempt had already streamed comes off the screen (the
        retry streams the whole reply again); on the full screen the activity line says why, elsewhere a line."""
        self.spinner.stop()
        self.phase, self.phase_t0 = "thinking", time.time()
        streamed = self.partial or self.md or self.open
        self.partial, self.open, self.md, self.fence = "", None, [], False
        self.summary, self.summary_shown, self.title = "", 0, None
        if self.call_state is not None:
            mark, self.printed, self.last_kind, self.in_reply, self.stream_chars = self.call_state
            if self.logc is not None:
                self.logc.drop_from(mark)
                streamed = False
        reason = str(data.get("reason") or "")
        status = (
            f"HTTP {data['status']}"
            if data.get("status")
            else "connection cut"
            if "cut" in reason
            else "connection refused"
            if "refused" in reason
            else "no answer"
            if "answer" in reason or "reach" in reason
            else reason or "failed"
        )
        detail = str(data.get("detail") or "")
        if "refused" in reason and not data.get("status"):
            detail = f"is the server running at {self.server}?"
        self.retrying = f"{status}: {detail}" if detail else status
        attempt, maximum = data.get("attempt", 1), data.get("max_retries")
        if data.get("waiting_for_network"):
            self.retrying = "Waiting for network · " + self.retrying
        if not fallback:
            self.retrying += (
                f" · {data.get('layer', 'stream')} retry {attempt}/{maximum}"
                if maximum is not None
                else f" · attempt {attempt + 1}"
            )
        self.retry_until = data.get("retry_at") or time.time() + float(data.get("wait_s") or 0)
        if fallback:
            self.notice(self.retrying, "warn")
        elif not self.live:
            said = f": {data['detail']}" if data.get("detail") else ""
            count = f"retry {attempt}/{maximum}" if maximum is not None else f"attempt {attempt + 1}"
            self.notice(f"⚠ {data.get('reason')}{said}; retrying in {data.get('wait_s', 0):.1f}s ({count})", "warn")
        if streamed:  # printed where it cannot be taken back
            self.notice("The reply was cut off; it starts again below.", "dim")
        self.spinner.start("thinking")

    def __call__(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "model_call":
            self.settle()
            # The model thinks again: drop the held command line, but keep the run open so commands across model
            # calls share one summary line. A command still reporting keeps its line, as in gap() for a notice.
            if self.group is not None and not any(c["result"] is None for c in self.group.calls):
                self.clear_activity()
            self.in_reply = False
            self.retrying, self.heard = None, False
            self.phase, self.phase_t0 = "thinking", time.time()
            self.call_state = (
                self.logc.mark() if self.logc is not None else 0,
                self.printed,
                self.last_kind,
                self.in_reply,
                self.stream_chars,
            )
            self.spinner.start("thinking")
        elif kind == "retry":
            self.retry(data)
        elif kind == "transport_fallback":
            self.retry({"reason": data["message"], "detail": data.get("detail", ""), "wait_s": 0}, fallback=True)
        elif kind == "stream":
            self.retrying, self.heard = None, True
            event, d = data["event"], data["data"]
            if event == "response.output_text.delta":
                self.settle()
                self.stream_chars += len(d.get("delta", ""))
                self.write(d.get("delta", ""), "text")
            elif event == "response.reasoning_summary_part.added":
                self.settle()
            elif event == "response.reasoning_summary_text.delta":
                self.stream_chars += len(d.get("delta", ""))
                self.summary += d.get("delta", "")
                self.find_title(final=False)
            elif event == "response.reasoning_summary_part.done":
                self.find_title(final=True)
            elif event in ("response.output_item.done", "response.completed"):
                self.settle()
                if self.open:
                    self.close_line()
                    if event != "response.completed":
                        self.spinner.start("thinking")
        elif kind == "tool_start":
            self.settle()
            self.tool_file = data.get("output")
            self.tool_start(data["name"], data["args"])
        elif kind == "tool_end":
            self.tool_end(data["name"], data["args"], str(data["result"]))
        elif kind == "compaction_start":
            self.spinner.start("compacting context")
        elif kind in ("compaction", "compaction_failed"):
            self.notice(compaction_note(data), "warn" if data.get("error") else "dim")
            self.spinner.start("thinking")
        elif kind == "transcript_edit":
            self.images_viewed(data) if data.get("viewed") else self.context_edit(data)
        elif kind == "delivered":
            self.user(str(data.get("text", "")))

    def find_title(self, final: bool) -> None:
        """Reasoning summaries arrive as "**Title**" followed by a paragraph. While the step is under way its title is
        the activity line; a summary without a bold title gets its first line once complete."""
        if self.title is not None:
            return
        match = self.TITLE.match(self.summary)
        if match:
            self.title, self.summary_shown = match.group(1).strip(), match.end()
        elif final and self.summary.strip():
            first = self.summary.strip().splitlines()[0]
            self.title, self.summary_shown = first[:100], self.summary.index(first) + len(first)

    def settle(self, finished: bool = True) -> None:
        """A reasoning step has ended: titles mode leaves one line in the past tense ("◇ Clarified …"), full mode
        adds the paragraph, off shows nothing. A step cut short keeps its -ing title. The full text stays in the
        transcript either way."""
        self.find_title(final=True)
        title, body = self.title, self.summary[self.summary_shown :].strip()
        self.title, self.summary, self.summary_shown = None, "", 0
        # the interactive conversation leaves thinking out unless /thinking full is set
        if title is None or self.thinking == "off" or (self.live and self.thinking != "full"):
            return
        self.close_line()
        self.gap("reasoning")
        line = Text(clean(past_tense(title) if finished else title))
        self.c.print(Deferred(lambda: gutter(self.c, Text(" ◇ "), line)))
        if self.thinking == "full":
            for line in body.splitlines():
                if line.strip():  # under its title, which starts a cell left of a reply
                    self.c.print(self.threaded(Text(clean(line), style="dim italic"), Text(PIPE + " ", style="rule")))
        self.spinner.start("thinking")

    # ---- people ------------------------------------------------------------------------------------------------- #
    def user(self, text: str, attachments: list[str] | None = None) -> None:
        self.close_line()
        self.gap("user")
        lines = text.splitlines() or [""]
        if len(lines) > 12:  # the end stays in sight: a question asked after a long paste is there
            lines = lines[:6] + [f"… {len(lines) - 9} more lines"] + lines[-3:]
        body = Text("\n".join(clean(line) for line in lines), style="bold")
        for label in attachments or []:
            body.append("\n⎿  " + label, style="dim")

        # a shaded band across the full width sets what you sent apart from the thread (the input stays clear)
        def band_() -> Text:
            band = Text(style="band")
            for i, line in enumerate(gutter(self.c, Text(" › ", style="accent.bold"), body).split("\n")):
                line.pad_right(max(self.c.width - line.cell_len, 0))
                band.append_text(Text("\n") + line if i else line)
            return band

        self.c.print(Deferred(band_, tag="user"), no_wrap=True, crop=True)
        self.in_turn = True

    def command(self, text: str) -> None:
        """A slash command as it was typed. Not on a band and not the start of a turn: it is a word to fhl,
        not to the model, and its answer follows right under it."""
        self.close_line()
        self.gap("command", aside=True)
        self.c.print(Deferred(lambda: gutter(self.c, Text(" › ", style="accent.bold"), Text(clean(text)))))

    def shell(self, command: str, rc: int, output: str) -> None:
        self.gap("shell")
        head = Text(" ! ", style="shell.bold")
        head.append(clean(command), style="shell")
        self.c.print(head)
        # your own command between turns has no thread to hang on
        # you ran it to see it: most of a screen of it stays in sight, not the model's six lines
        self.output_lines(
            output,
            "" if rc == 0 else f"exit {rc}",
            INDENT if self.in_turn else " " * len(INDENT),
            keep=max(self.c.height - 12, 20) if self.live else 40,
        )
        self.last_output = (head, output)

    def shell_stream(self, command: str) -> ShellStream:
        """Your own command as it runs: its output appears above while it runs, not below the waiting line and
        again above once it ends."""
        indent = INDENT if self.in_turn else " " * len(INDENT)
        keep = max(self.c.height - 12, 20) if self.live else 40
        return ShellStream(self, command, indent, keep)

    def info(self, renderable: Any, kind: str = "info") -> None:
        """A command's answer, indented under the command (beside the thread when a turn is under way)."""
        self.close_line()
        lead = self.lead()
        self.c.print(Deferred(lambda: gutter(self.c, lead, renderable, lead.copy())), no_wrap=True, crop=False)
        self.printed, self.last_kind = True, kind

    def notice(self, text: str, style_: str = "dim") -> None:
        self.close_line()
        self.gap("notice", aside=True)
        self.c.print(self.threaded(Text(clean(text), style=style_)))

    def interrupted(self) -> None:
        g = self.group
        if g and g.calls and g.calls[-1]["result"] is None:
            g.calls[-1]["result"] = STOPPED  # its run reads "Ran …", not "Running …", from here on
            if g.details:
                g.details[-1].changed()  # a running command's block says so until it is redrawn
        self.tool, self.tool_file = None, None
        self.phase, self.phase_t0 = "thinking", time.time()
        self.clear_activity()
        self.settle(finished=False)
        t = Text("Interrupted", style="err")
        t.append(" · tell the model what to do instead", style="dim")
        self.close_turn(t)

    # ---- tools -------------------------------------------------------------------------------------------------- #
    def header_parts(self, name: str, args: dict[str, Any], room: int) -> list[tuple[str, str]]:
        """A tool call as (style, text) pieces that fit in *room* cells: $ and the command (its first line, cut
        where the room ends), or the tool's name and arguments."""
        if name == "bash":
            lines = clean(args.get("command", "")).strip().splitlines() or [""]
            notes = []
            if len(lines) > 1:
                notes.append(("dim", f" +{len(lines) - 1} line{'s' * (len(lines) > 2)}"))
            try:
                if args.get("timeout_s"):
                    notes.append(("dim", f" · timeout {tui.duration(float(args['timeout_s']))}"))
            except TypeError, ValueError:
                pass
            room -= 2 + sum(len(text) for _, text in notes)
            return [("shell", "$ "), ("", tui.fit(lines[0], max(room, 12))), *notes]
        shown = tui.fit(clean(json.dumps(args, ensure_ascii=False)), max(room - len(str(name)) - 2, 12))
        return [("bold", str(name)), ("", f"({shown})")]

    def header(
        self,
        name: str,
        args: dict[str, Any],
        meta: Text | None = None,
        parts: list[tuple[str, str]] | None = None,
        lead: str = BRANCH,
    ) -> Text:
        """A branch of the thread: the tool call, and on its right what came of it. On a very wide terminal the
        right edge is taken as column 110, so the outcome stays within sight of the call."""
        edge = min(self.c.width, 110) - 1
        t = Text()
        t.append(lead, style="rule")
        room = edge - len(lead) - (meta.cell_len + 2 if meta else 0)
        for st, piece in parts or self.header_parts(name, args, room):
            t.append(piece, style=st or None)
        if meta:
            t.append(" " * max(2, edge - t.cell_len - meta.cell_len))
            t.append_text(meta)
        return t

    def tool_start(self, name: str, args: dict[str, Any]) -> None:
        self.close_line()
        self.followed = None  # a new command: what ctrl+o shows is drawn fresh
        self.tool, self.phase, self.phase_t0 = (name, args), "tool", time.time()
        if self.live and name == "bash":
            g = self.group
            if g is None:
                self.gap("tool")
                g = self.group = Commands()
                build = self.group_summary if self.live_blocks else self.group_text
                g.block = Deferred(lambda g=g, build=build: build(g))
            assert g.block is not None
            c = {"command": str(args.get("command", "")), "args": args, "result": None}
            i = len(g.calls)
            g.calls.append(c)
            if self.live_blocks:
                if not g.printed:
                    self.live_print(g.block)
                    g.printed = True
                else:
                    g.block.changed()
                self.mark_followed()  # before the block is drawn: anything written after is redrawn
                detail = Deferred(lambda g=g, c=c, i=i: self.command_text(g, c, i))
                g.details.append(detail)
                self.live_print(detail)
            return
        if self.live:
            return
        self.gap("tool")
        self.c.print(Deferred(lambda: self.header(name, args)))
        if name == "bash":
            self.spinner.start("running")

    def tool_end(self, name: str, args: dict[str, Any], result: str) -> None:
        self.spinner.stop()
        self.tool, self.phase, self.phase_t0 = None, "thinking", time.time()
        self.tool_file, self.heard = None, True
        if name == "bash" and self.live and self.group:
            g = self.group
            assert g.block is not None
            failed_before = len(self.failed(g))
            running = [c for c in g.calls if c["result"] is None]
            if running:
                running[0]["result"] = result
            body, ok, status = bash_parts(result)
            self.last_output = (
                Deferred(lambda: self.header(name, args, Text(status, style="dim" if ok else "err"))),
                body,
            )
            if g.printed:
                if running and g.details:
                    i = next(k for k, c in enumerate(g.calls) if c is running[0])
                    if i < len(g.details) and (self.expanded or not ok):
                        g.details[i].changed()  # a folded success stays empty: nothing to draw
                g.block.changed()
                failed = self.failed(g)
                if len(failed) > FAILED_SHOWN and len(failed) != failed_before:
                    # the last failure shown carries the "… and N more failed" line: refresh it when the count moved
                    last = failed[FAILED_SHOWN - 1]
                    k = next((k for k, c in enumerate(g.calls) if c is last), None)
                    if k is not None and k < len(g.details):
                        g.details[k].changed()
        elif name == "bash":
            body, ok, status = bash_parts(result)
            head = Deferred(lambda: self.header(name, args, Text(status, style="dim" if ok else "err")))
            if self.live:
                self.gap("tool")
                self.c.print(head)
            self.output_lines(body, "" if self.live or ok else status)
            self.last_output = (head, body)
        else:
            self.result(name, args, False, result.splitlines()[:3])

    def live_print(self, block: Deferred) -> None:
        """Print a block that redraws only itself when it changes, leaving the blocks after it untouched."""
        if self.logc is None:
            self.c.print(block, no_wrap=True, crop=False)
            return
        with self.logc.lock:  # no other print may slip in before the block's place in the log is taken
            self.c.print(block, no_wrap=True, crop=False)
            n = len(self.logc.blocks) - 1
            block.bind(lambda n=n: self.logc.redraw_at(n))

    def clear_activity(self) -> None:
        """Forget the held command line (and that this run showed it) while the run itself may stay open."""
        self.shown_header = None
        if self.group is not None:
            self.group.shown = False

    def end_group(self) -> None:
        """The run of commands is over: it becomes its summary line (printed now where it could not be drawn live)."""
        g, self.group = self.group, None
        self.clear_activity()
        if g is None or g.block is None:
            return
        if g.printed:
            g.block.changed()
        else:
            self.c.print(g.block, no_wrap=True, crop=False)

    def failed(self, g: Commands) -> list[dict[str, Any]]:
        return [c for c in g.calls if c["result"] not in (None, STOPPED) and not bash_parts(c["result"])[1]]

    def group_summary(self, g: Commands) -> Text:
        """Summary line: "Ran 2 shell commands" once done, "Running …" while one runs (the activity line names
        it and times it), with how many failed or stopped. The full-screen log redraws only this line on every
        command; each command's own block sits under it."""
        commands = [c["command"] for c in g.calls]
        running = bool(g.calls) and g.calls[-1]["result"] is None
        line = summary_text(commands, active=running)
        failed = self.failed(g)
        if not running:
            line.stylize("dim")
        if failed:
            line.append(f" · {len(failed)} failed", style="err")
        if any(c["result"] == STOPPED for c in g.calls):
            line.append(" · stopped", style="dim")
        return gutter(self.c, Text(BRANCH, style="rule"), line, Text(PIPE + "  ", style="rule"))

    def group_text(self, g: Commands) -> Text:
        """The whole run printed once (inline): its summary, then a failed command's end of output under it."""
        t = self.group_summary(g)
        failed = self.failed(g)
        for c in failed[:FAILED_SHOWN]:
            t.append("\n")
            t.append_text(self.failure(c))
        if len(failed) > FAILED_SHOWN:
            t.append("\n")
            t.append_text(self.overflow_note(g))
        return t

    def overflow_note(self, g: Commands) -> Text:
        """How many failures a folded run leaves out (ctrl+o shows every command)."""
        more = f"… and {len(self.failed(g)) - FAILED_SHOWN} more failed"
        more += " (ctrl+o for every command)" if self.live_blocks else ""  # inline ctrl+o shows only the last one
        lead = Text(PIPE + "    ", style="rule")
        return gutter(self.c, lead, Text(more, style="dim"), lead)

    def command_text(self, g: Commands, c: dict[str, Any], i: int) -> Text:
        """One command under the live summary in the full-screen log: a failure's end of its output (the last one
        shown carries the overflow line), or with ctrl+o the command's whole output; empty (no line at all) while
        there is nothing to show for it."""
        if self.expanded:
            t = Text() if i == 0 else Text(PIPE + "\n", style="rule")
            t.append_text(self.command_detail(c, c is g.calls[-1]))
            return t
        failed = self.failed(g)
        rank = next((k for k, f in enumerate(failed) if f is c), None)
        if rank is None or rank >= FAILED_SHOWN:
            return Text("")
        t = self.failure(c)
        if rank == FAILED_SHOWN - 1 and len(failed) > FAILED_SHOWN:
            t.append("\n")
            t.append_text(self.overflow_note(g))
        return t

    def failure(self, c: dict[str, Any]) -> Text:
        """A failed command under its run's summary: the command, how it ended, and the end of its output, which is
        where the reason usually is."""
        body, _, status = bash_parts(c["result"])
        t = self.header("bash", c["args"], Text(status, style="err"), lead=PIPE + "    ")
        hint = "" if not self.live_blocks else " (ctrl+o for all of it)" if self.c.width >= 56 else " (ctrl+o)"
        for line in tail_lines(body, FAILED_LINES, hint):
            t.append("\n")
            t.append(PIPE + "      ", style="rule")
            t.append(self.fit(clean(line), 9), style="dim")
        return t

    def command_detail(self, c: dict[str, Any], last: bool) -> Text:
        """ctrl+o: one command whole (a heredoc's every line), how it ended and all of its output, or what the
        running one has written so far."""
        t = Text()
        more = 0
        if c["result"] is None:
            t.append_text(self.header("bash", c["args"], Text("running", style="accent")))
            lines, more = self.output_head(LINES_SHOWN) if last else ([], 0)
        else:
            body, ok, status = bash_parts(c["result"])
            t.append_text(self.header("bash", c["args"], Text(status, style="dim" if ok else "err")))
            lines = body.rstrip("\n").splitlines()
            if len(lines) > LINES_SHOWN:
                more, lines = len(lines) - LINES_SHOWN, lines[:LINES_SHOWN]
        for line in str(c["args"].get("command", "")).strip().splitlines()[1:]:
            t.append("\n")
            t.append(PIPE + "  ", style="rule")
            t.append(self.fit(clean("  " + line.expandtabs(4)), 5))
        if c["result"] is None and last and not any(line.strip() for line in lines) and not more:
            return t
        if not lines and not more:
            lines = ["(no output)"] if c["result"] is not None else lines
        lines = [*lines, f"… +{more} lines"] if more else lines
        for line in lines:
            t.append("\n")
            t.append(INDENT, style="rule")
            t.append(self.fit(clean(line), len(INDENT) + 1), style="dim")
        return t

    def result(self, name: str, args: dict[str, Any], ok: bool, lines: list[str]) -> None:
        if self.live:
            self.gap("tool")
            self.c.print(Deferred(lambda: self.header(name, args, None if ok else Text("failed", style="err"))))
        self.c.print(Deferred(lambda: self.elbow(lines, "dim" if ok else "err")))

    def status_text(self, status: str, indent: str = INDENT) -> Text:
        out = Text()
        out.append(indent, style="rule")
        out.append(clean(status), style="err")
        return out

    def output_text(
        self, lines: list[str], status: str = "", indent: str = INDENT, keep: int = 6, *, hint: bool = True
    ) -> Text:
        if len(lines) > keep:
            head, tail = keep // 2, keep - keep // 2 - 1
            more = f"… +{len(lines) - head - tail} lines" + (
                " (ctrl+o for all of it)" if self.live_blocks and hint else ""
            )
            lines = lines[:head] + [more] + lines[-tail:]
        out = self.elbow(lines or ["(no output)"], "dim", indent)
        if status:
            out.append("\n")
            out.append_text(self.status_text(status, indent))
        return out

    def output_lines(self, body: str, status: str = "", indent: str = INDENT, keep: int = 6) -> None:
        lines = body.rstrip("\n").splitlines()
        self.c.print(Deferred(lambda: self.output_text(lines, status, indent, len(lines) if self.expanded else keep)))

    def expand_last(self) -> None:
        if not self.last_output:
            return
        head, text = self.last_output
        self.close_line()
        self.gap("expand")
        self.c.print(head)
        self.c.print(Deferred(lambda: self.elbow(text.rstrip("\n").splitlines() or [""])), no_wrap=True, crop=False)

    def context_edit(self, data: dict[str, Any]) -> None:
        """The line the context-edit stage ends on, printed the same way (meter.Slam.line)."""
        self.close_line()
        self.gap("edit")
        t = Text(" ◆ ")
        t.append(
            "You edited the context" if data.get("when") == "between turns" else "The model edited its own context",
            style="bold",
        )
        t.append(" · ", style="dim")
        t.append(edit_note(data))
        self.c.print(t)

    def images_viewed(self, data: dict[str, Any]) -> None:
        """A transcript edit that only put images in, the way the prompt tells the model to view one: a branch of the
        thread like a tool call, not the context-edit stage."""
        self.close_line()
        self.gap("tool")
        t0, t1 = int(data.get("tokens_before") or 0), data.get("tokens_after_est")
        meta = (
            Text(f"≈{'+' if t1 >= t0 else '-'}{kfmt(abs(t1 - t0))} tokens", style="dim")
            if t0 and t1 is not None
            else None
        )
        self.c.print(
            self.header("view_image", {}, meta, parts=[("accent", "◉ "), ("", "Viewed " + viewed_note(data["viewed"]))])
        )

    # ---- replay of a resumed session ---------------------------------------------------------------------------- #
    def cut_note(self) -> None:
        self.c.print(
            self.threaded(
                Text(
                    "… the rest of this reply was not kept in the log (sessions before this version cut long replies)",
                    style="dim",
                ),
                Text(PIPE + "  ", style="rule"),
            )
        )

    def replay(self, entry: dict[str, Any]) -> None:
        k = entry["kind"]
        if k == "user":
            n = int(entry.get("images") or 0)
            self.user(entry["text"], [f"{n} image{'s' * (n != 1)}"] if n else None)
        elif k == "assistant":
            self.close_line()
            self.in_reply = False
            self.write(entry["text"] + "\n", "text")  # the same Markdown blocks as when it streamed
            self.close_line()
            if entry.get("partial"):
                self.cut_note()
        elif k == "finish":
            self.in_reply = False
            if entry["summary"].strip():
                self.reply(entry["summary"], mark_style="ok")
            if entry.get("partial"):
                self.cut_note()
        elif k == "edit":
            data = {
                "when": "between turns" if entry["you"] else "",
                "before": entry["before"],
                "after": entry["after"],
                "tokens_before": entry.get("tokens_before"),
                "tokens_after_est": entry.get("tokens_after_est"),
                "images_before": entry.get("images_before"),
                "images_after": entry.get("images_after"),
                "viewed": entry.get("viewed"),
            }
            self.images_viewed(data) if data["viewed"] else self.context_edit(data)
        elif k in ("compaction", "compaction_failed"):
            self.notice(compaction_note(entry), "warn" if entry.get("error") else "dim")
        elif k == "interrupt":
            self.interrupted()
        elif k == "turn_end" and entry.get("status") not in (None, "replied", "done"):
            self.close_turn(Text(f"{entry['status']}: {entry.get('summary') or ''}".rstrip(": "), style="err"))
        elif k == "bash" and entry.get("stopped") and not entry.get("result") and "_truncated" not in entry["args"]:
            self.tool_start("bash", entry["args"])  # stopped with Esc: "Ran … · stopped", as it read live
            self.tool_end("bash", entry["args"], STOPPED)
        elif k == "bash" and entry.get("result") and "_truncated" not in entry["args"]:
            # as it looked live: the call, its status, and the head and tail of the output
            r = entry["result"]
            tail = (
                f"[killed after {r.get('duration_s')}s timeout]"
                if r.get("killed")
                else f"[exit {r.get('exit_code')}, {float(r.get('duration_s') or 0):.1f}s]"
            )
            self.tool_start("bash", entry["args"])
            self.tool_end("bash", entry["args"], export.bash_output(entry).rstrip("\n") + "\n" + tail)
        elif k in ("bash", "apply_patch", "view_image"):
            r = entry.get("result") or {}
            ok = (r.get("exit_code") == 0 and not r.get("killed")) if k == "bash" else r.get("ok", True) is not False
            self.gap("tool")
            args = entry["args"] if "_truncated" not in entry["args"] else {"command": entry["args"]["_truncated"]}
            self.c.print(Deferred(lambda: self.header(k, args, None if ok and r else Text("failed", style="err"))))


# ----------------------------------------------------------------------------------------------------------------- #
def said_item(api_format: str, text: str) -> dict[str, Any] | None:
    """Keep the interrupted reply in the transcript's *api_format* so the model sees what the person saw.
    Return None for an unknown format."""
    if api_format == providers.RESPONSES:
        return {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": text}]}
    if api_format == providers.CHAT:
        return {"role": "assistant", "content": text}
    if api_format == providers.ANTHROPIC:
        return {"role": "assistant", "content": [{"type": "text", "text": text}]}
    return None


class ShellStream:
    """One of your own `!commands` as it runs: what it writes appears above as it comes. On the full screen it is a
    block drawn again as it grows (and folded when it ends); inline each complete line is printed once. When the
    command ends the status and any unfinished line are added, without printing the output above a second time."""

    def __init__(self, renderer: Renderer, command: str, indent: str, keep: int) -> None:
        self.r = renderer
        self.indent, self.keep = indent, keep
        self.out = inputs.OutputLines()
        self.chunks: list[bytes] | None = None  # the run's growing list, as last seen
        self.fed = 0  # of it, chunks taken so far
        self.printed = 0  # complete lines printed inline
        self.inline_partial: str | None = None  # the unfinished line already on the inline screen
        self.final: tuple[list[str], str] | None = None
        self.head = Text(" ! ", style="shell.bold")
        self.head.append(clean(command), style="shell")
        renderer.gap("shell")
        renderer.c.print(self.head)
        self.block: Deferred | None = None
        if renderer.live_blocks:
            self.block = Deferred(self._build)
            renderer.live_print(self.block)

    def feed(self, chunks: list[bytes] | bytes) -> None:
        """Show what the command wrote since the last call: *chunks* is the run's growing list, or new bytes."""
        got = False
        if isinstance(chunks, (bytes, bytearray)):
            self.out.feed(bytes(chunks))
            got = True
        else:
            if chunks is not self.chunks:  # a new list is new output, not the whole run again
                self.chunks, self.fed = chunks, 0
            while self.fed < len(chunks):
                self.out.feed(chunks[self.fed])
                self.fed += 1
                got = True
        if not got:
            return
        if self.block is not None:
            self.block.changed()
        else:
            self._print_complete()
            if self.out.partial and self.out.partial != self.inline_partial:
                self._show_inline(self.out.partial, False)

    def _show_inline(self, line: str, newline: bool) -> None:
        """Show *line* inline, replacing the unfinished line already printed when there is one."""
        out = Text()
        old = self.inline_partial
        if old is not None:
            self.r.c.file.write("\r")  # Rich strips carriage returns from printed text
        out.append_text(self.r.elbow([line], "dim", self.indent))
        if old is not None:
            pad = max(tui.get_cwidth(old) - tui.get_cwidth(line), 0)
            if pad:
                out.append(" " * pad)
        self.r.c.print(out, end="\n" if newline else "")
        self.inline_partial = None if newline else line
        if not newline:
            self.r.c.file.flush()

    def _print_complete(self) -> None:
        lines = self.out.lines
        if len(lines) <= self.printed:
            return
        new, self.printed = lines[self.printed :], len(lines)
        if self.inline_partial is None:
            self.r.c.print(self.r.elbow(new, "dim", self.indent))
            return
        self._show_inline(new[0], True)  # replaces the unfinished line it ended
        if len(new) > 1:
            self.r.c.print(self.r.elbow(new[1:], "dim", self.indent))

    def _build(self) -> Text | None:
        if self.final is not None:
            lines, status = self.final
        else:
            lines, status = "\n".join(self.out.shown()).rstrip("\n").splitlines(), ""
            if not lines:
                return None  # nothing written yet: no blank line under the command
        return self.r.output_text(
            lines,
            status,
            self.indent,
            len(lines) if self.r.expanded else self.keep,
            hint=self.final is not None,
        )

    def stop(self) -> None:
        """The command was stopped (Esc): keep what it wrote, with no exit status."""
        self.out.finish()
        if self.block is not None:
            self.block.changed()
        else:
            self._print_complete()
            if self.out.partial:
                self._show_inline(self.out.partial, True)
                self.out.partial = ""
            elif self.inline_partial is not None:
                self._show_inline(self.inline_partial, True)

    def finish(self, output: str, status: str = "") -> None:
        """The command ended with *status* if it failed. *output* is the shared return value; the display uses
        the normalized full stream so a progress bar stays one line and ctrl+o has all of it."""
        self.out.finish()
        body = "\n".join(self.out.shown())
        if not body and output:  # direct use without feed()
            parsed = inputs.OutputLines()
            parsed.feed(output.encode(), final=True)
            body = "\n".join(parsed.shown())
        lines = body.rstrip("\n").splitlines()
        if self.block is not None:
            self.final = lines, status
            self.block.changed()
        else:
            if not self.out.lines and not self.out.partial and self.inline_partial is None and lines:
                for line in lines:
                    self._show_inline(line, True)
            else:
                self._print_complete()
                if self.out.partial:
                    self._show_inline(self.out.partial, True)
                    self.out.partial = ""
                elif self.inline_partial is not None:
                    self._show_inline(self.inline_partial, True)
            if not self.printed and not lines and self.inline_partial is None:
                self.r.c.print(self.r.elbow(["(no output)"], "dim", self.indent))
            if status:
                self.r.c.print(self.r.status_text(status, self.indent))
        self.r.last_output = (self.head, body)


class Interactive:
    """The input stays at the bottom while the model works in a background thread. Enter while it works sends a
    message for its next step; Esc or Ctrl-C stops the turn; Ctrl-D quits when idle."""

    BUSY_OK: ClassVar[set[str]] = {
        "/btw",
        "/help",
        "/status",
        "/usage",
        "/thinking",
        "/theme",
        "/skills",
        "/diff",
        "/copy",
        "/quit",
        "/vim",
        "/mouse",
    }

    def __init__(
        self,
        session_dir: Path,
        cwd: Path,
        *,
        console: Console | None = None,
        pt_input: Any = None,
        pt_output: Any = None,
        first: str | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> None:
        self.cwd = cwd
        # --model, --effort and the rest as given to this process: /new and /fork keep them, as the first one had
        self.overrides = dict(overrides or {})
        self.hidden_steps = 0  # of a resumed session, not drawn (ctrl+o draws them)
        # in a terminal the session runs on one fixed full screen: what it prints goes to a log
        # shown above the input, which stays at the bottom; scrolling moves through the log, never the terminal
        self.log: tui.ScreenLog | None = None
        self.logc: tui.LogConsole | None = None
        if console is None and sys.stdout.isatty() and sys.stdin.isatty():
            self.log = tui.ScreenLog(on_change=lambda: self.refresh())
            probe = Console()
            console = Console(
                file=self.log,  # ty: ignore[invalid-argument-type]
                force_terminal=True,
                color_system=probe.color_system,  # ty: ignore[invalid-argument-type]
                width=probe.width,
                highlight=False,
            )
            self.logc = tui.LogConsole(console, self.log)  # keeps every print, to draw the log again
        self.c = console or Console(highlight=False)
        settings = fhl_config.load_settings()
        self.renderer = Renderer(
            self.c,
            thinking=str(settings.get("show_thinking", "titles")),
            draw_spinner=False,
            live=True,
            workdir=cwd,
            theme=settings.get("theme"),
        )
        self.theme_setting = str(settings.get("theme") or "auto")
        self.terminal_theme: TerminalTheme | None = None
        tui.mouse_capture[0] = settings.get("mouse", True) is not False
        self.renderer.live_blocks = self.logc is not None
        self.renderer.logc = self.logc
        self.pt_input, self.pt_output = pt_input, pt_output
        self.prompt: tui.InputArea | None = None
        self.worker: threading.Thread | None = None
        self.busy = False
        self.stopping = False
        self.turns_started = 0
        self.turn_t0 = 0.0
        self.queued: list[str] = []
        self.queue_lock = threading.RLock()
        self.sent_as: dict[str, str] = {}  # a queued message as typed -> as the model gets it (@ expanded)
        self.images: dict[int, tuple[str, bytes]] = {}
        self.image_paths: dict[int, str] = {}  # an image pasted as a file: its path, for the history
        self.pastes: dict[int, str] = {}
        self.prefill = ""
        self.model_cache: dict[tuple[Any, Any], list[str]] = {}
        self.resumed = False
        self.hold_lock = threading.RLock()
        self.held: list[tuple[str, dict[str, Any]]] | None = None  # events printed after the stage's line
        self.stage_closed = threading.Event()
        self.snap_lock = threading.Lock()  # one git at a time in the snapshot repository
        self._last_snap: threading.Event | None = None  # latest background snapshot, awaited by undo/rewind/diff
        self.asking: str | None = None  # the question on screen in place of the input, by its title
        self.open(session_dir)
        self.setup_due = fhl_config.credentials_problem(self.agent.cfg) is not None  # the sign-in is offered once
        # `fhl "task"`: sent at once, or waiting in the input while the person signs in first
        self.first = None if self.setup_due else first
        if first and self.setup_due:
            self.prefill = first

    def run_hook(self, event: str, payload: dict[str, Any]) -> None:
        specs = getattr(self.agent, "hook_specs", None)
        selected = specs.get(event) if isinstance(specs, dict) else None
        hooks.run_event(event, payload, cwd=self.cwd, blocking=False, specs=selected)

    def end_session(self) -> None:
        self.run_hook("on_session_end", {"session": self.dir.name, "cwd": str(self.cwd)})

    def open(self, session_dir: Path, *, cwd: Path | None = None) -> None:
        if hasattr(self, "dir"):
            self.end_session()
        if cwd is not None:
            self.cwd = cwd
        self.dir = session_dir
        self.agent = Agent(session_dir)
        self.agent.log_to_stderr = False
        self.agent.login_hint = "/login"  # a failed sign-in is fixed from here, without leaving
        self.agent.observer = self.observe
        self.agent.steerable = True  # someone types here: a message can steer a running response
        workdir = _session_workdir(session_dir, self.cwd)
        hooks.attach(self.agent, session_dir, workdir)
        self.resumed = bool(self.agent.start())
        self.fresh = not self.resumed or not self.agent.items
        self.renderer.workdir = workdir
        self.renderer.server = urlparse_host(self.agent.cfg.get("api_base"))
        self.snaps = Snapshots(session_dir, workdir)
        if self.fresh and self.trusted():
            warm_async(self.snaps.workdir)
        self.snap_warned = False
        self.titling = False
        self.hidden_steps = 0
        self._said, self._said_at = "", -1  # the reply being streamed, and the items before it

    def observe(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "delivered":
            with self.queue_lock:
                if self.queued:
                    self.queued.pop(0)
        if kind == "model_call":
            self._said, self._said_at = "", len(self.agent.items)
        elif kind == "stream" and data.get("event") == "response.output_text.delta":
            self._said += (data.get("data") or {}).get("delta", "")
        elif kind in ("retry", "transport_fallback", "compaction_start", "compaction", "compaction_failed"):
            self._said = ""  # the call streams the whole reply again
        with self.hold_lock:
            if kind == "transcript_edit" and self.held is None and self.context_edited(data):
                return
            if kind == "transcript_edit":  # one stage at a time: a second edit just moves the bar
                self.context_edited(data, play=False)
            if self.held is not None:  # the stage is up: the scrollback waits for its line
                self.held.append((kind, data))
                return
        self.renderer(kind, data)

    def context_edited(self, data: dict[str, Any], play: bool = True) -> bool:
        """Animate from the pre-edit count: the agent already holds the new estimate when it notifies us."""
        window = self.agent.cfg.get("context_window")
        t0, t1 = data.get("tokens_before"), data.get("tokens_after_est")
        if not window or t0 is None or t1 is None:
            return False
        before, after = min(1.0, t0 / window), min(1.0, t1 / window)
        if not play or not self.prompt or data.get("viewed") or abs(after - before) <= 0.005:
            return False
        self.held = []
        self.stage_closed.clear()
        self.prompt.play_slam(
            before,
            after,
            edit_note(data),
            by_model=data.get("when") != "between turns",
            on_done=lambda: self.release(("transcript_edit", data)),
        )
        return True

    def release(self, first: tuple[str, dict[str, Any]] | None = None) -> None:
        """The stage has closed: print its line, then what was held back behind it, in order."""
        with self.hold_lock:
            held, self.held = self.held or [], None
            for kind, data in ([first] if first else []) + held:
                self.renderer(kind, data)
            self.stage_closed.set()

    def wait_stage(self, cut: bool = False) -> None:
        """Before a turn's last lines: let the context-edit stage close (or cut it short) so its line comes first."""
        if self.held is None:
            return
        if cut and self.prompt:
            self.prompt.slam = None  # its ticker stops and releases what it held
        self.stage_closed.wait(meter.TOTAL / meter.FPS + 1)

    @property
    def style(self) -> Any:
        return style.pt_style(self.renderer.p)

    def apply_theme(self, name: str) -> None:
        if name == self.renderer.theme:
            return
        with self.logc.lock if self.logc else contextlib.nullcontext():
            self.renderer.set_theme(name)
            if self.logc:
                self.renderer.mark_followed()  # before the redraw: anything written after it is redrawn
                self.logc.redraw_from(0, preserve_view=True)
        if self.prompt:
            self.prompt.app.style = self.style
        for question in list(tui._questions):
            if question.input is self.pt_input:
                question.style = self.style
        self.refresh()

    def terminal_appearance(self, name: str) -> None:
        if self.theme_setting not in style.PALETTES:
            style.terminal_background = name
            self.apply_theme(name)

    # ---- what the input area shows ---------------------------------------------------------------------------------- #
    def activity(self) -> tui.Fragments:
        """While the model works: a dot that breathes in the accent; what the model is doing (the reasoning
        step by its title, writing, running a command) with a band of light running along it; how long the turn
        has taken, how much has streamed and the key that stops it (here, since a narrow footer has no room for
        it). Under it the command that is running, with its own clock, and the messages waiting for the model's
        next step."""
        r, p, now, width = self.renderer, self.renderer.p, time.time(), self.c.width
        pulse = 0.5 + 0.5 * math.sin(now * 2 * math.pi / meter.BREATH)
        out: tui.Fragments = [(f"fg:{meter.tint(p['dim'], p['accent'], 0.35 + 0.65 * pulse)}", " " + DOT + " ")]
        parts = [tui.duration(now - self.turn_t0)]
        tokens = round(r.stream_chars / 4)
        if tokens:
            parts.append(f"↓ {kfmt(tokens).lower()} tokens")
        if not self.stopping and not self.asking:
            parts.append("esc to interrupt")
        doing = "Stopping" if self.stopping else r.doing()
        while len(parts) > 1 and tui.get_cwidth(doing) + len("  " + " · ".join(parts)) + 5 > width:
            parts.pop()  # what is being done comes before the key and the count
        tail = "  " + " · ".join(parts)
        doing = tui.fit(doing, max(width - len(tail) - 6, 12))
        shown = doing if doing.endswith("…") else doing + "…"
        out += shimmer(shown, now, p, r.theme)
        out.append(("class:dim", " " * max(DOING_WIDTH - tui.get_cwidth(shown), 0) + tail))
        g = r.group
        tool, started = r.tool, r.phase_t0
        bash = bool(tool and tool[0] == "bash")
        show = bool(g and g.shown) or (bash and now - started >= TAIL_DELAY_S)
        if show and bash and g is not None:
            g.shown = True
        if show:
            # Once a command has run long enough to show its line, the area keeps that row for the whole run:
            # growing and shrinking it between commands moved the whole log above up and down.
            running = bash and now - started >= TAIL_DELAY_S
            if running:
                assert tool is not None
                clock = " · " + tui.duration(now - started)
                first = (str(tool[1].get("command", "")).strip().splitlines() or [""])[0]
                r.shown_header = (first, clock)
            if r.shown_header:
                first, clock = r.shown_header
                # a command that is still running keeps the shell mark; a held line reads as already finished
                out += [
                    ("class:rule", "\n" + PIPE + "  "),
                    ("class:shell", "$ ") if running else ("class:dim", "  "),
                    ("" if running else "class:dim", tui.fit(first, max(width - 8 - len(clock), 12))),
                    ("class:dim", clock),
                ]
        queued = self.queued[:]
        if len(queued) > 4:
            out.append(("class:dim", f"\n   +{len(queued) - 4} earlier waiting"))
        for text in queued[-4:]:
            lines = text.splitlines() or [""]
            first = clean(lines[0]) + (" …" if len(lines) > 1 else "")
            out += [
                ("", "\n"),
                ("class:band class:accent.bold", " › "),
                ("class:band bold", tui.pad(tui.fit(first, width - 3), width - 3)),
            ]
        if queued:
            note = "Waiting for the next step · ↑ takes back the last"
            out.append(("class:dim", "\n   " + tui.fit(note, width - 3)))
        return out

    @property
    def palette(self) -> dict[str, str]:
        return self.renderer.p

    def context_level(self) -> float | None:
        estimate = self.agent.context_est
        if estimate is not None:
            window = self.agent.cfg.get("context_window")
            return min(1.0, estimate / window) if window else None
        return context_share(self.agent)

    def footer_parts(self) -> tuple[str, float | None, str]:
        head, tail = footer_parts(self.agent)
        return head, self.context_level(), tail

    def interrupt(self) -> None:
        if self.busy:
            self.stopping = True
            self.refresh()
            self.agent.cancel()

    def _wait_snapshot(self) -> None:
        snap = self._last_snap
        if snap is not None:
            snap.wait()

    def add_image(self, data: bytes, label: str) -> str:
        try:
            data = attachments.prepare(data, attachments.budget(self.agent.cfg))
        except ValueError as exc:
            self.flash(f"{label} was not attached ({exc})")
            return ""
        n = len(self.images) + 1
        self.images[n] = (label, data)
        return f"[Image #{n}]"

    def expand_pastes(self, text: str) -> str:
        for n, body in self.pastes.items():
            text = text.replace(f"[Pasted text #{n} +{paste_lines(body)} lines]", body)
        return text

    def for_history(self, text: str) -> str:
        """What ↑ brings back of a sent message: pasted text whole, an image file by its path (it attaches again);
        a clipboard image, which nothing can bring back, is left out."""
        if re.match(r"^/btw(?:\s|$)", text):
            return ""
        text = self.expand_pastes(text)

        def restore_image(match: re.Match[str]) -> str:
            n = int(match[1])
            if n in self.image_paths:
                return shlex.quote(self.image_paths[n]) + match[2]
            return "" if n in self.images else match[0]

        return re.sub(IMAGE_MARKER + r"( ?)", restore_image, text)

    def paste_image(self) -> str | None:
        data = inputs.clipboard_image()
        if not data:
            self.flash("No image on the clipboard (Cmd+V pastes text)")
            return None
        token = self.add_image(data, "clipboard")
        return token + " " if token else None

    def on_paste(self, data: str) -> str:
        path = inputs.image_path(data, self.cwd)
        if path:
            try:
                image = attachments.read(path)
            except OSError as exc:
                self.flash(f"Could not read {path.name}: {exc}")
                return ""
            token = self.add_image(image, path.name)
            if token:
                self.image_paths[len(self.images)] = str(path)
                return token + " "
        lines = paste_lines(data)
        if len(data) > 1500 or lines > 20:
            n = len(self.pastes) + 1
            self.pastes[n] = data
            return f"[Pasted text #{n} +{lines} lines] "
        return data

    def expand_last(self) -> None:
        """ctrl+o: on the full screen, every run of commands opens up to each command and its whole output (again to
        fold them back); inline, the last command's whole output is printed."""
        if self.logc is None:
            self.renderer.expand_last()
            return
        self.renderer.expanded = not self.renderer.expanded
        if self.renderer.expanded and self.hidden_steps and not self.busy:
            self.redraw_conversation(every=True)  # the earlier steps of a resumed session too
            self.flash("Showing every step and command · ctrl+o to fold the commands")
            return
        self.renderer.mark_followed()  # before the reflow: anything written after it is redrawn
        self.logc.reflow(self.c.width, force=True)
        self.flash(
            "Showing every command and its output · ctrl+o to fold"
            if self.renderer.expanded
            else "Commands folded · ctrl+o to show them"
        )

    def flash(self, text: str) -> None:
        if self.prompt:
            self.prompt.flash(text)

    # ---- loop ------------------------------------------------------------------------------------------------------- #
    def make_prompt(self) -> tui.InputArea:
        auth.data_home().mkdir(parents=True, exist_ok=True)
        settings = fhl_config.load_settings()
        area = tui.InputArea(
            self,
            commands=COMMANDS,
            files=inputs.FileIndex(self.cwd),
            history=inputs.ProjectHistory(str(auth.data_home() / "history"), self.cwd),
            style=self.style,
            needs_arg=NEEDS_ARG,
            input=self.pt_input,
            output=self.pt_output,
            log=self.log,
            vim=settings.get("editor_mode") == "vim",
        )
        kind = settings.get("context_bar")
        area.bar_kind = kind if kind in meter.KINDS else "wide"
        return area

    def banner(self) -> None:
        """The welcome at the top of a clean page, then the resumed conversation if there is one."""
        if self.log is not None:
            pass  # the full screen starts empty
        elif self.c.is_terminal:
            # start on a clean page: clear the screen and the scrollback, so the shell
            # commands that came before are gone and the welcome sits at the top
            self.c.file.write("\x1b[2J\x1b[3J\x1b[H")
            self.c.file.flush()
        else:
            self.c.print()
        self.print_banner(self.c)
        self.renderer.printed, self.renderer.last_kind = True, "banner"
        if self.resumed and self.agent.items:
            self.replay()

    def print_banner(self, c: Console) -> None:
        """The logo's f with the name and the slogan beside it, then what this session is: the model and the
        sign-in, and the folder. Where the row is too short the sign-in goes first, then the connection: the model is
        what a glance is for. A long folder keeps its end, which is what tells it apart."""
        cfg, plan = self.agent.cfg, plan_text(self.agent).split(" · Manage")[0].removeprefix("Using ")
        drawn = not c.options.ascii_only and c.width >= brand.WIDTH + 24  # the f needs braille, and some room
        room = c.width - (brand.WIDTH + 5 if drawn else 2) - 1
        parts = [str(cfg.get("model")), str(cfg.get("reasoning_effort"))]
        extra = [connection_text(cfg), plan]
        while extra and tui.get_cwidth(" · ".join(parts + extra)) > room:
            extra.pop()
        about = Text(" · ".join(parts + extra), style="dim")
        where = short_path(self.cwd)
        if tui.get_cwidth(where) > room:
            where = "…" + tui.cells(where, tui.get_cwidth(where) - room + 1, tui.get_cwidth(where))
        lines = [about, Text(where, style="dim")]
        c.print(
            Deferred(lambda: Group(*brand.banner(self.renderer.p, package_version("fhl"), lines, drawn=drawn))),
            overflow="ellipsis",
            no_wrap=True,
        )

    def replay(self, resumed: bool = True, every: bool = False) -> None:
        """The conversation so far, drawn as it looked live: each turn closed by its receipt ("Worked for …", as
        long as it took from your message to its last step), or by how it ended. The last REPLAY_STEPS steps, unless
        *every* (ctrl+o draws them all)."""
        entries = [e for e in export.timeline(self.dir) if e["kind"] not in ("step", "shared", "refusal")]
        r = self.renderer
        hidden = 0 if every else max(len(entries) - REPLAY_STEPS, 0)
        if hidden:
            entries = entries[-REPLAY_STEPS:]
            while entries and entries[0]["kind"] != "user":  # from the start of a turn, not halfway into one
                hidden += 1
                entries.pop(0)
            self.hidden_steps = hidden
            r.notice(f"… {hidden} earlier steps · ctrl+o shows them (/export the whole session)")
        else:
            self.hidden_steps = 0
        started = last = None

        def close() -> None:
            if r.in_turn:
                took = f"Worked for {tui.duration(last - started)}" if started and last and last >= started else "Done"
                r.close_turn(Text.assemble(("✓ ", "ok"), (took, "dim")))

        for e in entries:
            if e["kind"] == "user" and not e.get("queued"):
                close()
                started = e.get("ts")
            r.replay(e)
            last = e.get("ts") or (e.get("result") or {}).get("ts") or last
        r.end_group()
        close()
        if not resumed:
            return
        head, tail = footer_parts(self.agent)
        share = self.context_level()
        self.renderer.notice(
            f"Resumed · {self.agent.meta['turn']} model calls so far · {head}"
            + (f" · {share:.0%} context" if share else "")
            + (f" · {tail}" if tail else "")
        )

    def refresh_models_later(self) -> None:
        def work() -> None:
            try:
                if fhl_config.models_stale() and plan_signs(self.agent.cfg):
                    fhl_config.refresh_models(auth.Store().access_token(), self.agent.cfg["api_base"])
                    window = fhl_config.context_window(
                        str(self.agent.cfg["model"]), api_base=self.agent.cfg.get("api_base")
                    )
                    if window and window != self.agent.cfg.get("context_window"):
                        self.set_session_config("context_window", window)
            except Exception:  # noqa: BLE001, S110  (offline or signed out: the built-in table stays in use)
                pass

        threading.Thread(target=work, name="fhl-models", daemon=True).start()

    def run(self) -> int:
        from prompt_toolkit.patch_stdout import patch_stdout

        session.sync_bundled_skills()
        if self.log is not None:
            sys.stdout.write("\x1b[?1049h")  # the alternate screen, left once at the end
            sys.stdout.flush()
        self.banner()
        available = updates.notice()
        if available:
            self.renderer.notice(available)
        fhl_config.sync_catalog_later()
        self.refresh_models_later()
        if connections.saved_models(self.agent.cfg) is None:
            warm_models(self.agent.cfg)  # /model and Alt-P then open at once
        self.prompt = self.make_prompt()
        self.pt_input, self.pt_output = self.prompt.app.input, self.prompt.app.output
        self.terminal_theme = TerminalTheme(self.pt_input, self.pt_output, self.terminal_appearance)
        threading.Thread(target=self.follow_output, name="fhl-follow", daemon=True).start()
        stop_updates = threading.Event()
        try:
            updates.check_later(stop=stop_updates)
            # Replies can arrive between prompts too; cooked mode would echo them into the conversation.
            with self.pt_input.raw_mode():
                try:
                    if self.theme_setting not in style.PALETTES:
                        self.terminal_theme.set_auto(True)
                        # A late OSC 11 reply must go through the parser, where it cannot cancel a picker.
                        self.terminal_theme.refresh()
                    return self.loop(patch_stdout)
                finally:
                    self.terminal_theme.close()
        finally:
            stop_updates.set()
            if self.log is not None:
                # prompt_toolkit turns line wrapping off while it draws and back on only in a "done" frame, which
                # hold_screen skips; left off, every long line in the shell afterwards is cut at the edge.
                sys.stdout.write("\x1b[?1049l\x1b[?7h\x1b[?25h")
                # the conversation stays in the terminal's scrollback, as other coding agents leave it: on the
                # alternate screen it went with it, and nothing of the session was left to scroll back to or find
                for line in self.log.lines[-SCROLLBACK_LINES:]:
                    sys.stdout.write(tui.MARKS.sub("", line.rsplit("\r", 1)[-1]) + "\x1b[0m\n")
                sys.stdout.flush()
                Console(highlight=False).print(Text(self.goodbye(), style="dim"), soft_wrap=True)
            self.end_session()

    def goodbye(self) -> str:
        """The line left in the terminal: what the session used, and how to come back to it."""
        m = self.agent.meta
        used = [f"{kfmt(m['input_tokens'])} in · {kfmt(m['output_tokens'])} out"] if m.get("input_tokens") else []
        cost = cost_text(self.agent, long=False)
        return " · ".join(["Session saved", *used, *([cost] if cost else []), f"fhl --resume {self.dir.name}"])

    def follow_output(self) -> None:
        """With ctrl+o open, the running command's whole output grows in the log as it comes."""
        while True:
            time.sleep(0.5)
            self.follow_running()

    def follow_running(self) -> None:
        """Redraw the running command's expanded block only when its output file has changed."""
        r = self.renderer
        g = r.group
        path = r.tool_file
        if not (
            r.expanded
            and g is not None
            and g.block is not None
            and g.printed
            and path
            and g.calls
            and g.calls[-1]["result"] is None
            and g.details
        ):
            return
        try:
            st = os.stat(path)
        except OSError:
            return
        state = (st.st_size, st.st_mtime_ns, st.st_ino)
        # the tool can have ended while the stat ran: then there is no running block to grow any more
        if state != r.followed and g is r.group and g.calls and g.calls[-1]["result"] is None:
            r.followed = state
            g.details[-1].changed()

    def loop(self, patch_stdout: Any) -> int:
        assert self.prompt is not None
        # inline, output from the working thread appears above the input; on the full screen it goes to the log
        with patch_stdout(raw=True) if self.log is None else contextlib.nullcontext():
            while True:
                if self.setup_due:  # nothing to sign a request with: offer the ways to get it
                    self.setup_due = False
                    self.login()
                    continue
                prefill, self.prefill = self.prefill, ""
                try:
                    self.prompt.commands, self.prompt.skills = self.prompt_commands()
                except Exception:  # noqa: BLE001  (skills that cannot be read: the built-ins stay)
                    self.prompt.skills = []
                    self.prompt.commands = COMMANDS
                try:
                    text, self.first = (self.first, None) if self.first else (self.prompt.read(prefill), None)
                except KeyboardInterrupt:
                    continue
                except EOFError:  # (while the model works the input asked first, in a flash)
                    break
                if text == tui.REWIND:
                    self.rewind()
                    continue
                if text == tui.HISTORY:
                    self.search_history()
                    continue
                if text == tui.MODEL:  # Alt-P
                    self.prefill = self.prompt.left
                    self.handle("/model")
                    continue
                if not text.strip():
                    continue
                try:
                    if self.handle(text) == "quit":
                        break
                except KeyboardInterrupt:
                    continue
            if self.busy:
                self.interrupt()
                if self.worker:
                    self.worker.join(30)
            self.wait_stage(cut=True)
            self.release()
        if self.log is None:
            self.renderer.notice("Session saved · fhl -c resumes it here")
        return 0

    def compose(self, text: str) -> tuple[str, list[tuple[str, bytes]], list[str], list[str]]:
        """What the model receives: pasted text expanded, `[Image #n]` and named image files attached. Returns
        (text, images as (label, bytes), attachment labels to show, problems)."""
        text = self.expand_pastes(text)
        images: list[tuple[str, bytes]] = []
        labels: list[str] = []
        budget = attachments.budget(self.agent.cfg)
        problems: list[str] = []
        for n in dict.fromkeys(int(x) for x in re.findall(IMAGE_MARKER, text)):
            if n in self.images:
                if len(images) >= attachments.IMAGES_MAX:
                    problems.append(f"Only {attachments.IMAGES_MAX} images can be attached per message.")
                    return text, images, labels, problems
                label, data = self.images[n]
                try:
                    data = attachments.prepare(data, budget)  # the model may have changed since paste
                except ValueError as exc:
                    problems.append(f"{label} was not attached ({exc})")
                    continue
                images.append((label, data))
                labels.append(f"[Image #{n}] {label} · {size_text(len(data))}")
        found, notes = inputs.find_images(text, self.cwd, budget, remaining=attachments.IMAGES_MAX - len(images))
        problems.extend(notes)
        for path, data in found:
            images.append((path.name, data))
            labels.append(f"{short_path(path)} · {size_text(len(data))}")
        return text, images, labels, problems

    def handle(self, text: str) -> str | None:
        stripped = text.strip()
        literal = bool(text[:1].isspace())
        if not literal and stripped.startswith("!"):
            self.shell(stripped)
            return None
        cmd = stripped.split()[0] if stripped and not literal else ""
        if cmd in ALIASES:
            stripped = ALIASES[cmd] + stripped[len(cmd) :]
            cmd = ALIASES[cmd]
        if stripped.startswith("/") and cmd in COMMANDS:
            if cmd != "/btw":
                self.renderer.command(stripped)
            if self.busy and cmd not in self.BUSY_OK:
                # it cannot run mid-turn; back in the input, Enter runs it once the model is done
                self.prefill = stripped
                self.renderer.info(
                    Text(
                        f"{cmd} runs once the model is done; it is back in the input (esc stops the model)", style="dim"
                    )
                )
                return None
            try:
                return self.command(stripped)
            except fhl_config.SettingsError as exc:  # config.json broke while the session was open
                self.say(f"Not saved as a default: {exc}", "err")
                return None
            except OSError as exc:  # a path that is not there, an editor that is not: said, not fatal
                where = f": {exc.filename}" if exc.filename else ""
                self.say(f"{cmd} failed, {exc.strerror or exc}{where}", "err")
                return None
        model_text: str | None = None
        if re.fullmatch(r"/[a-z0-9][a-z0-9_-]*", cmd):
            # a skill by name (/init and /review are bundled skills): its note is the message
            model_text = commands.expand(self.cwd, stripped, project=self.trusted(), taken=COMMANDS, cfg=self.agent.cfg)
        if model_text is None and re.fullmatch(r"/[a-z0-9_-]+", cmd):
            near = difflib.get_close_matches(cmd, list(self.menu_commands()), n=1)
            self.renderer.command(stripped)
            meant = f" Did you mean {near[0]}?" if near else ""
            self.say(f"No command {cmd}.{meant} /help lists them; a space first sends it to the model.", "warn")
            self.prefill = stripped  # to correct: a guess put there, Enter would run it (/quit)
            return None
        if not self.busy and fhl_config.credentials_problem(self.agent.cfg):
            self.prefill = text  # the message waits in the input while the person signs in
            if self.login():
                self.say("Your message is back in the input: Enter sends it.", "dim")
            return None
        if model_text is None and not stripped.startswith("/"):  # a skill named in the middle of the message
            model_text = commands.expand(self.cwd, text, project=self.trusted(), taken=COMMANDS, cfg=self.agent.cfg)
        model_text, images, labels, problems = self.compose(model_text or text)
        with self.queue_lock:
            if self.busy:
                if images:
                    self.renderer.notice(
                        "Images go with a new message once the model is done (esc stops it); your "
                        "message is back in the input.",
                        "warn",
                    )
                    self.prefill = text
                    return None
                self.queued.append(text)
                self.sent_as[text] = model_text
                self.agent.queue_message(model_text)
                return None
        self.renderer.user(stripped, labels)
        for note in problems:
            self.renderer.info(Text(note, style="warn"))
        self.start_turn(model_text, images)
        return None

    def shell(self, text: str) -> None:
        """`!command` runs in your shell and the model gets the output with your next message; `!!command` only runs."""
        share = not text.startswith("!!")
        command = text[1:].strip() if share else text[2:].strip()
        if not command:
            return
        limit = int(self.agent.cfg.get("tool_output_max_chars") or 40000)
        procs: list[Any] = []
        try:
            if self.prompt is None:  # no screen to keep alive (a test, a pipe)
                rc, output = inputs.run_shell(command, self.cwd, limit)
                self.renderer.shell(command, rc, output)
            else:
                # in a thread, with a line saying it runs: the screen froze, and Esc could not stop it
                # (it has no keyboard: an editor or a password prompt waits until Esc)
                chunks: list[bytes] = []
                stream = self.renderer.shell_stream(command)
                stop, finished = threading.Event(), threading.Event()

                def follow() -> None:
                    while not stop.wait(0.05):
                        try:
                            stream.feed(chunks)
                        except Exception:  # noqa: BLE001  (a display glitch must not stop the command)
                            return

                def work() -> tuple[int, str]:
                    try:
                        return inputs.run_shell(command, self.cwd, limit, started=procs.append, output=chunks)
                    finally:
                        finished.set()

                follower = threading.Thread(target=follow, name="fhl-shell-output", daemon=True)
                follower.start()
                try:
                    done, got = self.wait(f"Running {command.splitlines()[0][:48]}", work)
                except BaseException:
                    stop.set()
                    if procs:
                        inputs.stop_shell(procs[0])
                        finished.wait(2)
                    follower.join()
                    stream.feed(chunks)
                    stream.stop()
                    raise
                stop.set()
                if not done:
                    if procs:
                        inputs.stop_shell(procs[0])
                        finished.wait(2)
                    follower.join()
                    stream.feed(chunks)
                    stream.stop()
                    self.renderer.notice(f"stopped: {command.splitlines()[0][:60]}", "warn")
                    return
                follower.join()
                stream.feed(chunks)
                rc, output = got
                stream.finish(output, "" if rc == 0 else f"exit {rc}")
        except KeyboardInterrupt:
            self.renderer.notice("stopped", "warn")
            return
        except OSError as exc:
            self.renderer.notice(f"could not run the command: {exc}", "err")
            return
        if not share:
            return
        shared = f"I ran this command myself:\n$ {command}\n{output.rstrip()}\n[exit {rc}]"
        if self.busy:
            self.agent.queue_message(shared)
        else:
            try:
                self.agent.add_user_context(shared)
            except SessionBusy:
                self.renderer.notice(
                    "The model is working on this session in another fhl window or terminal; "
                    "this output was not shared.",
                    "warn",
                )
                return
        later = "at its next step" if self.busy else "with your next message"
        self.renderer.info(Text(f"The model will see this output {later} (!! runs without sharing).", style="dim"))

    def trusted(self) -> bool:
        """Whether this folder's own instructions and skills are used (decided when the session began)."""
        return self.agent.cfg.get("project_instructions", True) is not False

    def prompt_commands(self) -> tuple[dict[str, str], list[str]]:
        """The `/` menu and the "/name" skills it offers in the middle of a message."""
        found = commands.available(self.cwd, project=self.trusted(), taken=COMMANDS, cfg=self.agent.cfg)
        mine = {"/" + c["name"]: c["description"] + (" (skill)" if c["kind"] == "skill" else "") for c in found}
        return {**COMMANDS, **mine}, ["/" + c["name"] for c in found if c["kind"] == "skill"]

    def menu_commands(self) -> dict[str, str]:
        """The `/` menu: fhl's internal commands and the skills by name."""
        return self.prompt_commands()[0]

    def start_turn(self, text: str, images: list[tuple[str, bytes]] | None = None) -> None:
        self.agent.reset_cancel()
        self.busy, self.stopping = True, False
        self.turns_started += 1
        self.turn_t0 = time.time()
        self.renderer.stream_chars = 0

        def work() -> None:
            try:
                message: str | None = text
                attached = images or []
                while message:
                    if not self.send(message, attached):
                        break
                    attached = []
                    with self.queue_lock:
                        leftovers = self.agent.take_inbox()  # sent after the model's last step: the next message
                        if leftovers:
                            self.queued.clear()
                    message = "\n\n".join(leftovers) if leftovers else None
                    if message:
                        self.renderer.user(message)
            finally:
                with self.queue_lock:
                    self.return_pending()
                    self.stopping = False
                    self.renderer.close_line()
                    self.busy = False
                self.refresh()

        self.worker = threading.Thread(target=work, name="fhl-turn", daemon=True)
        self.worker.start()

    def return_pending(self) -> None:
        """A failed or stopped turn must leave no invisible messages for the next request."""
        with self.queue_lock:
            pending = self.agent.take_inbox()
            queued = list(self.queued)
            self.queued.clear()
            restored = []
            for message in pending:
                index = next((i for i, text in enumerate(queued) if self.sent_as.get(text, text) == message), None)
                restored.append(queued.pop(index) if index is not None else message)
            self.sent_as.clear()
            if restored:
                self.renderer.info(
                    Text(
                        "Not sent: " + " / ".join(t.splitlines()[0][:60] for t in restored) + " · back in the input",
                        style="dim",
                    )
                )
                if self.prompt is not None and self.prompt.app.is_running:
                    self.prompt.give_back("\n\n".join(restored))
                else:
                    # A picker has closed read(); its next read resets the buffer from prefill.
                    self.prefill = "\n\n".join([*restored, *([self.prefill] if self.prefill else [])])

    def search_history(self) -> None:
        """Ctrl-R: what was sent, newest first, filtered by typing; the pick goes in the input, else what was there."""
        assert self.prompt is not None
        left = self.prompt.left
        sent = list(dict.fromkeys(reversed(list(self.prompt.buffer.history.get_strings()))))
        if not sent:
            self.prompt.flash("Nothing sent yet", 1.5)
            self.prefill = left
            return
        rows = [(t.splitlines()[0][:200], f"+{len(t.splitlines()) - 1} lines" if "\n" in t else "") for t in sent]
        pick = self.select("Search what you sent", rows, subtitle="Type to filter · Enter puts it in the input")
        if pick is not None and left.strip() and left != sent[pick]:
            self.prompt.buffer.history.append_string(self.for_history(left))  # replaced, not lost: ↑ brings it back
        self.prefill = sent[pick] if pick is not None else left

    def take_back(self) -> str | None:
        """↑ while the model works: the last queued message back into the input, if the model has not read it."""
        with self.queue_lock:
            if not self.queued or not self.agent.unqueue(self.sent_as.get(self.queued[-1], self.queued[-1])):
                return None
            self.refresh()
            return self.queued.pop()

    def notify(self, elapsed: float, status: str) -> None:
        """After a turn longer than 30 s: the terminal bell, or a macOS notification with "notify": "system"."""
        mode = str(fhl_config.load_settings().get("notify", "bell"))
        if elapsed < 30 or mode == "off":
            return
        if mode == "system" and sys.platform == "darwin":
            message = "Turn finished" if status in ("replied", "done") else f"Turn ended: {status}"
            subprocess.run(
                ["osascript", "-e", f'display notification "{message}" with title "fhl"'],
                check=False,
                capture_output=True,
                timeout=5,
            )
        else:
            sys.stdout.write("\a")
            sys.stdout.flush()

    def refresh(self) -> None:
        app = getattr(self.prompt, "app", None)
        if app is not None and app.is_running:
            app.invalidate()
        tui.redraw_questions()  # a picker open over the log draws it too, as it grows

    def send(self, text: str, images: list[tuple[str, bytes]] | None = None) -> bool:
        """Run one turn (in the working thread). Returns False when the turn was interrupted or failed."""
        self.agent.sync()  # turns run meanwhile by another fhl on this session come first
        asked, at, sent = text, len(self.agent.items), time.time()
        tools_before = self.agent.meta["tool_calls"]
        session_dir = self.dir
        snaps = self.snaps
        entry = {"items": at, "commit": None, "text": asked[:4000], "time": sent}
        slot: int | None = None
        snap: dict[str, str | None] = {}
        accepted = False
        abandoned = False

        def record(commit: str | None) -> None:
            nonlocal slot
            drop = None
            with self.snap_lock:
                snap["commit"] = commit
                if abandoned:
                    drop = commit
                elif not accepted:
                    return
                else:
                    records = self.messages(session_dir)
                    if slot is None:
                        self.save_messages(records + [{**entry, "commit": commit}], session_dir)
                        return
                    # The reply finished first. Only fill in its own placeholder, never a later message's.
                    if commit and slot < len(records) and records[slot] == entry:
                        records[slot]["commit"] = commit
                        self.save_messages(records, session_dir)
            if drop:
                snaps.drop(drop)
            elif commit:
                snaps.finish(commit, commit)

        def accept() -> None:
            nonlocal accepted
            with self.snap_lock:
                if accepted:
                    return
                accepted = True
                if "commit" not in snap:
                    return
                commit = snap["commit"]
                records = self.messages(session_dir)
                # The turn has not run yet: finish_text() / finish_snapshot() close the checkpoint at its end.
                self.save_messages(records + [{**entry, "commit": commit}], session_dir)

        def finish_text() -> None:
            # Whichever finishes last closes the checkpoint. No command ran, so later edits are never this turn's.
            nonlocal slot
            with self.snap_lock:
                if "commit" not in snap:
                    # Session ordering and rewind need this message as soon as the reply goes idle.
                    records = self.messages(session_dir)
                    slot = len(records)
                    self.save_messages(records + [entry], session_dir)
                commit = snap.get("commit")
            if commit:
                snaps.finish(commit, commit)

        def drop_unaccepted() -> None:
            nonlocal abandoned
            with self.snap_lock:
                abandoned = True
                commit = snap.get("commit")
            if isinstance(commit, str) and commit:
                snaps.drop(commit)

        # the snapshot of the files is taken while the model is first called: commands wait for it, the model does not
        gate = snaps.checkpoint_async(
            tui.fit((asked.strip().splitlines() or [""])[0], 80), record, after=self._last_snap
        )
        ready = self._last_snap = cast(threading.Event, getattr(gate, "done", gate))
        self.agent.tools_gate = gate
        parts = []
        for _, data in images or []:
            export.store_image(session_dir, data)
            parts.append(image_part(data))
        fresh_used = self.fresh
        if self.fresh:
            text = session.context_block(self.cwd, project=self.trusted(), cfg=self.agent.cfg) + text
            self.fresh = False
        t0 = time.time()

        def stopped() -> None:
            # Run by submit() while it still holds the session lock: saved after that, this could replace the turn
            # another window had started meanwhile.
            # what the person read of a stopped reply is what the model goes on from
            cut = self._said.strip() if len(self.agent.items) == self._said_at else ""
            kept = said_item(self.agent.provider.name, cut) if cut else None
            if kept:
                self.agent.journal("assistant", text=cut)
            self.agent.interrupted()
            if kept:
                self.agent.items.append(kept)
                self.agent.save_transcript()
                self.agent.save_meta()

        try:
            status, summary = self.agent.submit(
                text, [p for p in parts if p], clear_cancel=False, on_cancel=stopped, on_accepted=accept
            )
        except Cancelled, KeyboardInterrupt:
            self.agent.tools_gate = None
            self._said = ""
            self.wait_stage(cut=True)
            self.renderer.interrupted()
            self.return_pending()
            if accepted:
                # Never block stop on an unfinished initial snapshot, and skip diffing when no tool ran in this turn.
                if ready.is_set() and self.agent.meta["tool_calls"] > tools_before:
                    self.finish_snapshot()
                else:
                    finish_text()
            else:
                drop_unaccepted()
            if fresh_used and not accepted:
                self.fresh = True
            return False
        except SessionBusy as exc:
            ready.wait()
            drop_unaccepted()
            self.agent.tools_gate = None
            self.wait_stage(cut=True)
            self.renderer.settle(finished=False)
            self.renderer.close_turn(Text(str(exc), style="err"))
            if fresh_used and not accepted:
                self.fresh = True
            return False
        except Exception as exc:  # noqa: BLE001
            ready.wait()
            self.agent.tools_gate = None
            if accepted:
                self.finish_snapshot()
            else:
                drop_unaccepted()
            self.wait_stage(cut=True)
            self.renderer.settle(finished=False)
            self.renderer.close_turn(Text(f"error: {exc!r}", style="err"))
            if fresh_used and not accepted:
                self.fresh = True
            return False
        if not accepted:
            accept()
        self.agent.tools_gate = None
        if self.agent.meta["tool_calls"] > tools_before:
            ready.wait()
            self.finish_snapshot()
        else:
            finish_text()
        if self.snaps.disabled and (getattr(gate, "expired", False) or not self.snap_warned):
            self.renderer.notice(self.snaps.disabled, "warn")
            self.snap_warned = True
        self.wait_stage()  # a context edit just before the end plays out first
        self.renderer.settle()
        self.renderer.close_line()
        elapsed = time.time() - t0
        self.run_hook(
            "post_turn",
            {"session": self.dir.name, "cwd": str(self.cwd), "status": status, "elapsed_s": round(elapsed, 1)},
        )
        if status == "context_full":
            self.renderer.close_turn(
                Text(
                    f"The conversation no longer fits: {summary}. /context opens the transcript so "
                    "you can cut it down (the model's own edits work the same way), /new starts a "
                    "fresh session, /model can switch to a model with a larger window.",
                    style="err",
                )
            )
        elif status not in ("replied", "done"):
            self.renderer.close_turn(Text(f"{status}: {summary}", style="err"))
        else:
            self.renderer.close_turn(Text.assemble(("✓ ", "ok"), (f"Worked for {tui.duration(elapsed)}", "dim")))
            if not getattr(self, "titling", False) and session.auto_titles():
                self.titling = True  # one try per session opened: a failed one is not repeated
                threading.Thread(target=session.auto_title, args=(self.dir,), name="fhl-title", daemon=True).start()
        self.notify(elapsed, status)
        window = self.agent.cfg.get("context_window")
        if window and self.agent.meta["last_context_tokens"] >= 0.85 * window and status != "context_full":
            self.renderer.notice(
                f"The context is {100 * self.agent.meta['last_context_tokens'] / window:.0f}% full. "
                "The model sees this too and can trim its transcript; /context lets you do it.",
                "warn",
            )
        return status in ("replied", "done")

    # ---- commands --------------------------------------------------------------------------------------------------- #
    def set_session_config(self, key: str, value: Any) -> None:
        self.agent.cfg[key] = value
        cfg = sessionconfig.read(self.dir)
        cfg[key] = value
        fhl_config._atomic_write_json(sessionconfig.write_path(self.dir), cfg)

    def set_config(self, key: str, value: Any) -> None:
        self.set_session_config(key, value)
        fhl_config.save_session_setting(self.agent.cfg, key, value)
        if key in self.overrides:  # picked since --model/--effort: /new keeps the pick
            self.overrides[key] = value

    def select(
        self,
        title: str,
        rows: list[tuple[str, str]],
        initial: int = 0,
        subtitle: str = "",
        filterable: bool = True,
        **more: Any,
    ) -> Any:
        self.asking = title
        try:
            return tui.select(
                title,
                rows,
                style=self.style,
                subtitle=subtitle,
                initial=initial,
                filterable=filterable,
                input=self.pt_input,
                output=self.pt_output,
                log=self.log,
                **more,
            )
        finally:
            self.asking = None

    def secret(self, title: str, subtitle: str = "") -> str | None:
        """Something typed without being shown (an API key). It is returned to the caller and kept nowhere here."""
        self.asking = title
        try:
            return tui.secret(
                title, style=self.style, subtitle=subtitle, input=self.pt_input, output=self.pt_output, log=self.log
            )
        finally:
            self.asking = None

    def wait(self, label: str, work: Any, tail: Any = None) -> tuple[bool, Any]:
        """Run *work* (the network, a browser, a server starting) while the screen says what is being waited for;
        *tail* gives what a command has written so far, shown under it."""
        self.asking = label
        try:
            return tui.wait(
                label, work, style=self.style, input=self.pt_input, output=self.pt_output, log=self.log, tail=tail
            )
        finally:
            self.asking = None

    def ask(self, title: str, subtitle: str = "", default: str = "") -> str | None:
        self.asking = title
        try:
            return tui.ask(
                title,
                style=self.style,
                subtitle=subtitle,
                default=default,
                input=self.pt_input,
                output=self.pt_output,
                log=self.log,
            )
        finally:
            self.asking = None

    def say(self, text: str, style_: str = "") -> None:
        self.renderer.info(Text(clean(text), style=style_))

    # ---- rewind (Esc Esc) ------------------------------------------------------------------------------------------ #
    def messages(self, session_dir: Path | None = None) -> list[dict[str, Any]]:
        """Each message that started a turn: where the transcript stood before it, and the files' checkpoint."""
        try:
            return json.loads(((session_dir or self.dir) / "messages.json").read_text(encoding="utf-8"))
        except FileNotFoundError, ValueError:
            return []

    def save_messages(self, records: list[dict[str, Any]], session_dir: Path | None = None) -> None:
        fhl_config._atomic_write_json((session_dir or self.dir) / "messages.json", records)

    def cut_point(self, record: dict[str, Any] | None, text: str, nth: int) -> int | None:
        """Where the transcript goes back to: before the message's item (and any notes sent with it). None when the
        message is no longer in the transcript (a context edit took it out)."""
        items, snippet = self.agent.items, text.strip()[:200]
        found = [i for i, item in enumerate(items) if snippet and snippet in user_item_text(item)]
        if record is not None:
            at = int(record.get("items") or 0)
            if any(at <= i <= at + 2 for i in found):
                return at
        return found[min(nth, len(found) - 1)] if found else None

    def rewind(self) -> None:
        """Esc Esc: rewind to before one of your messages, with the conversation, the files or
        both; the message goes back into the input."""
        self._wait_snapshot()
        shown = [e for e in export.timeline(self.dir) if e["kind"] == "user" and not e.get("queued")]
        if not shown:
            self.say("Nothing to rewind yet.", "dim")
            return
        records = self.messages()
        offset = len(shown) - len(records)  # records line up with the newest messages
        firsts = [(e["text"].strip().splitlines() or [""])[0] for e in shown]
        rows = [
            (first, tui.ago(records[i - offset]["time"]) if 0 <= i - offset < len(records) else "")
            for i, first in enumerate(firsts)
        ]
        pick = self.select(
            "Rewind",
            rows,
            initial=len(rows) - 1,
            subtitle="Go back to before one of your messages: the conversation, the files, or both",
        )
        if pick is None:
            return
        record = records[pick - offset] if 0 <= pick - offset < len(records) else None
        text = shown[pick]["text"]
        cut = self.cut_point(record, text, sum(1 for f in firsts[:pick] if f == firsts[pick]))
        changes: list[tuple[str, str]] = []
        if record and record.get("commit") and not self.snaps.disabled and self.snaps.has_checkpoint(record["commit"]):
            try:
                changes = self.snaps.changes_since(record["commit"])
            except SnapshotError:
                changes = []
        files = f"{len(changes)} file{'s' * (len(changes) != 1)}"
        options = (
            [("Restore code and conversation", f"{files} and everything from this message on")]
            if changes and cut is not None
            else []
        )
        options += [("Restore conversation", "keep the files as they are")] if cut is not None else []
        options += [("Restore code", f"{files}; keep the conversation")] if changes else []
        if not options:
            self.say(
                "Nothing to restore: the files have not changed since, and a context edit took this message "
                "out of the transcript.",
                "dim",
            )
            return
        options.append(("Never mind", ""))
        choice = self.select(f"Rewind to before “{tui.fit(firsts[pick], 50)}”", options, filterable=False)
        if choice is None or options[choice][0] == "Never mind":
            return
        what = options[choice][0]
        listing = ", ".join(p for _, p in changes[:20]) + (
            f" and {len(changes) - 20} more" if len(changes) > 20 else ""
        )
        if "code" in what and record:
            try:
                try:
                    self.snaps.restore_to(record["commit"], require_end=True)
                except SnapshotConflict as exc:
                    if not self.overwrite_ok(exc):
                        return
                    self.snaps.restore_to(record["commit"], require_end=True, force=True)
            except SnapshotError as exc:
                self.say(f"The files could not be restored: {exc}", "err")
                return
        restoring_conversation = "conversation" in what and cut is not None
        if restoring_conversation:
            self.agent.cut_items(cut)
            self.agent.context_est = None
            self.agent.save_transcript()
            self.agent.journal("rewind", users=pick)
            self.agent.save_meta()
            self.save_messages(records[: max(pick - offset, 0)])
            self.fresh = self.fresh or cut == 0
            if "code" not in what and changes:
                self.agent.notes.append(
                    "[harness] the user rewound the conversation to before one of their messages; "
                    f"the files kept the changes made after it: {listing}."
                )
            self.prefill = text
            self.redraw_conversation()
        if "code" in what and not restoring_conversation:
            self.agent.notes.append(
                f"[harness] the user put the files back as they were before their message "
                f"“{firsts[pick][:80]}”: {listing}."
            )
        self.say(
            f"Rewound to before “{tui.fit(firsts[pick], 60)}”: "
            + {
                "Restore code and conversation": f"the conversation and {files}",
                "Restore conversation": "the conversation; the files stay as they are",
                "Restore code": f"{files}; the conversation stays",
            }[what]
            + ".",
            "ok",
        )

    def redraw_conversation(self, every: bool = False) -> None:
        """After a rewind, the full screen shows the conversation as it now is (*every*: all of its steps)."""
        if self.logc is None:
            return
        self.logc.clear()
        r = self.renderer
        r.printed, r.in_turn, r.in_reply, r.group, r.last_kind = False, False, False, None, None
        r.clear_activity()
        self.c.print()
        self.print_banner(self.c)
        r.printed, r.last_kind = True, "banner"
        if self.agent.items:
            self.replay(resumed=False, every=every)

    def finish_snapshot(self) -> None:
        """The turn's end, as an interface records it: undo and rewind then take back only the turn's own edits."""
        entries = [] if self.snaps.disabled else self.snaps.entries()
        if entries and not entries[-1].get("end"):
            try:
                self.snaps.finish(entries[-1]["commit"], self.snaps.diff(entries[-1]["commit"], max_chars=0)["to"])
            except SnapshotError:
                pass

    def overwrite_ok(self, exc: SnapshotConflict) -> bool:
        self.say(str(exc), "warn")
        # No first: Enter by habit must not overwrite the person's own work
        return (
            self.select(
                "Overwrite those changes too?",
                [
                    ("No, keep my changes", "nothing is restored"),
                    ("Yes, overwrite them", "/undo right after puts them back"),
                ],
                filterable=False,
            )
            == 1
        )

    def put_back(self) -> bool:
        """After a forced rewind: offer the person's overwritten changes back. True when that was the undo."""
        before, paths = self.snaps.overwritten or ("", [])
        listing = ", ".join(paths[:20]) + (f" and {len(paths) - 20} more" if len(paths) > 20 else "")
        if not paths:
            self.snaps.overwritten = None
            return False
        if (
            self.select(
                f"Put back your changes to {tui.fit(listing, 60)} that the rewind replaced?",
                [("No, undo the last turn instead", ""), ("Yes, put them back", "")],
                filterable=False,
            )
            != 1
        ):
            self.snaps.overwritten = None
            return False
        try:
            done = self.snaps.restore_paths(before, paths)
        except SnapshotError as exc:
            self.say(f"The files could not be restored: {exc}", "err")
            return True
        self.snaps.overwritten = None
        if done:
            files = ", ".join(p for _, p in done[:20]) + (f" and {len(done) - 20} more" if len(done) > 20 else "")
            self.agent.notes.append(f"[harness] the user put back their own changes to these files: {files}.")
        self.say(f"Put back {len(done)} file{'s' * (len(done) != 1)}.", "dim")
        return True

    def undo(self) -> None:
        self._wait_snapshot()
        if self.snaps.disabled:
            self.say(self.snaps.disabled, "warn")
            return
        if self.snaps.overwritten and self.put_back():
            return
        entries = self.snaps.entries()
        if not entries:
            self.say("Nothing to undo in this session.", "dim")
            return
        last = entries[-1]
        try:
            changes = self.snaps.changes_since(last["commit"])
        except SnapshotError as exc:
            self.say(f"The files could not be checked: {exc}", "err")
            return
        if not changes:
            self.snaps.drop(last["commit"])
            self.say(f"No file changes since before “{label_text(last)}”. /undo again to go further back.", "dim")
            return
        names = {"A": "remove (added)", "M": "restore", "D": "restore (deleted)"}
        listing = Text(f"Restore the files to how they were before “{label_text(last)}”:")
        for status, path in changes[:30]:
            listing.append(f"\n  {names.get(status, status):<18}", style="dim")
            listing.append(path)
        if len(changes) > 30:
            listing.append(f"\n  … {len(changes) - 30} more", style="dim")
        self.renderer.info(listing)
        # No first: Enter by habit must not put files back
        if (
            self.select(
                "Undo these changes?", [("No, keep them", ""), ("Yes, restore these files", "")], filterable=False
            )
            != 1
        ):
            self.say("Kept.", "dim")
            return
        try:
            try:
                _, done = self.snaps.undo() or (None, [])
            except SnapshotConflict as exc:
                if not self.overwrite_ok(exc):
                    return
                _, done = self.snaps.undo(force=True) or (None, [])
        except SnapshotError as exc:
            self.say(f"The files could not be restored: {exc}", "err")
            return
        files = ", ".join(p for _, p in done[:20]) + (f" and {len(done) - 20} more" if len(done) > 20 else "")
        self.agent.notes.append(
            f"[harness] the user undid the file changes made since their message "
            f"“{last['label']}”; these files are back to their earlier state: {files}."
        )
        files = f"{len(done)} file{'s' * (len(done) != 1)}"
        self.say(f"Undone: {files} restored. The model will be told with your next message.", "ok")

    def help(self) -> None:
        """The commands by what they are for, then the keys in as many columns as the width takes."""

        def build() -> Any:
            room = self.c.width - 4  # beside the margin and the keys' own indent
            table = Table.grid(padding=(0, 2))
            table.add_column(no_wrap=True)
            table.add_column(style="dim")
            for n, (title, group) in enumerate(COMMAND_GROUPS):
                if n:
                    table.add_row("", "")
                table.add_row(Text(title, style="title"), "")
                for name, about in group.items():
                    table.add_row(Text("  " + name, style="accent"), about)
            keys = tui.SHORTCUTS + [("\\ enter", "new line"), ("F1", "for help")]
            key_w, what_w = max(len(k) for k, _ in keys), max(len(w) for _, w in keys)
            cols = max(1, min(3, (room + 2) // (key_w + what_w + 4)))
            rows = -(-len(keys) // cols)
            grid = Table.grid(padding=(0, 2))
            for _ in range(cols):
                grid.add_column(style="accent", no_wrap=True, min_width=key_w)
                grid.add_column(style="dim", no_wrap=True, min_width=what_w)
            for r in range(rows):  # down the columns, as the shortcut list shows them
                cells: list[str] = []
                for c in range(cols):
                    i = c * rows + r
                    cells += list(keys[i]) if i < len(keys) else ["", ""]
                grid.add_row(*cells)
            return Group(table, Text(""), Text("Keys", style="title"), Padding(grid, (0, 0, 0, 2)))

        self.renderer.info(Deferred(build))

    def credentials(self, *, active_only: bool = False) -> list[str]:
        """List credentials by name, optionally limited to the one signing this session."""
        store = auth.Store()
        acct = store.active()
        found = []
        chatgpt = plan_signs(self.agent.cfg)
        env = str(self.agent.cfg.get("api_key_env") or "")
        if (chatgpt or not active_only) and acct and acct.get("refresh_token"):
            found.append(
                f"ChatGPT sign-in ({acct.get('email') or acct.get('subject')})"
                + ("" if acct.get("plan_usage") else ", plan usage not enabled")
                + (" (in use)" * chatgpt)
            )
        if active_only:
            if not chatgpt and self.agent.cfg.get("auth") != "none" and (key := key_text(env)):
                found.append(f"{key} (in use)")
            return found
        saved = store.api_keys()
        for name in sorted({v[2] for v in cli.KEY_SERVICES.values()} | set(saved)):
            used = " (in use)" if name == env and not chatgpt else ""
            if os.environ.get(name):
                found.append(f"{name} in the environment{used}")
            elif name in saved:
                found.append(f"{name} saved{used}")
        return found

    def compact(self) -> None:
        finished = threading.Event()
        self.agent.reset_cancel()

        def work() -> None:
            try:
                self.agent.compact_manually()
            finally:
                finished.set()

        try:
            done, _ = self.wait("Compacting context", work)
            if not done:
                # Unlike a detached lookup, this worker can still rewrite the active transcript.
                self.agent.cancel()
                finished.wait()
                self.agent.reset_cancel()
        except SessionBusy as exc:
            self.say(str(exc), "warn")
        finally:
            self.renderer.spinner.stop()

    def status(self) -> None:
        from fhl import mcp

        m, cfg = self.agent.meta, self.agent.cfg
        grid = Table.grid(padding=(0, 3))
        grid.add_column(style="dim", no_wrap=True)
        grid.add_column()
        window = cfg.get("context_window")
        estimate = self.agent.context_est
        used = estimate if estimate is not None else m["last_context_tokens"]
        cached = f" ({100 * m['cached_tokens'] / m['input_tokens']:.0f}% cached)" if m["input_tokens"] else ""
        grid.add_row("Model", f"{cfg['model']} · {cfg.get('reasoning_effort')} · {connection_text(cfg)}")
        grid.add_row("Account", plan_text(self.agent))
        grid.add_row(
            "Credentials", " · ".join(self.credentials(active_only=True)) or Text("none: /login", style="warn")
        )
        grid.add_row(
            "Context",
            f"{used:,} tokens"
            + (f" of {window:,} ({100 * used / window:.0f}%)" if window else "")
            + (" estimated" if estimate is not None else ""),
        )
        grid.add_row(
            "This session",
            f"model calls {m['model_calls']} · tool calls {m['tool_calls']} · context edits {m['transcript_edits']}",
        )
        grid.add_row(
            "Tokens",
            f"in {m['input_tokens']:,}{cached} · out {m['output_tokens']:,}"
            + (f" · {cost_text(self.agent)}" if cost_text(self.agent) else ""),
        )
        servers = len(mcp.servers(fhl_config.load_settings()))
        skills = len(session.skills(self.cwd, cfg.get("project_instructions", True) is not False, cfg=cfg))
        grid.add_row(
            "Extras",
            f"{servers} MCP server{'s' * (servers != 1)} (/mcp) · {skills} skill{'s' * (skills != 1)} (/skills)",
        )
        grid.add_row("Workdir", Text(short_path(resolve_workdir(cfg, self.cwd))))
        grid.add_row("Session", short_path(self.dir))
        self.renderer.info(grid)

    def side_question(self, text: str) -> None:
        from fhl import btw

        if not text:
            self.prefill = "/btw "
            return
        question = btw.Question(self.agent, text)

        def render(answer: str, width: int) -> list[tui.Fragments]:
            screen = tui.ScreenLog()
            console = Console(
                file=screen,  # ty: ignore[invalid-argument-type]
                width=width,
                force_terminal=True,
                highlight=False,
                legacy_windows=False,
                color_system=self.c.color_system or "standard",  # ty: ignore[invalid-argument-type]
            )
            console.push_theme(style.rich_theme(self.renderer.p))
            console.print(Md(answer, self.renderer.syntax))
            return screen.view(len(screen.lines))

        def details() -> str:
            usage = question.usage
            if not usage:
                return clean(question.note)
            cost = f" · ${usage['cost_usd']:.6f}" if usage["cost_known"] else " · cost unknown"
            counts = f"Side question: {usage['calls']} call(s) · in {usage['input_tokens']:,} · out {usage['output_tokens']:,}{cost} (not in /usage)"
            return "\n".join(filter(None, (clean(question.note), counts)))

        self.asking = "Side question"
        try:
            tui.side_answer(
                clean(text),
                question.answer,
                render,
                details,
                lambda: self.activity() if self.busy else [],
                style=self.style,
                input=self.pt_input,
                output=self.pt_output,
                log=self.log,
            )
        finally:
            question.cancel()
            self.asking = None

    def command(self, text: str) -> str | None:
        cmd, _, arg = text.partition(" ")
        arg = arg.strip()
        if cmd == "/btw":
            self.side_question(self.expand_pastes(arg))
        elif cmd == "/quit":
            return "quit"
        if cmd == "/undo":
            self.undo()
        elif cmd == "/help":
            self.help()
        elif cmd == "/provider":
            self.choose_provider(arg)
        elif cmd == "/model":
            if not arg:
                models = self.models()
                current = str(self.agent.cfg["model"])
                if models:
                    cache = fhl_config.models_cache()
                    api_base = model_api_base(self.agent.cfg)
                    prices = standard_prices(models, api_base=api_base, accounts=self.agent.cfg.get("accounts"))
                    rows = [(model_label(m, self.agent.cfg, cache), price_hint(prices.get(m))) for m in models]
                    if current in models:
                        i = models.index(current)
                        rows[i] = (rows[i][0], (rows[i][1] + "  current").strip())
                    # IDs and display names both select a listed row, so neither is "a name the service did not list".
                    known_names = list(models)
                    for m in models:
                        name = fhl_config.model_name(m, api_base=api_base, cache=cache)
                        if name != m:
                            known_names.append(name)
                    subtitle = "Used for this session and new ones · type a name the list does not have to use it"
                    if prices:
                        subtitle += "\nStandard USD / 1M tokens"
                    pick = self.select(
                        "Model",
                        rows,
                        initial=models.index(current) if current in models else 0,
                        subtitle=subtitle,
                        typed=("Use “{}”", "a name the service did not list"),
                        known=known_names,
                    )
                    # a typed name was asked for as it is: not asked about again
                    arg = pick if isinstance(pick, str) else models[pick] if pick is not None else ""
                    if isinstance(pick, str):
                        self.model_cache.setdefault(
                            (self.agent.cfg.get("api_format"), self.agent.cfg.get("api_base")), []
                        ).append(pick)
                else:
                    self.say("/model NAME switches to another model.", "dim")
            elif arg != self.agent.cfg.get("model"):
                # a typo was taken as is, saved as the default for new sessions, and the next call failed
                known = self.models()
                if known and arg not in known:
                    close = difflib.get_close_matches(arg, known, n=3, cutoff=0.4)
                    cache = fhl_config.models_cache()
                    rows = [(model_label(m, self.agent.cfg, cache), "") for m in close] + [
                        (f"Use {arg} anyway", "the service did not list it"),
                        ("Keep " + str(self.agent.cfg["model"]), ""),
                    ]
                    pick = self.select(
                        f"{arg} is not a model this service lists",
                        rows,
                        subtitle="Did you mean one of these?" if close else "",
                    )
                    arg = close[pick] if pick is not None and pick < len(close) else arg if pick == len(close) else ""
            gw = self.agent.cfg.get("gateway")
            route = fhl_config.gateway_route(arg, gw) if arg and gw else None
            if route and route["api_format"] != self.agent.provider.name:
                had_items = bool(self.agent.items)
                try:  # e.g. GPT -> Claude: the transcript changes format
                    self.agent.switch_api(arg, **route)
                except ValueError as exc:
                    self.say(str(exc), "err")
                    arg = ""
                else:
                    for k, v in route.items():
                        self.set_session_config(k, v)
                    if had_items:
                        self.say(
                            f"Switched to the {providers.API_FORMAT_NAMES[route['api_format']]} API; the transcript "
                            "was converted and earlier reasoning left out.",
                            "dim",
                        )
            if arg:
                effort = self.agent.cfg.get("reasoning_effort")
                self.set_config("model", arg)
                for key, value in fhl_config.model_changes(self.agent.cfg, arg).items():
                    self.set_session_config(key, value)
                self.renderer.server = urlparse_host(self.agent.cfg.get("api_base"))
                self.set_session_config("context_window", self.agent.cfg["context_window"])
                offered = fhl_config.model_efforts(self.agent.cfg)
                if self.agent.cfg.get("reasoning_effort") != effort and offered:
                    self.say(
                        f"Reasoning effort: {effort_label(effort, offered)} → "
                        f"{effort_label(self.agent.cfg.get('reasoning_effort'), offered)} "
                        f"({arg} takes {efforts_text(offered)})",
                        "dim",
                    )
            self.say(f"Model: {self.agent.cfg['model']}")
        elif cmd == "/effort":
            offered = fhl_config.model_efforts(self.agent.cfg)
            model = self.agent.cfg.get("model")
            if not offered:
                self.say(f"The reasoning effort of {model} cannot be set.", "dim")
                return None
            if arg == "off" or (arg == "on" and offered == ["none", "high"]):  # the names the picker shows
                arg = "none" if arg == "off" else "high"
            if not arg:
                current = str(self.agent.cfg.get("reasoning_effort"))
                pick = self.select(
                    "Reasoning effort",
                    [(effort_label(e, offered), "current" if e == current else "") for e in offered],
                    initial=offered.index(current) if current in offered else 0,
                    filterable=False,
                )
                arg = offered[pick] if pick is not None else ""
            if arg in offered:
                self.set_config("reasoning_effort", arg)
            elif arg:
                self.say(f"{model} takes the effort {efforts_text(offered)}", "err")
            self.say(f"Reasoning effort: {effort_label(self.agent.cfg.get('reasoning_effort'), offered)}")
        elif cmd == "/thinking":
            modes = Renderer.THINKING
            if not arg:
                about = {
                    "titles": "not in the conversation (the default; `fhl run` prints one line per step)",
                    "full": "each step's whole summary in the conversation",
                    "off": "nothing anywhere",
                }
                pick = self.select(
                    "Reasoning summaries",
                    [(m, about[m]) for m in modes],
                    initial=modes.index(self.renderer.thinking),
                    filterable=False,
                )
                arg = modes[pick] if pick is not None else self.renderer.thinking
            if arg not in modes:
                self.say(f"use one of: {', '.join(modes)}", "err")
                arg = self.renderer.thinking
            self.renderer.thinking = arg
            fhl_config.save_setting("show_thinking", arg)
            self.say(f"Reasoning summaries: {arg} (the full text is always kept in the transcript)")
        elif cmd == "/theme":
            names = list(style.THEMES)
            about = {"auto": "follow terminal appearance; /theme auto refreshes the background"}
            current = self.theme_setting if self.theme_setting in names else "auto"
            if not arg:
                pick = self.select(
                    "Theme",
                    [
                        (n, " · ".join(t for t in ("current" if n == current else "", about.get(n, "")) if t))
                        for n in names
                    ],
                    initial=names.index(current),
                    filterable=False,
                )
                arg = names[pick] if pick is not None else ""
            if arg in names:
                self.theme_setting = arg
                if arg in style.PALETTES:
                    self.apply_theme(arg)
                fhl_config.save_setting("theme", arg)
                if self.terminal_theme:
                    self.terminal_theme.set_auto(arg == "auto")
                    if arg == "auto":
                        self.terminal_theme.refresh()
            elif arg:
                self.say(f"/theme takes one of: {', '.join(names)}", "err")
            shown = self.theme_setting if self.theme_setting in names else "auto"
            self.say(f"Theme: {shown}")
        elif cmd == "/vim":
            on = (arg == "on") if arg in ("on", "off") else not (self.prompt is not None and self.prompt.vim)
            if self.prompt is not None:
                self.prompt.set_vim(on)
            fhl_config.save_setting("editor_mode", "vim" if on else "emacs")
            self.say(
                "Vim keys in the input: Esc for normal mode (Esc there stops the model), i to type again. "
                "/vim turns them off."
                if on
                else "The usual keys in the input again.",
                "dim",
            )
        elif cmd == "/mouse":
            on = (arg == "on") if arg in ("on", "off") else not tui.mouse_capture[0]
            tui.mouse_capture[0] = on
            fhl_config.save_setting("mouse", on)
            self.refresh()
            self.say(
                "Mouse on: the wheel scrolls the conversation and a drag copies (Option-drag selects as the "
                "terminal does). /mouse turns it off."
                if on
                else "Mouse off: select and copy as the terminal does; PgUp and PgDn scroll. /mouse turns it on.",
                "dim",
            )
        elif cmd == "/fork":
            self.fork(arg)
        elif cmd == "/status":
            self.status()
        elif cmd == "/compact":
            self.compact()
        elif cmd == "/context":
            editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
            path = self.dir / "transcript.json"
            before = path.read_bytes() if path.exists() else b""
            subprocess.call(shlex.split(editor) + [str(path)])
            if self.log is not None:  # the editor may have left the alternate screen
                sys.stdout.write("\x1b[?1049h")
                sys.stdout.flush()
            if (path.read_bytes() if path.exists() else b"") == before:
                self.say("The context is unchanged.", "dim")
            else:
                self.say("Your edits are sent with the next message (an invalid edit is reported and ignored).", "dim")
        elif cmd == "/skills":
            found = session.skills(
                self.cwd, self.agent.cfg.get("project_instructions", True) is not False, cfg=self.agent.cfg
            )
            grid = Table.grid(padding=(0, 2))
            grid.add_column(style="accent", no_wrap=True)
            grid.add_column(style="dim")
            for s in found:
                grid.add_row(s["name"], s["description"])
            self.renderer.info(grid if found else Text("No skills: `fhl skills` says where they go.", style="dim"))
        elif cmd == "/new":
            where = self._session_folder(arg)
            if where is None:
                return None
            moved = where != self.cwd
            overrides = {**self.overrides, **self.permissions()}
            if moved:
                # Trust belongs to a folder: session.create() takes it from the destination's own entry.
                overrides.pop("project_instructions", None)
            new_dir = session.create(where, interactive=True, overrides=overrides)
            if moved:
                self.open(new_dir, cwd=where)
            else:
                self.open(new_dir)
            self.forget_inputs()
            if moved:
                self._use_folder(where)
            self.start_over()
            self.say(f"New session {self.dir.name}" + (f" in {short_path(where)}" if moved else ""), "dim")
        elif cmd == "/resume":
            self.resume()
        elif cmd == "/rename":
            if arg:
                try:
                    session.set_title(self.dir, arg)
                except (OSError, RuntimeError) as exc:
                    self.say(f"Not renamed: {exc}", "err")
                    return None
                self.say(f"Renamed: {arg}", "dim")
            else:
                self.say("Usage: /rename <title>", "dim")
        elif cmd == "/export":
            target = Path(arg).expanduser() if arg else self.cwd / f"fhl-{self.dir.name}.html"
            text = (
                session.export_markdown(self.dir)
                if target.suffix.lower() in (".md", ".markdown")
                else export.export_html(self.dir)
            )
            target.write_text(text, encoding="utf-8")
            link = Text("Saved ")
            link.append(short_path(target), style=f"accent link file://{target.resolve()}")
            self.renderer.info(link)
        elif cmd == "/usage":
            m = self.agent.meta
            cached = f" ({100 * m['cached_tokens'] / m['input_tokens']:.0f}% cached)" if m["input_tokens"] else ""
            cost = f" · {cost_text(self.agent)}" if cost_text(self.agent) else ""
            calls = m["model_calls"]
            self.say(
                f"This session: {calls} model call{'s' * (calls != 1)} · in {m['input_tokens']:,}{cached} · "
                f"out {m['output_tokens']:,}{cost}"
            )
            if m.get("auth") == "chatgpt":  # the plan's limits are ChatGPT's to show
                self.say(f"Your ChatGPT plan's usage: {auth.USAGE_URL}", "dim")
        elif cmd == "/login":
            self.login()
        elif cmd == "/logout":
            self.logout(arg)
        elif cmd == "/mcp":
            self.mcp(arg)
        elif cmd == "/diff":
            self.diff(arg)
        elif cmd == "/copy":
            self.copy(arg)
        return None

    def permissions(self) -> dict[str, Any]:
        """The boundary this session runs in, for a session that takes its place (/new, a new sign-in)."""
        return {k: self.agent.cfg.get(k) for k in PERMISSION_KEYS if k in self.agent.cfg}

    def choose_provider(self, arg: str = "") -> None:
        """Switch this session and new sessions to another saved connection."""
        data = connections.overview()
        items = data["items"]
        active = self.agent.cfg.get("connection_id") or data["active"]
        if not items:
            self.say("No saved connections yet: /login creates one for a provider.", "dim")
            return

        def describe(p: dict[str, Any]) -> str:
            config = p["config"]
            api_format = config.get("api_format") or fhl_config.default_api_format()
            model = config.get("model") or fhl_config.DEFAULT_MODELS.get(api_format) or ""
            base = (
                (config.get("gateway") or {}).get("api_base")
                or config.get("api_base")
                or providers.get(api_format).api_base
            )
            detail = " · ".join(part for part in (model, base) if part)
            if p["id"] == active:
                detail += " · current"
            return detail

        if arg:
            matches = (
                [p for p in items if p["id"] == arg]
                or [p for p in items if p["name"] == arg]
                or [p for p in items if p["name"].casefold() == arg.casefold()]
            )
            if not matches:
                names = ", ".join(repr(p["name"]) for p in items)
                self.say(
                    f"No connection named {arg!r}. Available: {names}. Use /login to add a provider connection.", "err"
                )
                return
            if len(matches) > 1:
                self.say(
                    f"More than one connection matches {arg!r}; use its ID: "
                    + ", ".join(f"{p['id']} ({p['name']})" for p in matches),
                    "err",
                )
                return
            item = matches[0]
        else:
            pick = self.select(
                "Connection",
                [(p["name"], describe(p)) for p in items],
                initial=next((i for i, p in enumerate(items) if p["id"] == active), 0),
                subtitle="New sessions use it, and this conversation switches with it",
            )
            if pick is None:
                return
            item = items[pick]
        try:
            cid = item["id"]
            connections.mutate({"operation": "activate", "id": cid})
        except connections.ConnectionRequestError as exc:
            self.say(str(exc), "err")
            return
        self.use_connection(cid, item["name"])

    def use_connection(self, cid: str, name: str) -> None:
        """Bring this conversation, its session file and new sessions in step with the active connection *cid*."""
        target = fhl_config.new_config(self.cwd, interactive=True)
        old_api_format, new_api_format = (
            self.agent.provider.name,
            target.get("api_format") or fhl_config.default_api_format(),
        )
        had_items = bool(self.agent.items)
        if new_api_format != old_api_format:
            try:  # e.g. GPT -> Claude: the transcript changes format
                self.agent.switch_api(str(target.get("model") or ""), new_api_format)
            except ValueError as exc:
                self.say(f"{exc}: new sessions now use {name}.", "err")
                return
            if had_items:
                self.say(
                    f"Switched to the {providers.API_FORMAT_NAMES.get(new_api_format, new_api_format)} API; the "
                    "transcript was converted and earlier reasoning left out.",
                    "dim",
                )
        keys = (*fhl_config.CONNECTION_SETTINGS, "accounts", "model_defaults", "connection_id")
        for key in keys:
            self.agent.cfg.pop(key, None)
        for key in keys:
            if key in target:
                self.agent.cfg[key] = target[key]
        self.agent.cfg["connection_id"] = cid
        cfg = sessionconfig.read(self.dir)
        for key in keys:
            cfg.pop(key, None)
        for key in keys:
            if key in target:
                cfg[key] = target[key]
        cfg["connection_id"] = cid
        fhl_config._atomic_write_json(sessionconfig.write_path(self.dir), cfg)
        for key in keys:
            if key in self.overrides:
                self.overrides[key] = target[key]
        self.renderer.server = urlparse_host(self.agent.cfg.get("api_base"))
        self.say(f"Connection: {name} · {self.agent.cfg.get('model')}")
        if not connections.credential(self.agent.cfg)["ready"]:
            self.say("No credentials for this connection yet: /login, or set its key variable.", "warn")

    # ---- signing in and out ---------------------------------------------------------------------------------------- #
    def login(self) -> bool:
        """One list of every service: sign in to it or save its API key. Returns whether this session has
        credentials afterwards."""
        missing = fhl_config.credentials_problem(self.agent.cfg) is not None
        order = ["opencode-go", "opencode-zen"]
        services = order + [name for name in cli.KEY_SERVICES if name not in order]
        rows = []
        for name in services:
            label = cli.KEY_SERVICES[name][0]
            spec = fhl_config.SERVICES.get(name) or {}
            model = spec.get("model") or fhl_config.DEFAULT_MODELS.get(spec.get("api_format") or "") or ""
            rows.append((label, str(model)))
        rows.append(("ChatGPT sign-in", "use your Plus or Pro plan; opens the browser"))
        rows.append(("A gateway or a local server", "LiteLLM, Ollama, vLLM: how to set one up"))
        pick = self.select(
            "Set up fhl" if missing else "Sign in",
            rows,
            subtitle=("Nothing to sign requests with yet. " if missing else "")
            + "Pick how the model is reached; /login brings this list back.",
        )
        if pick is None:
            ready = not missing
        elif pick < len(services):
            self.login_key(services[pick], default=missing)
            ready = self.adopt_credentials()
        elif pick == len(services):
            self.login_chatgpt()
            ready = self.adopt_credentials()
        else:
            self.login_server()
            ready = self.adopt_credentials()
        if missing and not ready:
            self.say("Nothing to sign requests with yet: /login brings the choices back.", "warn")
        return ready

    def login_server(self) -> None:
        """Set up a local server or gateway, saving it as a connection in config.json."""
        pick = self.select(
            "Local server or gateway",
            [
                ("Ollama (local)", "http://localhost:11434/v1 · no API key"),
                ("LM Studio (local)", "http://localhost:1234/v1 · no API key"),
                ("Another server", "ask for the address, API format or gateway, key and model"),
                ("Show setup docs", f"docs/gateway.md · {GATEWAY_DOC}"),
            ],
            filterable=False,
            subtitle="Saved as a connection in config.json; /provider switches between connections",
        )
        if pick is None:
            return
        if pick in (0, 1):
            name, base = (
                ("Ollama (local)", "http://localhost:11434/v1")
                if pick == 0
                else ("LM Studio (local)", "http://localhost:1234/v1")
            )
            model = self.ask(
                "Model name", "The model this server serves", default=fhl_config.DEFAULT_MODELS.get(providers.CHAT, "")
            )
            if not model or not model.strip():
                return
            self.save_server(
                name,
                {
                    "api_format": providers.CHAT,
                    "api_base": base,
                    "auth": "none",
                    "model": model.strip(),
                },
            )
            return
        if pick == 2:
            self.login_custom_server()
            return
        self.say(
            "A gateway (LiteLLM, OpenRouter) or a local server (Ollama, vLLM) is named in "
            f'{short_path(fhl_config.settings_path())}: "api_base" and "api_format", or "gateway" for one '
            f"that serves several model families.\nHow to: docs/gateway.md · {GATEWAY_DOC}"
        )

    def login_custom_server(self) -> None:
        """Ask what a server provides and save the connection, including its API key when one is needed."""
        kind = self.select(
            "What does the server serve?",
            [
                ("One API format", "Chat Completions, Responses or Anthropic Messages at one address"),
                ("Gateway (several API formats)", "LiteLLM-style: the model name picks the API format, one key"),
            ],
            filterable=False,
        )
        if kind is None:
            return
        address = self.ask("Server address", "e.g. http://localhost:11434/v1 or https://gateway.example/v1")
        if not address or not address.strip():
            return
        try:
            base = connections.endpoint(address.strip())
        except connections.ConnectionRequestError as exc:
            self.say(str(exc), "err")
            return
        default_name, loopback = connections.custom_server_defaults(base)
        chosen = self.ask(
            "Connection name", "Shown in /provider; used as its key in config.json when valid", default=default_name
        )
        if chosen is None:
            return
        name = chosen.strip() or default_name
        api_format: str | None = None
        if kind == 0:
            formats = (providers.CHAT, providers.RESPONSES, providers.ANTHROPIC)
            pick = self.select(
                "API format",
                [(fmt, providers.API_FORMAT_NAMES.get(fmt, fmt)) for fmt in formats],
            )
            if pick is None:
                return
            api_format = formats[pick]
        env = ""
        if api_format == providers.ANTHROPIC:
            needs_key = 1
        else:
            needs_key = self.select(
                "Does it need an API key?",
                [("No API key", "a local or unauthenticated server"), ("API key", "saved under a variable name")],
                initial=1 if not loopback else 0,
                filterable=False,
            )
            if needs_key is None:
                return
        key = None
        if needs_key:
            env = self.ask(
                "Key variable name",
                "The variable the key is saved under, e.g. GATEWAY_API_KEY",
                default="GATEWAY_API_KEY",
            )
            if not env or not env.strip():
                return
            env = env.strip()
            try:
                connections.validate_advanced({"api_key_env": env})
            except connections.ConnectionRequestError as exc:
                self.say(str(exc), "err")
                return
            key = self.secret(
                f"{name} API key",
                f"Saved in {short_path(auth.Store().path)}; it is never shown or put in config.json.",
            )
            if key is None:
                return
            if not key and providers.api_key(env):
                if (
                    self.select(f"Use {env} for {base}?", [("Cancel", ""), ("Use existing key", env)], filterable=False)
                    != 1
                ):
                    return
            elif not key:
                self.say("No key given; nothing was saved.", "dim")
                return
        model = self.ask(
            "Model name",
            "The model this server serves",
            default=fhl_config.DEFAULT_MODELS.get(api_format or providers.RESPONSES, ""),
        )
        if not model or not model.strip():
            return
        config: dict[str, Any] = {"model": model.strip()}
        if kind == 1:
            config["gateway"] = {"api_base": base, **({"api_key_env": env} if env else {})}
        else:
            assert api_format is not None
            config.update({"api_format": api_format, "api_base": base})
            if needs_key:
                config.update({"auth": "api_key", "api_key_env": env})
            else:
                config["auth"] = "none"
        self.save_server(name, config, (env, key) if key else None)

    def save_server(self, name: str, config: dict[str, Any], key: tuple[str, str] | None = None) -> None:
        """Save *config* as connection *name* and switch to it; *key* (variable, value) goes to auth.json."""
        from fhl import connections as conn

        try:
            result = conn.mutate(
                {"operation": "save", "name": name, "config": config, "default": True}, custom_login=True
            )
        except conn.ConnectionRequestError as exc:
            self.say(str(exc), "err")
            return
        if key is not None:
            auth.Store().set_api_key(key[0], key[1])
        self.use_connection(str(result["id"]), name)

    def login_chatgpt(self) -> None:
        store = auth.Store()
        hint = cli.remote_sign_in()

        def notify(text: str) -> None:
            words, _, url = text.partition("\n")
            self.say(words)
            # The link as one line of its own with nothing before it: copied from the screen, it still opens.
            self.c.print(Text(url, style="accent"), overflow="fold", crop=False)
            if url and self.prompt is not None:
                tui.copy_to_clipboard(url, self.prompt.app.output)
                self.say("The link is on the clipboard too.", "dim")
            if hint:
                self.say(hint, "warn")

        try:
            done, got = self.wait(
                "Waiting for the sign-in in your browser",
                lambda: auth.login(store, notify=notify, open_browser=(lambda url: None) if hint else None),
            )
        except auth.AuthError as exc:
            self.say(f"Sign-in failed: {exc}", "err")
            return
        if not done:
            self.say("Stopped waiting for the browser; nothing was changed.", "dim")
            return
        acct, first = got
        if not acct.get("plan_usage"):
            self.say(
                "Plan usage was not granted, so fhl cannot use your ChatGPT plan with this sign-in. "
                "/login again and allow it, or save an API key.",
                "warn",
            )
            return
        self.say(f"Signed in with ChatGPT as {acct.get('email') or acct.get('subject')}.", "ok")
        if first:
            self.say(
                "You're using your ChatGPT plan — fhl's requests count toward your ChatGPT plan "
                f"usage. Manage usage: {auth.USAGE_URL}",
                "bold",
            )
        fhl_config.set_default_api_format(providers.RESPONSES, {"auth": "chatgpt"}, connection_name="ChatGPT sign-in")
        active = fhl_config.read_settings().get("active_connection")
        if active:
            self.use_connection(str(active), "ChatGPT sign-in")

    def ask_places(self, service: str, label: str) -> dict[str, str] | None:
        """What the service's address leaves open (a region, a resource); None when the person stops or gives one
        that cannot be, and then nothing is saved."""
        hints = {
            "region": "Where its models are called, like us-east-1 or eu-west-1.",
            "resource": "Your resource's name, as it appears in its endpoint address.",
        }
        places: dict[str, str] = {}
        for place, offered in fhl_config.service_places(service).items():
            answer = self.ask(f"{label} {place}", hints.get(place, ""), default=offered)
            if answer is None:  # Esc: nothing asked for is saved
                return None
            places[place] = answer.strip()
            problem = fhl_config.place_problem(place, places[place])
            if problem:
                self.say(f"{problem} Nothing was saved.", "dim")
                return None
        return places

    def login_key(self, service: str, default: bool = False) -> None:
        """Ask for an API key without showing it and save it in auth.json: it goes from the masked field to the
        store and is never printed, logged or put in the input's history. *default*: the service was picked by
        name, so new sessions use it without a second question."""
        label, api_format, name = cli.KEY_SERVICES[service]
        places = self.ask_places(service, label)
        if places is None:
            return
        preset = fhl_config.SERVICES.get(service) or {}
        model = None
        if preset.get("deployment"):
            model = self.ask(
                f"{label} deployment name",
                "The name the model was given when it was deployed.",
                default=str(preset.get("model") or ""),
            )
            if not (model or "").strip():
                return
            assert isinstance(model, str)
            model = model.strip()
        where = short_path(auth.Store().path)
        key = None
        shared = fhl_config.shared_key(service)
        if shared:
            other_label, other_env, existing = shared
            pick = self.select(
                f"Use the {other_label} key for {label}?",
                [("Yes", f"copy the key from {other_env}; it is not shown"), ("No", f"enter a different {label} key")],
                filterable=False,
            )
            if pick is None:
                return
            if pick == 0:
                key = existing
        if not key:
            key = self.secret(
                f"{label} API key",
                f"Paste or type it; it is not shown. It is saved in {where}, which only your account can read.",
            )
        if not key:
            self.say("No key given; nothing was saved.", "dim")
            return
        said, _ = cli.save_key(
            label, api_format, name, key, default=default, service=service, places=places, model=model
        )
        del key
        self.say(f"{label} API key saved in {where}.", "ok")
        for line in said[1:]:
            self.say(line, "dim")
        if os.environ.get(name):
            self.say(f"{name} is set in the environment and comes first; the saved key is used when it is not.", "dim")
        if api_format is not None:
            active = fhl_config.read_settings().get("active_connection")
            if active:
                self.use_connection(str(active), label)

    def adopt_credentials(self) -> bool:
        """After a sign-in: can this session use it? One that has not said anything yet and was made for another
        connection gives way to a session using the new default connection in the same folder."""
        if fhl_config.credentials_problem(self.agent.cfg) is None:
            return True
        if self.agent.items or self.busy:
            return False
        before = self.dir
        d = session.create(self.cwd, interactive=True, overrides=self.permissions())
        cfg = sessionconfig.read(d)
        usable = fhl_config.credentials_problem(cfg) is None
        discard(before if usable else d)
        if usable:
            self.open(d)
            self.say(f"This session now uses {cfg.get('model')} ({cfg.get('api_format')}).", "dim")
        return usable

    def logout(self, target: str = "") -> None:
        """Remove a saved connection (with its API key when no other connection uses it), a saved key, or the
        ChatGPT sign-in."""
        store = auth.Store()
        acct = store.active()
        profiles = fhl_config.load_settings().get("connections")
        profiles = profiles if isinstance(profiles, dict) else {}
        if target:
            matches = connections.matches(profiles, target)
            if len(matches) != 1:
                self.say(
                    f"More than one connection matches {target!r}; use its ID."
                    if matches
                    else f"No saved connection named {target!r}.",
                    "err",
                )
                return
            self.remove_connection(matches[0])
            return
        entries: list[tuple[str, str, str, str]] = []  # (kind, id, label, detail)
        referenced: set[str] = set()
        has_sign_in_connection = False
        for cid, profile in profiles.items():
            if not isinstance(profile, dict) or not isinstance(profile.get("config"), dict):
                continue
            config = profile["config"]
            label = str(profile.get("name") or cid)
            envs = connections.key_references_for(config)
            referenced.update(envs)
            if connections.uses_sign_in(config):
                has_sign_in_connection = True
                detail = "ChatGPT sign-in"
            else:
                detail = f"uses {', '.join(envs)}" if envs else "no API key"
            entries.append(("connection", cid, label, detail))
        if acct and acct.get("refresh_token") and not has_sign_in_connection:
            entries.append(("chatgpt", "chatgpt", "ChatGPT sign-in", str(acct.get("email") or "")))
        for name in sorted(store.api_keys()):
            if name in referenced:
                continue
            service = next((v[0] for v in cli.KEY_SERVICES.values() if v[2] == name), None)
            entries.append(("key", name, f"{service} API key" if service else f"API key {name}", f"saved as {name}"))
        if not entries:
            self.say(
                "Nothing to remove: no saved connection, no ChatGPT sign-in and no saved API key."
                + (" A key in the environment is not fhl's to remove." if self.credentials() else ""),
                "dim",
            )
            return
        chosen = entries
        if len(entries) > 1:
            rows = [(label, detail) for _, _, label, detail in entries]
            rows.append(("All of them", "every saved connection, the sign-in and unreferenced keys"))
            pick = self.select(
                "Remove which?",
                rows,
                filterable=False,
                subtitle="A connection takes its key with it only when no other connection uses the key",
            )
            if pick is None:
                return
            chosen = entries if pick == len(entries) else [entries[pick]]
        for kind, ident, label, _ in chosen:
            if kind == "connection":
                self.remove_connection(ident)
            elif kind == "chatgpt":
                self.revoke_chatgpt(store)
            else:
                self.remove_key(store, ident, label)
        if fhl_config.credentials_problem(self.agent.cfg):
            self.say("This session has nothing to sign requests with now: /login.", "warn")

    def remove_connection(self, cid: str) -> None:
        """Remove saved connection *cid*; its ChatGPT sign-in or unused API key goes with it."""
        profiles = fhl_config.load_settings().get("connections")
        profile = profiles.get(cid) if isinstance(profiles, dict) else None
        if not isinstance(profile, dict):
            return
        config = profile.get("config") if isinstance(profile.get("config"), dict) else {}
        name = str(profile.get("name") or cid)
        envs = connections.key_references_for(config)
        sign_in = connections.uses_sign_in(config)
        connections.remove(cid)
        self.say(f"Removed connection {name}.")
        if sign_in and not connections.sign_in_referenced():
            self.revoke_chatgpt(auth.Store())
        for env in envs:
            used_by = connections.key_references(env)
            if used_by:
                self.say(f"Kept the saved {env} API key: still used by {', '.join(used_by)}.")
            else:
                self.remove_key(auth.Store(), env, env)

    def remove_key(self, store: Any, env: str, label: str) -> None:
        store.set_api_key(env, None)
        self.say(
            f"Removed the saved {label}."
            + (f" {env} is still set in the environment and stays in use." if os.environ.get(env) else "")
        )

    def revoke_chatgpt(self, store: Any) -> None:
        done, revoked = self.wait("Revoking the ChatGPT sign-in", lambda: auth.logout(store))
        self.say(
            "Signed out of ChatGPT."
            if done and revoked
            else "Signed out of ChatGPT here; revocation was not confirmed."
            if done
            else "Still revoking the ChatGPT sign-in in the background."
        )

    # ---- /mcp, /diff, /copy ---------------------------------------------------------------------------------------- #
    def mcp(self, arg: str = "") -> None:
        """The person's MCP servers; one of them, asked for its tools. Looking only: the model reaches a server from
        bash, and servers are added and removed with `fhl mcp`."""
        from fhl import mcp

        known = mcp.servers(fhl_config.load_settings())
        if not known:
            self.say(
                "No MCP servers. Add one from a shell: `fhl mcp add NAME -- COMMAND [ARGS...]` or "
                "`fhl mcp add NAME --url URL`.",
                "dim",
            )
            return
        names = list(known)
        if arg and arg not in known:
            self.say(f"No MCP server is called {arg!r}; there are: {', '.join(names)}.", "err")
            return
        if not arg:
            pick = self.select(
                "MCP servers",
                [(n, mcp.describe(known[n])) for n in names],
                subtitle="Enter asks a server for its tools. The model reaches them from bash "
                "(fhl mcp tools, fhl mcp call).",
            )
            if pick is None:
                return
            arg = names[pick]
        spec = known[arg]

        def ask() -> list[dict[str, Any]]:
            with mcp.open_client(arg, spec, timeout=MCP_TIMEOUT_S) as client:
                return client.tools()

        try:
            done, tools = self.wait(f"Asking {arg} for its tools", ask)
        except mcp.McpError as exc:
            self.say(f"{arg}: {exc}", "err")
            return
        if not done:
            return
        head = Text(arg, style="title")
        head.append(f" · {mcp.describe(spec)} · {len(tools)} tool{'s' * (len(tools) != 1)}", style="dim")
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="accent", no_wrap=True)
        grid.add_column(style="dim", no_wrap=True, overflow="ellipsis")
        for tool in tools:
            grid.add_row(str(tool["name"]), (str(tool.get("description") or "").strip().splitlines() or [""])[0])
        self.renderer.info(Group(head, grid) if tools else head)

    def diff(self, arg: str = "") -> None:
        """What the files changed since the last message (/diff all: since the first one this session still has a
        checkpoint for): which files, by how much, and the diff itself; the first line says which range it is. It
        reads the checkpoints /undo goes back to and changes nothing."""
        self._wait_snapshot()
        if self.snaps.disabled:
            self.say(self.snaps.disabled.replace("undo is off", "there are no file checkpoints"), "warn")
            return
        entries = self.snaps.entries()
        if not entries:
            self.say("Nothing to compare with yet: the files are recorded when you send a message.", "dim")
            return
        every = arg == "all" or arg.startswith("all ")
        path = arg[3:].strip() if every else arg
        base = entries[0] if every else entries[-1]
        try:
            with self.snap_lock:
                files, text = file_changes(self.snaps, base["commit"], path)
        except SnapshotError as exc:
            self.say(f"Could not compare the files: {exc}", "err")
            return
        which = "your first message" if every and len(entries) > 1 else "your last message"
        since = f"since {which}, “{tui.fit(label_text(base), 50)}”"
        if not every and len(entries) > 1:
            since += " (/diff all: the whole session)"
        if not files:
            self.say(f"No file changes {since}" + (f" in {path}." if path else "."), "dim")
            return
        self.renderer.info(Deferred(lambda: diff_view(files, text, since, self.c.width - 4)))

    def replies(self) -> list[str]:
        """What the model said, a reply each, oldest first."""
        out = []
        for e in export.timeline(self.dir):
            said = e.get("text") if e["kind"] == "assistant" else e.get("summary") if e["kind"] == "finish" else ""
            if said and str(said).strip():
                out.append(str(said))
        return out

    def copy(self, arg: str = "") -> None:
        """/copy: the model's last reply; /copy N: the Nth from the end; /copy code: a code block of the last reply
        (asked which, when it has several)."""
        replies = self.replies()
        what, _, rest = arg.partition(" ")
        rest = rest.strip()
        code = what == "code"
        nth = rest if code else what
        if nth and not nth.isdigit():
            self.say("Use /copy, /copy N (the Nth reply from the end) or /copy code.", "err")
            return
        n = int(nth or 1)
        if not replies:
            self.say("No reply to copy yet.", "dim")
            return
        if not 1 <= n <= len(replies):
            self.say(
                f"There {'is' if len(replies) == 1 else 'are'} {len(replies)} "
                f"repl{'y' if len(replies) == 1 else 'ies'} to copy from.",
                "dim",
            )
            return
        text, which = replies[-n], "last reply" if n == 1 else f"reply {n} from the end"
        if code:
            blocks = code_blocks(text)
            if not blocks:
                self.say(f"No code block in the model's {which}.", "dim")
                return
            pick = 0
            if len(blocks) > 1:
                rows = [
                    (
                        tui.fit((b.strip().splitlines() or [""])[0], 70),
                        f"{lang or 'text'} · {b.count(chr(10)) + 1} lines",
                    )
                    for lang, b in blocks
                ]
                pick = self.select("Copy which code block?", rows, subtitle=f"From the model's {which}")
                if pick is None:
                    return
            text, which = blocks[pick][1], f"code block from the {which}"
        tui.copy_to_clipboard(text, self.prompt.app.output if self.prompt else self.pt_output)
        self.say(f"Copied the model's {which} ({len(text):,} characters).", "ok")

    def forget_inputs(self) -> None:
        self.images.clear()
        self.image_paths.clear()
        self.pastes.clear()

    def _use_folder(self, where: Path) -> None:
        """Point this session's commands, @ files and history at *where* when it moves folder."""
        self.cwd = where
        if self.prompt is not None:
            self.prompt.files = inputs.FileIndex(where)
            history = self.prompt.buffer.history
            if isinstance(history, inputs.ProjectHistory):
                history.set_cwd(where)

    def start_over(self) -> None:
        """Another session on the screen (/new, /resume, /fork): the last one's conversation goes; this one's welcome
        and, when it has one, its conversation. Inline (no full screen) the terminal keeps what it printed, so a
        rule sets the new one apart."""
        r = self.renderer
        r.close_line()
        r.end_group()
        r.in_turn = r.in_reply = False
        r.last_output = None
        if self.logc is not None:
            self.logc.clear()
            r.printed, r.last_kind = False, None
            self.c.print()
        else:
            self.c.print()
            self.c.print(Text("─" * max(self.c.width - 1, 10), style="rule"))
        self.print_banner(self.c)
        r.printed, r.last_kind = True, "banner"
        if self.resumed and self.agent.items:
            self.replay()

    def _session_folder(self, arg: str) -> Path | None:
        where = self.cwd
        raw = arg[1:].strip() if arg.startswith("@") else arg
        if raw:
            try:
                target = Path(raw).expanduser()
                if not target.is_absolute():
                    target = self.cwd / target
                target = target.resolve(strict=True)
            except OSError, RuntimeError:
                self.say(f"Not a folder: {raw}", "err")
                return None
            if not target.is_dir():
                self.say(f"Not a folder: {short_path(target)}", "err")
                return None
            where = target
        moved = where != self.cwd
        if moved and session.trust(where) is None:
            rows = [
                ("Yes, I trust this folder", "its AGENTS.md and project skills are loaded"),
                ("No", "its AGENTS.md and project skills are left out"),
            ]
            pick = self.select(
                "Do you trust the files in this folder?",
                rows,
                filterable=False,
                subtitle=f"{session.project_key(where)}\n Either way, commands run with your permissions: fhl "
                "has no sandbox. Use a container for code you do not trust.",
            )
            if pick is None:
                return None
            session.set_trust(where, pick == 0)
        return where

    def fork(self, arg: str = "") -> None:
        """Copy the conversation, optionally continuing in another folder."""
        self._wait_snapshot()
        if not self.agent.items:
            self.say("Nothing to fork yet: send a message first.", "dim")
            return
        where = self._session_folder(arg)
        if where is None:
            return
        destination = where if where != self.cwd else None
        before = self.dir.name
        items = self.agent.items
        if destination is not None:
            # Read pending /context edits without adopting or journaling them in the source session.
            try:
                items = Agent._transcript_items((self.dir / "transcript.json").read_bytes())
            except KeyError, ValueError:
                self.say("Cannot fork: invalid transcript.json. Check /context.", "err")
                return
        d = session.fork(
            self.dir,
            items=items,
            messages=self.messages(),
            destination=destination,
            model_overrides={k: self.agent.cfg[k] for k in ("model", "reasoning_effort") if k in self.overrides},
        )
        self.open(d, cwd=destination)
        self.forget_inputs()
        if destination is not None:
            self._use_folder(destination)
        self.start_over()
        self.say(
            f"Forked into {d.name}; the conversation goes on here. {before} is kept as it was: "
            f"/resume or fhl --resume {before}.",
            "dim",
        )

    def resume(self) -> None:
        """This folder's sessions to switch to; ctrl+a every folder's. ctrl+r renames the one marked, ctrl+d moves
        it to the trash (asked first)."""
        everywhere = False
        while True:
            found = [
                s
                for s in (session.all_sessions() if everywhere else session.for_cwd(self.cwd))
                if s["path"] != self.dir
            ]
            if not found and not everywhere and not [s for s in session.all_sessions() if s["path"] != self.dir]:
                self.say("No earlier sessions.", "dim")
                return
            keys = ("ctrl+a this folder" if everywhere else "ctrl+a every folder") + " · ctrl+r rename · ctrl+d delete"
            pick = self.select(
                "Resume a session" + (" · every folder" if everywhere else ""),
                session_rows(found, folders=everywhere),
                subtitle="" if found else "None in this folder: ctrl+a shows every folder's.",
                actions={"c-a": "all", "c-r": "rename", "c-d": "delete"},
                keys=keys,
            )
            if pick is None:
                return
            if isinstance(pick, tuple):
                what, at = pick
                if what == "all":
                    everywhere = not everywhere
                elif at is not None and what == "rename":
                    title = self.ask("Rename the session", default=str(found[at].get("title") or ""))
                    if title:
                        try:
                            session.set_title(found[at]["path"], title)
                        except (OSError, RuntimeError) as exc:
                            self.say(f"Not renamed: {exc}", "err")
                elif at is not None and what == "delete":
                    title = tui.fit(str(found[at].get("title") or found[at]["path"].name), 50)
                    trash = short_path(auth.data_home() / "trash")
                    sure = self.select(
                        f"Delete “{title}”?",
                        [("No, keep it", ""), ("Yes, delete it", f"moved to {trash}, from where it can come back")],
                        filterable=False,
                    )
                    if sure == 1:
                        try:
                            session.trash(found[at]["path"])
                        except (OSError, RuntimeError) as exc:
                            self.say(f"Not deleted: {exc}", "err")
                continue
            chosen = found[pick]
            where = session.resume_cwd(chosen["path"], self.cwd, chosen.get("cwd"))
            moved = where != self.cwd
            self.open(chosen["path"], cwd=where if moved else self.cwd)
            self.forget_inputs()
            if moved:  # its folder: commands and @ files are there
                self._use_folder(where)
            self.start_over()
            if moved:
                self.say(f"This session works in {short_path(where)}: commands and @ files are from there now.", "dim")
            return

    def models(self) -> list[str]:
        """The models to pick from. A saved list is served as it is (config edits show at once, before the
        per-process cache); otherwise a gateway's list can take seconds: the screen says it is being fetched (and
        what is typed meanwhile does not end up in the picker's filter); it is fetched once per API."""
        saved = connections.saved_models(self.agent.cfg)
        if saved is not None:
            return list(saved)
        key = (self.agent.cfg.get("api_format"), self.agent.cfg.get("api_base"))
        if self.model_cache.get(key):
            return self.model_cache[key]
        if models_key(self.agent.cfg) in _models_seen:  # fetched at the start, in the background
            self.model_cache[key] = models_now(self.agent.cfg)
            return list(self.model_cache[key])
        try:
            done, got = self.wait("Listing the models", lambda: list_models(self.agent.cfg))
        except Exception as exc:  # noqa: BLE001
            _, message = connections.discovery_error(exc)
            self.say(message, "err")
            return []
        if not done:
            return []
        self.model_cache[key] = list(got)
        return list(got)


def label_text(entry: dict[str, Any]) -> str:
    """A checkpoint's label (the start of the message it was taken for), with … where it was cut: labels written
    before they were cut that way stopped at 80 characters, mid-word."""
    label = str(entry.get("label") or "")
    return label + "…" if len(label) >= 80 and not label.endswith("…") else label


def urlparse_host(api_base: Any) -> str:
    from urllib.parse import urlparse

    return urlparse(str(api_base or "")).netloc or "the server"


# A gateway's model list takes seconds to fetch, and a picker that waits for it feels broken: what was fetched is
# kept for the process (per service, not per key value) and shown at once, and fetched again behind it when old.
MODELS_FRESH_S = 600
WARM = True  # off in tests: a fetch nobody asked for would reach fake servers
_models_seen: dict[tuple[str, ...], tuple[float, list[str]]] = {}
_models_warming: set[tuple[str, ...]] = set()
_models_lock = threading.Lock()


def models_key(cfg: dict[str, Any]) -> tuple[str, ...]:
    gw = cfg.get("gateway")
    if gw:
        return (
            "gateway",
            str(gw.get("api_base") or ""),
            str(gw.get("api_key_env") or ""),
            json.dumps(gw, sort_keys=True),
        )
    return (
        str(cfg.get("api_format") or "openai-responses"),
        str(cfg.get("api_base") or ""),
        str(cfg.get("api_key_env") or ""),
        str(cfg.get("auth") or "auto"),
    )


def model_api_base(cfg: dict[str, Any]) -> Any:
    """The service that published the model list a picker shows: the gateway's list, not the current route."""
    gw = cfg.get("gateway")
    return gw.get("api_base") if isinstance(gw, dict) and gw.get("api_base") else cfg.get("api_base")


def model_label(model: str, cfg: dict[str, Any], cache: dict[str, Any] | None = None) -> str:
    """A model in the pickers: its ID, and its cached display name beside it when they differ."""
    name = fhl_config.model_name(model, api_base=model_api_base(cfg), cache=cache)
    return model if name == model else f"{model} ({name})"


def list_models(cfg: dict[str, Any]) -> list[str]:
    """The models a session with this config can switch to, fetched now (and kept for models_now). Raises
    LookupError (with what to do) without a key."""
    got = _fetch_models(cfg)
    with _models_lock:
        _models_seen[models_key(cfg)] = (time.time(), list(got))
    return got


def standard_prices(models: list[str], *, api_base: str | None = None, accounts: Any = None) -> dict[str, list[str]]:
    """Reference prices, not a connection's negotiated rate; read the synced catalog once per picker."""
    fields = ("input", "output")

    def amount(value: Any) -> str:
        if type(value) not in (float, int) or not 0 <= value < 1e300:
            return "—"
        # Decimal on the printed float avoids binary noise turning an exact cent into the next one.
        cents = (Decimal(str(value)) * 100_000_000).to_integral_value(rounding=ROUND_CEILING)
        return f"{cents / 100:.2f}$"

    result = {}
    for model in models:
        rate = PRICING.get(base_model(model)) or cached_pricing(model, api_base=api_base, accounts=accounts)
        if rate:
            result[model] = [amount(rate.get(key)) for key in fields]
    return result


def price_hint(prices: list[str] | None) -> str:
    if not prices:
        return ""
    inp, out = prices
    return f"{inp} / {out}"


def effort_label(effort: Any, offered: list[str]) -> str:
    """How a level is called: "none" is thinking off, and a model that only turns thinking on or off has on/off."""
    if effort == "none":
        return "off"
    return "on" if offered == ["none", "high"] and effort == "high" else str(effort)


def efforts_text(offered: list[str]) -> str:
    names = [effort_label(e, offered) for e in offered]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"


def models_now(cfg: dict[str, Any]) -> list[str]:
    """The list at once when it was fetched before (fetched again in the background when old), else fetched now."""
    hit = _models_seen.get(models_key(cfg))
    if hit is None:
        return list_models(cfg)
    warm_models(cfg)
    return list(hit[1])


def warm_models(cfg: dict[str, Any]) -> None:
    """Fetch the list in the background unless it is fresh or on its way, so a picker opens without waiting."""
    key = models_key(cfg)
    with _models_lock:
        hit = _models_seen.get(key)
        if not WARM or key in _models_warming or (hit and time.time() - hit[0] < MODELS_FRESH_S):
            return
        _models_warming.add(key)

    def fetch() -> None:
        try:
            list_models(cfg)
        except Exception:  # noqa: BLE001, S110  (no key, no network: the picker says so when it is opened)
            pass
        finally:
            with _models_lock:
                _models_warming.discard(key)

    threading.Thread(target=fetch, name="fhl-models", daemon=True).start()


def _fetch_models(cfg: dict[str, Any]) -> list[str]:
    api_format = str(cfg.get("api_format") or "openai-responses")
    gw = cfg.get("gateway")
    if gw:  # every model the gateway serves, whichever API it takes
        return [
            m["slug"]
            for m in auth.list_models(providers.request_key(str(gw.get("api_key_env") or "")), str(gw["api_base"]))
        ]
    official = str(cfg.get("api_base") or "").rstrip("/") == providers.get(providers.RESPONSES).api_base
    if api_format == "openai-responses" and official and plan_signs(cfg):
        # Not shortened: the server rotates the refresh token before it answers, so a refresh cut off at 5 s leaves a
        # retired token behind and the next refresh signs the person out.
        token = auth.Store().access_token()
        models = fhl_config.refresh_models(token, cfg["api_base"], timeout=5)
        return [m["slug"] for m in models if m.get("visibility", "list") == "list" and m.get("slug")]
    key = None if cfg.get("auth") == "none" else providers.request_key(str(cfg.get("api_key_env") or ""))
    if api_format == "anthropic":
        if not key:
            raise connections.DiscoveryGuidance(
                f"No Anthropic API key: `fhl login anthropic` saves one (or set ${cfg.get('api_key_env')})."
            )
        return [m["slug"] for m in fhl_config.refresh_models(key, cfg["api_base"], api_format, timeout=5)]
    can_list = key or api_format == "openai-chat" or cfg.get("auth") == "none"
    return [m["slug"] for m in auth.list_models(key, cfg["api_base"])] if can_list else []


def discard(d: Path) -> None:
    """Remove a session that was never used, with its call trace."""
    import shutil

    from fhl.runtime import calltrace

    shutil.rmtree(d, ignore_errors=True)
    shutil.rmtree(calltrace.trace_dir(d), ignore_errors=True)


def file_changes(snaps: Snapshots, commit: str, path: str = "") -> tuple[list[tuple[str, str, str, str]], str]:
    """The files that differ between the checkpoint *commit* and now, as (status, path, lines added, lines removed;
    "-" for a binary file), and the unified diff. *path* narrows both to a file or a folder."""
    found = snaps.diff(commit, max_chars=10_000_000, path=path)
    count = lambda f, key: "-" if f["binary"] else str(f[key])
    return [(f["status"], f["path"], count(f, "added"), count(f, "deleted")) for f in found["files"]], found["patch"]


def diff_view(files: list[tuple[str, str, str, str]], text: str, since: str, width: int) -> Any:
    """The answer to /diff: a line of totals, a row per file, then the diff with added and removed lines shaded."""
    count = lambda xs: sum(int(x) for x in xs if x.isdigit())
    head = Text(f"{len(files)} file{'s' * (len(files) != 1)} changed {since} · ", style="dim")
    head.append(f"+{count(f[2] for f in files)}", style="ok")
    head.append(" ")
    head.append(f"−{count(f[3] for f in files)}", style="err")
    grid = Table.grid(padding=(0, 2))
    grid.add_column(no_wrap=True)
    grid.add_column(no_wrap=True, overflow="ellipsis", max_width=max(width - 22, 20))
    grid.add_column(justify="right", style="ok", no_wrap=True)
    grid.add_column(justify="right", style="err", no_wrap=True)
    marks = {"A": ("A", "ok"), "D": ("D", "err")}
    for status, name, added, removed in files:
        mark, colour = marks.get(status, (status, "warn"))
        binary = not added.isdigit()
        grid.add_row(
            Text(mark, style=colour),
            name,
            "binary" if binary else f"+{added}" if added != "0" else "",
            "" if binary or removed == "0" else f"−{removed}",
        )
    body = Text()
    shown = 0
    in_hunk = False
    lines = text.splitlines()
    for line in lines:
        if line.startswith("diff --git "):
            in_hunk = False
            body.append("\n" + line.split(" b/", 1)[-1] + "\n", style="diff.file")
            continue
        if line.startswith("@@"):
            in_hunk = True
        if not in_hunk and line.startswith(
            ("index ", "--- ", "+++ ", "new file mode", "deleted file mode", "old mode", "new mode", "similarity index")
        ):
            continue
        shown += 1
        if shown > DIFF_LINES:
            left = sum(1 for rest in lines if rest[:1] in "+- @") - DIFF_LINES
            body.append(f"… about {max(left, 1)} more lines · /diff PATH shows one file or folder\n", style="dim")
            break
        cut = tui.fit(line.expandtabs(4), max(width, 20))
        if line.startswith("@@"):
            body.append(cut + "\n", style="diff.hunk")
        elif line.startswith(("+", "-")):
            kind = "diff.add" if line[0] == "+" else "diff.del"
            row = Text(cut[0], style=kind + ".sign")
            row.append(cut[1:], style=kind)
            row.pad_right(max(width - row.cell_len, 0))  # the shading runs to the edge, as one block
            row.stylize(kind, len(cut))
            body.append_text(row)
            body.append("\n")
        else:
            body.append(cut + "\n", style="dim" if line.startswith(("\\", "Binary")) else "")
    body.right_crop(1)  # the last line's break, not its shading
    return Group(head, grid, body)


def code_blocks(text: str) -> list[tuple[str, str]]:
    """The fenced code blocks of a reply, as (language, code)."""
    return [
        (m.group(2).strip(), m.group(3).rstrip("\n"))
        for m in re.finditer(r"^ {0,3}(```|~~~)[ \t]*([^\n`]*)\n(.*?)^ {0,3}\1[ \t]*$", text, re.MULTILINE | re.DOTALL)
    ]


def session_rows(found: list[dict[str, Any]], folders: bool = False) -> list[tuple[str, str]]:
    rows = []
    for s in found:
        m = s.get("meta") or {}
        cost = ""
        if m.get("cost_known", True) and float(m.get("cost_usd") or 0) >= 0.01:
            cost = f" · {'≈' if m.get('auth') == 'chatgpt' else ''}${float(m.get('cost_usd') or 0):.2f}"
        calls = f"{s['turns']} call{'s' * (s['turns'] != 1)}"
        title = s["title"] or "(no title)"
        if folders:  # the folder first, and a title short enough to leave it room
            where = short_path(Path(str(s.get("cwd") or "?")))
            where = where if len(where) <= 40 else "…" + where[-39:]  # its end tells folders apart
            rows.append((tui.fit(title, 44), f"{where} · {tui.ago(s['updated'])} · {calls}{cost}"))
        else:
            rows.append((title, f"{tui.ago(s['updated'])} · {calls}{cost}"))
    return rows


class JsonEvents:
    """`fhl run --json`: one JSON object per line on stdout for what the agent does."""

    STREAM: ClassVar[dict[str, str]] = {
        "response.output_text.delta": "text",
        "response.reasoning_summary_text.delta": "reasoning",
    }

    def __init__(self, out: Any) -> None:
        self.out = out

    def emit(self, obj: dict[str, Any]) -> None:
        self.out.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self.out.flush()

    def __call__(self, kind: str, data: dict[str, Any]) -> None:
        if kind == "stream":
            name = self.STREAM.get(data["event"])
            if name:
                self.emit({"type": name, "delta": data["data"].get("delta", "")})
        elif kind == "model_call":
            self.emit({"type": "model_call", "turn": data.get("turn")})
        elif kind == "tool_start":
            self.emit({"type": "tool_start", "name": data["name"], "args": data["args"]})
        elif kind == "tool_end":
            self.emit({"type": "tool_end", "name": data["name"], "result": str(data["result"])})
        elif kind == "transcript_edit":
            self.emit({"type": "context_edit", **{k: v for k, v in data.items()}})
        elif kind in ("retry", "transport_fallback", "compaction_start", "compaction", "compaction_failed"):
            self.emit({"type": kind, **data})

    def close_line(self) -> None:
        pass

    def settle(self, finished: bool = True) -> None:
        pass


JSON_SCHEMA = 1  # of the events `fhl run --json` prints; raised when an event changes its meaning or loses a field


def _session_workdir(session_dir: Path, fallback: Path | None = None) -> Path:
    """The workdir in the session config before Agent.start() loads it, so hooks can run first with the right directory."""
    try:
        saved = json.loads(sessionconfig.path(session_dir).read_text(encoding="utf-8"))
    except OSError, ValueError:
        saved = {}
    return resolve_workdir(saved if isinstance(saved, dict) else {}, fallback)


def run_headless(
    session_dir: Path,
    *,
    console: Console,
    json_out: Any = None,
    message: str | None = None,
    overrides: dict[str, Any] | None = None,
) -> tuple[int, str]:
    """Run a session without the interface. A new one works on its task.md; with *message* an earlier one gets that
    as its next message (*overrides*: the model and effort for this run) and ends when the model replies."""
    agent = Agent(session_dir)
    agent.log_to_stderr = False
    session.sync_bundled_skills()
    # Agent.__init__ starts with a null workdir (the process cwd) until start()/run() reads the session config.
    workdir = _session_workdir(session_dir)
    hooks.attach(agent, session_dir, workdir)
    renderer: Any = (
        JsonEvents(json_out)
        if json_out is not None
        else Renderer(console, workdir=workdir, theme=fhl_config.load_settings().get("theme"))
    )
    agent.observer = renderer
    if json_out is not None:
        renderer.emit(
            {
                "type": "session",
                "schema": JSON_SCHEMA,
                "id": session_dir.name,
                "path": str(session_dir),
                "version": package_version("fhl"),
                "resumed": message is not None,
            }
        )
    tidied: list[bool] = []

    def stopped() -> None:
        # For a message, submit() runs this while it holds the session lock, so the save cannot land in a turn
        # another process started on this session after the lock was let go.
        tidied.append(True)
        renderer.settle(finished=False)
        renderer.close_line()
        agent.interrupted()
        agent.finish("interrupted", "interrupted by the user")

    def startup_error(problem: str, code: str) -> tuple[int, str]:
        console.print(Text(problem))
        if json_out is not None:
            renderer.emit(
                {
                    "type": "result",
                    "status": "error",
                    "summary": problem,
                    "session": str(session_dir),
                    "error_code": code,
                }
            )
        return 2, ""

    @contextlib.contextmanager
    def checkpoint(text: str, at: int):
        snaps = Snapshots(session_dir, workdir)
        label = (export.user_text(text).strip().splitlines() or ["headless task"])[0][:80]
        tools_before = agent.meta["tool_calls"]
        commit = snaps.checkpoint(label)
        try:
            try:
                records = json.loads((session_dir / "messages.json").read_text(encoding="utf-8"))
            except FileNotFoundError, ValueError:
                records = []
            records = records if isinstance(records, list) else []
            records.append({"items": at, "commit": commit, "text": export.user_text(text)[:4000], "time": time.time()})
            fhl_config._atomic_write_json(session_dir / "messages.json", records)
            yield
        finally:
            if commit:
                try:
                    end = snaps.diff(commit, max_chars=0)["to"] if agent.meta["tool_calls"] > tools_before else commit
                    snaps.finish(commit, end)
                except SnapshotError:
                    pass

    agent.headless_checkpoint = checkpoint
    try:
        if message is None:
            rc = agent.run()
            status, summary = str(agent.meta["status"]), agent.meta.get("finish_summary")
        else:
            agent.start()
            session.apply_run_overrides(agent.cfg, overrides or {})
            problem = fhl_config.credentials_problem(agent.cfg)
            if problem:
                return startup_error(problem, "credentials")
            # a skill that is a message is sent as the note it stands for, as the terminal sends it
            trusted = agent.cfg.get("project_instructions", True) is not False
            message = commands.expand(workdir, message, project=trusted, taken=COMMANDS, cfg=agent.cfg) or message
            # leaves the session idle, for the next message
            status, summary = agent.submit(message, on_cancel=stopped, interactive=False)
            rc = 1 if status in ("error", "stopped_usage_limit") else 0
    except SessionBusy as exc:
        return startup_error(str(exc), "session_busy")
    except KeyboardInterrupt:
        if not tidied:
            stopped()
        if json_out is None:
            return 130, ""
        rc, status, summary = 130, "interrupted", agent.meta["finish_summary"]
    else:
        renderer.settle()
        renderer.close_line()
    meta = agent.meta
    if json_out is not None:
        renderer.emit(
            {
                "type": "result",
                "status": status,
                "summary": summary,
                "session": str(session_dir),
                "model": agent.cfg.get("model"),
                "usage": {
                    k: meta.get(k)
                    for k in (
                        "model_calls",
                        "tool_calls",
                        "input_tokens",
                        "cached_tokens",
                        "cache_write_tokens",
                        "output_tokens",
                        "cost_usd",
                    )
                },
            }
        )
        return rc, ""
    renderer.gap("done")
    # one line, which the terminal wraps if it must: rich broke it before "session", leaving a " ·" at the end
    console.print(Text(f"{status_text(agent)} · {status} · session {session_dir}", style="dim"), soft_wrap=True)
    return rc, str(summary or "")
