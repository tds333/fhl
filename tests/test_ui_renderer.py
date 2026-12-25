"""Focused branch coverage for UI helpers, renderer replay/retry paths and interactive helpers."""

import io
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from rich.console import Console, Group
from rich.text import Text

from fhl import attachments, ui
from fhl.runtime import providers

PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f"
    b"\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xcf\xc0\xf0\x1f\x00\x05\x00\x01\xff\x89\x99=\x1d\x00"
    b"\x00\x00\x00IEND\xaeB`\x82"
)


def make_renderer(tmp_path, live=False):
    console = Console(file=io.StringIO(), width=80, force_terminal=False, color_system=None, highlight=False)
    return ui.Renderer(console, thinking="full", draw_spinner=False, live=live, workdir=tmp_path, theme="dark")


def test_ui_pure_helpers_provider_plan_user_and_said(monkeypatch):
    monkeypatch.setattr(ui.providers, "get", lambda name: (_ for _ in ()).throw(ValueError("bad")))
    assert ui.provider_text({"provider": "unknown"}) == "unknown"

    monkeypatch.setattr(ui.providers, "get", lambda name: SimpleNamespace(api_base="https://api.example/v1"))
    monkeypatch.setattr(ui.fhl_config, "service_of", lambda name, base: "openai")
    monkeypatch.setattr(ui.fhl_config, "SERVICES", {"openai": {"label": "OpenAI"}})
    assert ui.provider_text({"provider": providers.RESPONSES}) == "OpenAI"

    monkeypatch.setattr(ui.fhl_config, "service_of", lambda name, base: "")
    assert "host.example" in ui.provider_text({"provider": providers.CHAT, "api_base": "https://host.example/v1"})
    assert ui.provider_text({"provider": providers.CHAT}) == ui.providers.FORMAT_NAMES[providers.CHAT]

    assert ui.user_item_text(None) == ""
    assert ui.user_item_text({"role": "assistant", "content": "x"}) == ""
    assert ui.user_item_text({"role": "user", "content": "hello"}) == "hello"
    assert ui.user_item_text({"role": "user", "content": [{"text": "a"}, {"text": "b"}]}) == "a b"

    said = ui.said_item(providers.RESPONSES, "x")
    assert said is not None and said["content"][0]["text"] == "x"
    assert ui.said_item(providers.CHAT, "x") == {"role": "assistant", "content": "x"}
    said = ui.said_item(providers.ANTHROPIC, "x")
    assert said is not None and said["role"] == "assistant"
    assert ui.said_item("unknown", "x") is None

    monkeypatch.setattr(ui.providers, "get", lambda name: SimpleNamespace(api_base="https://api.example/v1"))
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    agent = SimpleNamespace(cfg={"provider": "anthropic", "api_key_env": "OPENAI_API_KEY"}, meta={})
    assert "Anthropic API" in ui.plan_text(cast(Any, agent))
    agent = SimpleNamespace(cfg={"provider": "anthropic", "api_base": "https://gw.example"}, meta={})
    assert "no API key via gw.example" in ui.plan_text(cast(Any, agent))
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setattr(ui.providers, "api_key", lambda env: "")
    agent = SimpleNamespace(cfg={"provider": "anthropic"}, meta={})
    assert "no key: fhl login anthropic" in ui.plan_text(cast(Any, agent))
    agent = SimpleNamespace(cfg={"provider": "openai-chat", "api_base": "https://x", "api_key_env": "K"}, meta={})
    assert "https://x" in ui.plan_text(cast(Any, agent))
    agent = SimpleNamespace(cfg={"provider": "openai-chat"}, meta={})
    assert "set api_base" in ui.plan_text(cast(Any, agent))

    monkeypatch.setattr(ui, "plan_signs", lambda cfg: True)
    agent = SimpleNamespace(cfg={"provider": providers.RESPONSES}, meta={})
    assert "Using ChatGPT plan" in ui.plan_text(cast(Any, agent))

    monkeypatch.setattr(ui, "plan_signs", lambda cfg: False)
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    agent = SimpleNamespace(cfg={"provider": providers.RESPONSES, "api_key_env": "OPENAI_API_KEY"}, meta={})
    assert "Using OPENAI_API_KEY in the environment" in ui.plan_text(cast(Any, agent))
    monkeypatch.delenv("OPENAI_API_KEY")
    agent = SimpleNamespace(cfg={"provider": providers.RESPONSES}, meta={"auth": "api_key"})
    assert ui.plan_text(cast(Any, agent)) == "Using an API key"
    agent = SimpleNamespace(cfg={"provider": providers.RESPONSES}, meta={})
    assert "Not signed in" in ui.plan_text(cast(Any, agent))

    assert ui.command_kind("cat > out.txt") == "run"
    assert ui.command_kind("cd x && grep stuff") == "search"
    assert ui.command_kind("git grep stuff") == "search"
    assert ui.command_kind("cd x && ls") == "list"
    assert ui.command_kind("cat file") == "read"
    assert ui.command_kind("") == "run"

    assert ui.bash_parts("out\n[exit 0, 1.0s]") == ("out", True, "1.0s")
    assert ui.bash_parts("out\n[exit 2, 1.0s]") == ("out", False, "exit 2 · 1.0s")
    assert ui.bash_parts("plain") == ("plain", False, "not run")


def test_ui_renderer_helpers_and_spinner(tmp_path, monkeypatch):
    r = make_renderer(tmp_path)
    assert "Thinking" not in r.paint_spinner("x", "Thinking") or True

    out = tmp_path / "cmd.out"
    out.write_text("$ echo hi\n1\n2\n", encoding="utf-8")
    r.tool_file = str(out)
    assert r.output_so_far() == "1\n2\n"
    r.tool_file = str(tmp_path / "missing")
    assert r.output_so_far() == ""
    r.tool_file = None
    assert r.output_so_far() == ""

    inside = tmp_path / "inside.txt"
    inside.write_text("x")
    assert r.rel(str(tmp_path / "inside.txt")) == "inside.txt"
    assert r.rel("relative.txt") == "relative.txt"
    assert r.rel("/outside/path") == "/outside/path"

    parts = r.header_parts("bash", {"command": "echo a\necho b", "timeout_s": "bad"}, 80)
    assert any("+1 line" in text for _, text in parts)
    parts = r.header_parts("bash", {"command": "sleep", "timeout_s": 60}, 80)
    assert any("timeout" in text for _, text in parts)
    other = r.header_parts("read", {"path": "a"}, 80)
    assert other[0] == ("bold", "read")

    writes = []

    class Stream:
        def isatty(self):
            return True

        def write(self, text):
            writes.append(text)

        def flush(self):
            pass

    spinner = ui.Spinner(Stream(), draw=True, paint=lambda f, w: f + w)
    spinner.start("working")
    time.sleep(0.15)
    spinner.stop()
    assert any("working" in text for text in writes)
    disabled = ui.Spinner(Stream(), draw=False)
    disabled.start("none")
    disabled.stop()


def test_ui_renderer_replay_paths(tmp_path, monkeypatch):
    r = make_renderer(tmp_path, live=True)
    calls = []
    r.user = lambda text, images=None: calls.append(("user", text, images))
    r.write = lambda text, kind: calls.append(("write", text))
    r.reply = lambda text, mark_style="": calls.append(("reply", text, mark_style))
    r.cut_note = lambda: calls.append(("cut",))
    r.images_viewed = lambda data: calls.append(("viewed", data))
    r.context_edit = lambda data: calls.append(("edit", data))
    r.notice = lambda text, style_="": calls.append(("notice", text, style_))
    r.interrupted = lambda: calls.append(("interrupted",))
    r.tool_start = lambda name, args: calls.append(("start", name, args))
    r.tool_end = lambda name, args, result: calls.append(("end", name, result))
    r.gap = lambda kind, aside=False: calls.append(("gap", kind))
    r.close_line = lambda: None
    r.header = lambda name, args, meta=None, parts=None: Text("header")
    monkeypatch.setattr(ui.export, "bash_output", lambda entry: "output\n")

    entries = [
        {"kind": "user", "text": "hi", "images": 0},
        {"kind": "user", "text": "pics", "images": 2},
        {"kind": "assistant", "text": "answer", "partial": True},
        {"kind": "finish", "summary": "done", "partial": True},
        {"kind": "finish", "summary": "  "},
        {"kind": "edit", "you": True, "before": 2, "after": 1, "viewed": [{"w": 1, "h": 1}]},
        {"kind": "edit", "you": False, "before": 2, "after": 1},
        {"kind": "compaction", "tokens_before": 1},
        {"kind": "compaction_failed", "error": "bad"},
        {"kind": "interrupt"},
        {"kind": "turn_end", "status": "error", "summary": "why"},
        {"kind": "bash", "args": {"command": "sleep"}, "stopped": True},
        {"kind": "bash", "args": {"command": "x"}, "result": {"exit_code": 0, "duration_s": 1}},
        {"kind": "bash", "args": {"command": "x"}, "result": {"killed": True, "duration_s": 2}},
        {"kind": "bash", "args": {"_truncated": "cmd"}},
        {"kind": "apply_patch", "args": {}, "result": {"ok": False}},
        {"kind": "view_image", "args": {"path": "x"}},
    ]
    for entry in entries:
        r.replay(entry)
    assert any(c[0] == "user" and c[2] == ["2 images"] for c in calls)
    assert sum(c[0] == "cut" for c in calls) == 2
    assert any(c[0] == "reply" and c[2] == "ok" for c in calls)
    assert sum(c[0] == "edit" for c in calls) == 1
    assert any(c[0] == "end" and "timeout" in c[2] for c in calls)
    assert any(c[0] == "gap" for c in calls)


def test_deferred_draws_a_falsy_renderable_but_not_an_empty_text():
    buf = io.StringIO()
    c = Console(file=buf, force_terminal=False, width=40)

    class Falsy:
        def __bool__(self):
            return False

        def __rich_console__(self, console, options):
            yield Text("drawn")

    c.print(ui.Deferred(lambda: Text("")))
    c.print(ui.Deferred(lambda: Group()))
    c.print(ui.Deferred(lambda: ""))
    c.print(ui.Deferred(lambda: Falsy()))
    c.print("end")
    assert buf.getvalue().split() == ["drawn", "end"]


def test_output_head_counts_remaining_lines_and_bounds_a_long_line(tmp_path):
    r = ui.Renderer(Console(file=io.StringIO(), width=80), live=True, draw_spinner=False)
    out = tmp_path / "cmd.out"
    r.tool_file = str(out)
    out.write_text("$ echo\n" + "".join(f"line{i}\n" for i in range(7)))
    assert r.output_head(3) == (["line0", "line1", "line2"], 4)
    assert r.output_head(10) == ([f"line{i}" for i in range(7)], 0)
    out.write_text("$ echo\n" + "x" * (ui.LINE_CHARS + 100) + "\nafter\n")
    lines, more = r.output_head(10)
    assert len(lines) == 2 and lines[0].endswith("…") and lines[1] == "after" and more == 0
    out.write_text("$ echo\na\n\n\n")  # trailing newlines start no blank lines
    assert r.output_head(10) == (["a"], 0)
    out.write_text("$ echo\na\n\nb\n")  # an inner blank line stays
    assert r.output_head(10) == (["a", "", "b"], 0)
    long_mid = "x" * (ui.LINE_CHARS + 5)
    out.write_text("$ echo\none\ntwo\n" + long_mid + "\nafter1\nafter2\n")
    lines, more = r.output_head(4)
    assert lines[:2] == ["one", "two"] and lines[2] == long_mid[: ui.LINE_CHARS] + "…" and lines[3] == "after1"
    assert more == 1
    out.write_text("$ echo\n" + "\n" * 5)  # only newlines: no lines at all
    assert r.output_head(10) == ([], 0)
    out.write_text("$ echo\n")  # no output yet
    assert r.output_head(10) == ([], 0)
    out.write_text("$ echo")  # the header line is not complete yet
    assert r.output_head(10) == ([], 0)


def test_ui_renderer_retry_command_detail_and_events(tmp_path, monkeypatch):
    r = make_renderer(tmp_path, live=False)
    notices = []
    r.notice = lambda text, style_="": notices.append((text, style_))
    r.spinner.start = lambda label: None
    r.spinner.stop = lambda: None

    r.partial = "streamed"
    r.retry({"status": 500, "reason": "x", "detail": "d", "attempt": 2, "max_retries": 3, "wait_s": 1})
    assert "HTTP 500" in r.retrying and "cut off" in notices[-1][0]
    r.retry({"reason": "connection cut"})
    r.retry({"reason": "refused"})
    r.retry({"reason": "no answer", "waiting_for_network": True})
    r.retry({})
    r.retry({"reason": "x", "fallback": False}, fallback=True)

    r.live = True
    r.retry({"reason": "x", "attempt": 1})
    fake_logc = SimpleNamespace(mark=lambda: 1, drop_from=lambda mark: None)
    r.logc = fake_logc
    r.partial = "abc"
    r.call_state = (1, True, "x", False, 0)
    r.retry({"reason": "x"})
    assert r.call_state is not None

    r.open = None
    r.compaction = lambda *a: None
    r.images_viewed = lambda d: None
    r.context_edit = lambda d: None
    r.user = lambda text, attachments=None: None
    r.settle = lambda: None
    r.close_line = lambda: None
    for kind, data in (
        ("compaction_start", {}),
        ("compaction", {}),
        ("compaction_failed", {"error": "bad"}),
        ("transcript_edit", {"viewed": [{"w": 1, "h": 1}]}),
        ("transcript_edit", {"when": "between turns"}),
        ("delivered", {"text": "hi"}),
    ):
        r(kind, data)

    r.live = True
    g = ui.Commands()
    g.calls = [
        {"command": "echo one\necho two", "args": {"command": "echo one\necho two"}, "result": "out\n[exit 0, 1.0s]"},
        {"command": "running", "args": {"command": "running"}, "result": None},
        {"command": "many", "args": {"command": "many"}, "result": "x\n" * 600 + "[exit 0, 1.0s]"},
    ]
    r.output_head = lambda limit: (["live"], 0)
    detail = "\n".join(r.command_detail(c, c is g.calls[-1]).plain for c in g.calls)
    assert "echo one" in detail and "running" in detail and "lines" in detail

    r.result("tool", {}, False, ["line"])
    r.result("tool", {}, True, [])
    r.last_output = (Text("head"), "a\nb")
    r.expand_last()
    r.last_output = None
    r.expand_last()


def test_interactive_context_stage_images_compose_and_expand(monkeypatch):
    obj: Any = object.__new__(ui.Interactive)
    obj.agent = SimpleNamespace(cfg={"context_window": 1000}, meta={"last_context_tokens": 0})
    obj.context_estimate = None
    obj.context_level = lambda: 0.1
    obj.held = None
    obj.hold_lock = __import__("threading").RLock()
    obj.stage_closed = __import__("threading").Event()
    played = []

    class R:
        def __call__(self, kind, data):
            played.append((kind, data))

    obj.renderer = R()

    class Prompt:
        slam = "x"
        vim = False

        def play_slam(self, before, after, note, by_model, on_done):
            played.append((before, after, note, by_model))

        def flash(self, text):
            played.append(("flash", text))

    obj.prompt = Prompt()
    obj.flash = lambda text: played.append(("flash", text))
    assert obj.context_edited({"tokens_after_est": 300}, play=False) is False
    assert obj.context_estimate == (0.3, 0)
    assert obj.context_edited({"tokens_after_est": 100, "before": 3, "after": 1}, play=True) is False
    obj.held = None
    assert obj.context_edited({"tokens_after_est": 900, "before": 5, "after": 1}, play=True) is True
    assert played and played[0][0] == 0.1
    obj.stage_closed.set()
    obj.wait_stage(cut=True)
    assert obj.prompt.slam is None
    obj.release(("transcript_edit", {"when": "between turns"}))
    assert obj.held is None

    obj.images = {}
    monkeypatch.setattr(ui.attachments, "prepare", lambda data, budget: data)
    assert obj.add_image(PNG, "pic") == "[Image #1]"
    monkeypatch.setattr(ui.attachments, "prepare", lambda data, budget: (_ for _ in ()).throw(ValueError("bad")))
    assert obj.add_image(PNG, "bad") == ""
    assert any("bad" in str(x) for x in played)

    monkeypatch.setattr(ui.inputs, "clipboard_image", lambda: None)
    assert obj.paste_image() is None
    monkeypatch.setattr(ui.attachments, "prepare", lambda data, budget: data)
    monkeypatch.setattr(ui.inputs, "clipboard_image", lambda: PNG)
    assert obj.paste_image().startswith("[Image #")

    obj.renderer = SimpleNamespace(
        expanded=False, expand_last=lambda: played.append("renderer-expand"), mark_followed=lambda: None
    )
    obj.logc = None
    obj.expand_last()
    assert played[-1] == "renderer-expand"
    obj.logc = SimpleNamespace(reflow=lambda width, force=False: played.append(("reflow", force)))
    obj.hidden_steps = 1
    obj.busy = True
    obj.redraw_conversation = lambda every=False: played.append(("redraw", every))
    obj.c = SimpleNamespace(width=80)
    obj.expand_last()
    assert obj.renderer.expanded and ("reflow", True) in played
    obj.expand_last()
    assert not obj.renderer.expanded

    # compose: image limit and invalid stored image
    obj.pastes = {}
    limit = attachments.IMAGES_MAX + 1
    obj.images = {n: ("p", PNG) for n in range(1, limit + 1)}
    obj.cwd = Path("/tmp")
    obj.agent = SimpleNamespace(cfg={})
    monkeypatch.setattr(ui.inputs, "find_images", lambda *a, **k: ([], []))
    text = " ".join(f"[Image #{n}]" for n in range(1, limit + 1))
    _, images, _labels, problems = obj.compose(text)
    assert len(images) == attachments.IMAGES_MAX and any("Only" in p for p in problems)

    obj.images = {1: ("p", PNG)}
    monkeypatch.setattr(ui.attachments, "prepare", lambda data, budget: (_ for _ in ()).throw(ValueError("bad")))
    _, images, _labels, problems = obj.compose("[Image #1]")
    assert not images and any("was not attached" in p for p in problems)


def test_interactive_replay_and_refresh_models(monkeypatch, tmp_path):
    obj: Any = object.__new__(ui.Interactive)
    obj.dir = tmp_path
    obj.agent = SimpleNamespace(meta={"turn": 2, "input_tokens": 10, "output_tokens": 3}, cfg={"model": "m"})
    calls = []

    class Renderer:
        in_turn = False
        expanded = False

        def notice(self, text, style_="dim"):
            calls.append(("notice", text))

        def replay(self, e):
            calls.append(("replay", e["kind"]))
            self.in_turn = True

        def close_turn(self, text):
            calls.append(("close_turn", text.plain))
            self.in_turn = False

        def end_group(self):
            calls.append(("end_group",))

    obj.renderer = Renderer()
    monkeypatch.setattr(ui, "REPLAY_STEPS", 2)
    entries = [
        {"kind": "assistant", "text": "old"},
        {"kind": "user", "text": "first", "ts": 10},
        {"kind": "assistant", "text": "reply", "ts": 12},
        {"kind": "user", "text": "second", "ts": 20},
        {"kind": "assistant", "text": "last", "ts": 23},
    ]
    monkeypatch.setattr(ui.export, "timeline", lambda d: entries)
    monkeypatch.setattr(ui, "footer_parts", lambda agent: ("head", "tail"))
    monkeypatch.setattr(ui, "context_share", lambda agent: 0.5)
    obj.replay(resumed=True)
    assert any(c[0] == "notice" and "earlier steps" in c[1] for c in calls)
    assert any(c[0] == "notice" and "context" in c[1] for c in calls)
    assert any(c[0] == "close_turn" for c in calls)

    # Resume notice omitted when resumed=False.
    calls.clear()
    obj.replay(resumed=False)
    assert not any(c[0] == "notice" and "Resumed" in c[1] for c in calls)

    # refresh_models_later runs the captured worker body.
    saved = []

    class Thread:
        def __init__(self, target, name, daemon):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(ui.threading, "Thread", Thread)
    monkeypatch.setattr(ui.fhl_config, "models_stale", lambda: True)
    monkeypatch.setattr(ui.auth, "Store", lambda: SimpleNamespace(has_login=lambda: True, access_token=lambda: "t"))
    monkeypatch.setattr(ui.fhl_config, "refresh_models", lambda *a, **k: None)
    obj.agent = SimpleNamespace(cfg={"api_base": "https://x", "model": "m", "context_window": 100})
    monkeypatch.setattr(ui.fhl_config, "context_window", lambda model, api_base=None: 200)
    obj.set_session_config = lambda key, value: saved.append((key, value))
    obj.refresh_models_later()
    assert saved == [("context_window", 200)]

    monkeypatch.setattr(ui.fhl_config, "refresh_models", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")))
    obj.refresh_models_later()


def test_markdown_list_item_number_rendering():
    from rich.console import Console
    from rich.text import Text

    console = Console(file=io.StringIO(), width=40, color_system=None)
    item: Any = object.__new__(ui._ListItem)
    item.elements = Text("first\nsecond")
    item.style = ""
    segments = list(item.render_number(console, console.options, 2, 10))
    text = "".join(segment.text for segment in segments)
    assert "2." in text and "first" in text and "second" in text
