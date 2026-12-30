"""Focused branch coverage for small self-contained helpers across several modules."""

import json
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from fhl import commands, config, export, meter, session, style
from fhl.runtime import auth, providers

PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f"
    b"\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xcf\xc0\xf0\x1f\x00\x05\x00\x01\xff\x89\x99=\x1d\x00"
    b"\x00\x00\x00IEND\xaeB`\x82"
)


# ---- style ---------------------------------------------------------------------------------------------------------- #


def test_detect_and_background_reply(monkeypatch):
    assert style.background_theme("rgb:ffff/ffff/ffff") == "light"
    monkeypatch.setattr(style, "terminal_background", "light")
    assert style.detect("auto") == "light"

    monkeypatch.setattr(style, "terminal_background", None)
    monkeypatch.setenv("COLORFGBG", "0;15")
    assert style.detect() == "light"
    monkeypatch.setenv("COLORFGBG", "0;0")
    assert style.detect() == "dark"
    monkeypatch.setenv("COLORFGBG", "not-a-number")
    assert style.detect() == "dark"
    assert style.detect("dark") == "dark"


def test_commands_expand_empty_and_prose_code(tmp_path, monkeypatch):
    assert commands.expand(None, "") is None
    assert commands.expand(None, "plain words") is None
    session.sync_bundled_skills()
    assert commands.expand(tmp_path, "/init") is not None

    skill = {
        "name": "demo",
        "description": "Demo skill",
        "path": "/skills/demo/SKILL.md",
        "user_invocable": True,
        "model_invocation": True,
    }
    monkeypatch.setattr(commands.session, "skills", lambda cwd, project, cfg=None: [skill])
    expanded = commands.expand(tmp_path, "/demo do it", taken=["init", "review"])
    assert expanded is not None
    assert "Use the `demo` skill" in expanded and "do it" in expanded
    assert "demo" in commands.available(tmp_path, taken=["init", "review"])[0]["name"]

    assert commands.prose("plain") == "plain"
    assert "code" not in commands.prose("a `code` b")
    assert "ticks" not in commands.prose("unclosed `ticks")
    fenced = commands.prose("before\n```py\nprint(1)\n```\nafter")
    assert "print" not in fenced and fenced.startswith("before") and fenced.endswith("after")
    assert commands.prose("~~~\ncode\n~~~") == "\n\n"


# ---- hooks ---------------------------------------------------------------------------------------------------------- #


# ---- meter ---------------------------------------------------------------------------------------------------------- #


def test_meter_helpers_bar_block_and_stage():
    palette = style.PALETTES["dark"]
    assert meter._hex(0.5, 10.0, 0.0) is None
    assert meter.tint("#777777", "#ff0000", 1.0, lift=0.2).startswith("#")

    plain = meter.bar(50, 10, palette)
    assert len(plain) == 10
    trailing = meter.bar(50, 10, palette, heat=0.5, head=0.6, trail=3.0, glint=0.9)
    assert len(trailing) == 10
    after = meter.bar(20, 10, palette, afterglow=1.0, freed=4.0)
    assert len(after) == 10
    edge = meter.bar(99.9, 10, palette, head=0.5)
    assert len(edge) == 10

    for pct in (0.1, 50, 100):
        block = meter.bar(
            pct, 10, palette, heat=0.4, head=0.5, trail=2.0, glint=0.6, afterglow=1.0, freed=4.0, kind="block"
        )
        assert len(block) == 10

    start = time.monotonic() - 100
    slam = meter.Slam(0.1, 0.5, note="saved", start=start)
    for frame in (0.0, meter.TRAVEL, meter.TRAVEL + meter.WAIT + meter.HIT + 1, meter.TOTAL):
        now = start + frame / meter.FPS
        rows = meter.stage(slam, 80, palette, (70, 24), now=now)
        assert len(rows) == meter.STAGE_ROWS
    hit_rows = meter.stage(
        slam, 80, palette, (70, 24), now=start + (meter.TRAVEL + meter.WAIT + meter.HIT + 2) / meter.FPS
    )
    assert len(hit_rows) == meter.STAGE_ROWS


# ---- export --------------------------------------------------------------------------------------------------------- #


def test_export_args_known_calls_timeline_bash_img_and_diff(tmp_path):
    assert export._args("not json") == {"_truncated": "not json"}

    d = tmp_path / "session"
    d.mkdir()
    long_text = "x" * (export.OLD_TEXT_CUT + 5)
    (d / "transcript.json").write_text(
        json.dumps(
            {
                "items": [
                    {"role": "assistant", "content": [{"text": long_text}]},
                    {"arguments": "not json"},
                    {"arguments": json.dumps({"a": 1})},
                ]
            }
        ),
        encoding="utf-8",
    )
    known = export._known_calls(d)
    assert known["text:" + long_text[: export.OLD_TEXT_CUT]] == long_text
    assert json.dumps({"a": 1}) in known
    (d / "transcript.json").unlink()
    assert export._known_calls(d) == {}

    events = [
        {"kind": "assistant", "text": "x" * export.OLD_TEXT_CUT},
        {"kind": "tool_call", "tool": "bash", "args": "{}"},
        {"kind": "tool_call", "tool": "other", "args": "{}"},
        {"kind": "changes", "files": ["a.py"]},
        {"kind": "refusal", "details": "no"},
        {"kind": "turn_end", "status": "done", "summary": "ok"},
    ]
    timeline = list(export._timeline(d, events))
    assert any(e["kind"] == "finish" for e in timeline) is False
    assert any(e["kind"] == "changes" for e in timeline)
    assert any(e["kind"] == "refusal" for e in timeline)
    assert any(e["kind"] == "turn_end" for e in timeline)
    assert timeline[-1]["kind"] == "other"

    assert export.bash_output({"args": {"command": "x"}, "result": {"output": "/missing/file"}}) == ""
    out_file = tmp_path / "out.txt"
    out_file.write_text("$ echo hi\nhi\n", encoding="utf-8")
    assert export.bash_output({"args": {"command": "echo hi"}, "result": {"output": str(out_file)}}) == "hi\n"

    assert export._img(tmp_path / "missing.png") == ""
    text_file = tmp_path / "not.png"
    text_file.write_text("not an image", encoding="utf-8")
    assert export._img(text_file) == ""
    big = tmp_path / "big.png"
    big.write_bytes(PNG + b"0" * 8_000_001)
    assert export._img(big) == ""

    diff = export._diff("*** Begin Patch\n@@ -1 +1 @@\n-old\n+new\n*** End Patch")
    assert "old" in diff and "new" in diff and 'class="a"' in diff and 'class="d"' in diff


def test_export_markdown_reads_a_legacy_config_json(tmp_path):
    d = tmp_path / "legacy"
    d.mkdir()
    (d / "session.json").write_text(
        json.dumps({"id": d.name, "cwd": str(tmp_path), "created": "2026-01-01T00:00:00"}), encoding="utf-8"
    )
    (d / "config.json").write_text(json.dumps({"api_format": "openai-chat", "model": "legacy-model"}), encoding="utf-8")
    assert "openai-chat legacy-model" in session.export_markdown(d)


def test_export_html_and_markdown_full(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    d = tmp_path / "session"
    (d / ".state").mkdir(parents=True)
    (d / "log").mkdir()
    (d / "session.json").write_text(
        json.dumps({"id": d.name, "cwd": str(work), "created": "2026-01-01T00:00:00", "title": "Demo"}),
        encoding="utf-8",
    )
    (d / "session_config.json").write_text("not json", encoding="utf-8")
    (d / ".state" / "meta.json").write_text(
        json.dumps(
            {
                "model_calls": 2,
                "tool_calls": 3,
                "input_tokens": 100,
                "cached_tokens": 50,
                "output_tokens": 20,
                "cost_usd": 0.5,
                "cost_known": True,
                "auth": "chatgpt",
                "transcript_edits": 1,
            }
        ),
        encoding="utf-8",
    )
    image = work / "pic.png"
    image.write_bytes(PNG)
    output = work / "bash.out"
    output.write_text("$ seq\n" + "\n".join(str(n) for n in range(export.MAX_OUTPUT_LINES + 20)), encoding="utf-8")
    patch = "*** Begin Patch\n*** Update File: a.py\n@@\n-old\n+new\n*** End Patch"
    events = [
        {"kind": "user", "text": "<context>x</context>hello", "images": 1, "ts": 1},
        {"kind": "user", "text": "queued", "images": 0, "queued": True, "ts": 2},
        {"kind": "user", "text": "shared", "context_only": True},
        {"kind": "assistant", "text": "**reply**"},
        {"kind": "tool_call", "tool": "bash", "args": json.dumps({"command": "seq"})},
        {"kind": "tool_result", "tool": "bash", "exit_code": 0, "output": str(output), "duration_s": 1.0},
        {"kind": "tool_call", "tool": "apply_patch", "args": json.dumps({"patch": patch})},
        {"kind": "tool_result", "tool": "apply_patch", "ok": False, "error": "bad"},
        {"kind": "tool_call", "tool": "view_image", "args": json.dumps({"path": str(image)})},
        {"kind": "tool_result", "tool": "view_image", "ok": True, "path": str(image)},
        {"kind": "tool_call", "tool": "finish", "args": json.dumps({"summary": "all done"})},
        {"kind": "transcript_edit", "viewed": [{"w": 1, "h": 2}]},
        {"kind": "transcript_edit", "when": "between turns", "items_before": 4, "items_after": 2},
        {"kind": "compaction", "tokens_before": 100, "estimated_tokens_after": 50},
        {"kind": "interrupt"},
        {"kind": "refusal", "details": "no"},
    ]
    journal = d / "log" / "journal.jsonl"
    journal.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

    html = export.export_html(d)
    assert "<html" in html and "Demo" in html and "Interrupted" in html and "declined" in html
    assert "pic.png" in html and "data:image/png;base64," in html
    assert "lines" in html and "+1" in html and "all done" in html

    markdown = session.export_markdown(d, max_output_lines=10)
    assert "# Demo" in markdown and "## You" in markdown and "## Model" in markdown
    assert "``` console" not in markdown  # fenced with four backticks
    assert "… " in markdown and "lines …" in markdown
    assert "Viewed" not in markdown or "viewed" in markdown
    assert "Finished" in markdown and "interrupted" in markdown


def test_export_html_handles_missing_and_relative_paths(tmp_path, monkeypatch):
    d = tmp_path / "empty"
    d.mkdir()
    html = export.export_html(d)
    assert "<html" in html
    assert export._img(Path("/does-not-exist")) == ""
    monkeypatch.setattr(export, "timeline", lambda path, **kwargs: [{"kind": "shared", "text": "shared"}])
    assert "shared output" in export.export_html(d)


# ---- session -------------------------------------------------------------------------------------------------------- #


def test_missing_session_lists(tmp_path, monkeypatch):
    monkeypatch.setattr(session, "sessions_dir", lambda: tmp_path / "missing")
    assert session.all_sessions() == []
    assert session.for_cwd(tmp_path) == []


def test_fork_copies_a_legacy_config_to_the_new_name(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    src = session.create(work, interactive=True)
    cfg = json.loads((src / "session_config.json").read_text())
    cfg["model"] = "legacy-model"
    cfg.pop("api_format", None)
    cfg["provider"] = "anthropic"
    (src / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    (src / "session_config.json").unlink()

    branch = session.fork(src)
    assert json.loads((branch / "session_config.json").read_text())["model"] == "legacy-model"
    assert json.loads((branch / "session_config.json").read_text())["api_format"] == "anthropic"
    assert not (branch / "config.json").exists()


def test_fork_without_a_source_config_keeps_the_new_defaults(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    src = session.create(work, interactive=True)
    (src / "session_config.json").unlink()

    branch = session.fork(src)
    assert (branch / "session_config.json").is_file()


def test_session_fork_rewind_and_lock_and_trash(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    src = session.create(work, interactive=True)
    session.set_title(src, "Branch me")
    (src / "messages.json").unlink(missing_ok=True)
    (src / "log").mkdir()
    (src / "log" / "journal.jsonl").write_text(
        json.dumps({"ts": 1, "kind": "user", "text": "hi"}) + "\n", encoding="utf-8"
    )
    branch = session.fork(src, rewind_users=1)
    assert "rewind" in (branch / "log" / "journal.jsonl").read_text()
    assert session.info(branch)["title"].endswith("(branch)")

    monkeypatch.setattr(session, "fcntl", None)
    with session._file_lock(src, "x"):
        pass

    target = session.auth.data_home() / "trash" / src.name
    target.mkdir(parents=True)
    moved = session._move_to_trash(src)
    assert moved != target and moved.exists()


def test_session_titles_front_matter_skills_context_and_own_command(tmp_path, monkeypatch):
    assert session.front_matter("no front matter") == {}
    assert (
        session.front_matter("---\n# comment\nbad line\nname: demo\n  continued\ndescription: >\n  long text\n---\n")[
            "description"
        ]
        == "long text"
    )
    assert session._front_matter_bool("maybe", default=True) is True
    assert session._front_matter_bool("no", default=True) is False

    work = tmp_path / "work"
    work.mkdir()
    titled = session.create(work, interactive=True)
    session.set_title(titled, "Already named")
    assert session.auto_title(titled) is None
    untitled = session.create(work, interactive=True)
    assert session.auto_title(untitled) is None  # no user message yet

    (untitled / "log").mkdir()
    (untitled / "log" / "journal.jsonl").write_text(
        json.dumps({"kind": "user", "text": "hello"}) + "\n", encoding="utf-8"
    )
    import fhl.runtime.agent as agent_module

    class FailAgent:
        def __init__(self, h):
            self.log_to_stderr = True

        def start(self):
            raise RuntimeError("offline")

    monkeypatch.setattr(agent_module, "Agent", FailAgent)
    assert session.auto_title(untitled) is None

    shared = Path.home() / ".agents" / "AGENTS.md"
    shared.parent.mkdir(parents=True)
    shared.write_text("person rules", encoding="utf-8")
    block = session.context_block(work, max_chars=5, project=False, mcp_names=["files"])
    assert "truncated" in block and "person rules"[:5] in block and "- files" in block

    monkeypatch.setattr(session.fhl_config, "load_settings", lambda: {"instruction_fallbacks": "not a list"})
    assert session.project_files(work) == []

    skills = work / ".agents" / "skills" / "broken"
    skills.mkdir(parents=True)
    (skills / "SKILL.md").write_text("---\nname: broken\ndescription: x\n---\n", encoding="utf-8")
    original = Path.read_text

    def unreadable(self, *args, **kwargs):
        if self.name == "SKILL.md":
            raise OSError("denied")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", unreadable)
    assert session.skills(work) == []

    import shlex
    import shutil

    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert session.own_command() == shlex.quote(sys.executable)


# ---- config --------------------------------------------------------------------------------------------------------- #


def test_config_read_settings_errors_and_model_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "config_home", lambda: tmp_path)
    monkeypatch.setattr(config, "settings_path", lambda: tmp_path / "config.json")
    (tmp_path / "config.json").write_bytes(b"\xff\xfe")
    with pytest.raises(config.SettingsError):
        config.read_settings()
    (tmp_path / "config.json").write_text(json.dumps({"compaction": {"enabled": "nope"}}), encoding="utf-8")
    with pytest.raises(config.SettingsError):
        config.read_settings()

    monkeypatch.setattr(config, "context_window", lambda model, api_base=None: 1000)
    monkeypatch.setattr(config, "model_efforts", lambda cfg, model: ["low", "high"])
    changed = config.model_changes({"model_options": {"m": {"max_output_tokens": None}}, "model_defaults": {}}, "m")
    assert changed["context_window"] == 1000
    assert changed["max_output_tokens"] is None


def test_config_save_session_setting_guards(monkeypatch):
    written = []
    monkeypatch.setattr(config, "_settings_lock", lambda: contextmanager(lambda: (yield))())
    monkeypatch.setattr(config, "read_settings", lambda: {"active_connection": "a", "gateway": None})
    monkeypatch.setattr(config, "sync_connection", lambda data: None)
    monkeypatch.setattr(config, "write_settings", lambda data: written.append(data))
    config.save_session_setting({"connection_id": "other"}, "model", "m")
    assert written == []

    monkeypatch.setattr(config, "read_settings", lambda: {"gateway": {"api_base": "https://x"}})
    config.save_session_setting({"gateway": {"api_base": "https://y"}}, "model", "m")
    assert written == []

    from fhl import connections

    monkeypatch.setattr(config, "read_settings", lambda: {"gateway": None})
    monkeypatch.setattr(connections, "identity", lambda cfg: cfg.get("connection_id"))
    config.save_session_setting({"gateway": None, "connection_id": "different"}, "model", "m")
    assert written == []

    config.save_session_setting({"gateway": None}, "model", "m")
    assert written[-1]["model"] == "m"


def test_config_credentials_problem_messages(monkeypatch):
    monkeypatch.setattr(config.providers, "api_key", lambda env: "")
    monkeypatch.setattr(config.auth.Store, "has_login", lambda self: False)
    monkeypatch.setattr(config.providers, "api_key_env", lambda cfg, prov: "ANTHROPIC_API_KEY")
    monkeypatch.setattr(config, "service_of", lambda name, base: "")
    monkeypatch.setattr(config.providers, "get", lambda name: SimpleNamespace(api_base="https://api.anthropic.com"))
    monkeypatch.setattr(config.providers, "CHAT", providers.CHAT)
    monkeypatch.setattr(config.providers, "RESPONSES", providers.RESPONSES)
    monkeypatch.setattr(config.providers, "ANTHROPIC", providers.ANTHROPIC)
    assert "Anthropic API key" in (config.credentials_problem({"api_format": providers.ANTHROPIC}) or "")
    assert "Not signed in with ChatGPT" in (
        config.credentials_problem({"api_format": providers.RESPONSES, "auth": "chatgpt"}) or ""
    )
    assert "Not signed in." in (config.credentials_problem({"api_format": providers.RESPONSES, "auth": "auto"}) or "")
    assert config.credentials_problem({"api_format": providers.CHAT}) is None


def test_config_refresh_models_and_catalog_branches(tmp_path, monkeypatch):
    monkeypatch.setattr(config.auth, "cache_home", lambda: tmp_path)
    monkeypatch.setattr(config, "models_cache", dict)
    monkeypatch.setattr(config.modelmetadata, "service_key", lambda base: "svc")

    monkeypatch.setattr(
        config.anthropic,
        "list_models",
        lambda token, base, timeout=60: [
            {"slug": "m1", "display_name": "M1", "context_window": 1000, "visibility": "list"}
        ],
    )
    models = config.refresh_models("token", "https://api.anthropic.com", api_format=providers.ANTHROPIC)
    assert models[0]["slug"] == "m1"
    assert (tmp_path / "models.json").exists()

    seen_tokens = []
    monkeypatch.setattr(config.providers, "api_key", lambda env: "env-key" if env == "ANTHROPIC_API_KEY" else None)
    monkeypatch.setattr(
        config.anthropic,
        "list_models",
        lambda token, base, timeout=60: seen_tokens.append(token) or [],
    )
    assert config.refresh_models(None, "https://api.anthropic.com", api_format=providers.ANTHROPIC) == []
    assert seen_tokens == ["env-key"]

    monkeypatch.setattr(config.auth, "get_json", lambda url, token, timeout=60: {"data": [{"id": None}]})
    assert config.refresh_models("token", "https://example.com") == [
        {"slug": None, "display_name": None, "context_window": None}
    ]

    monkeypatch.setattr(config, "load_settings", lambda: {"model_catalog_url": ""})
    assert config.sync_catalog() == 0
    monkeypatch.setattr(config.auth, "get_json", lambda url, timeout=15: [])
    assert config.sync_catalog("https://catalog") == 0

    monkeypatch.setattr(config.modelmetadata, "build_services", lambda raw: {})
    monkeypatch.setattr(config.modelmetadata, "build_efforts", lambda raw: {})
    calls = iter(["", "svc"])

    def service_key(value, fallback=None):
        try:
            return next(calls)
        except StopIteration:
            return "svc"

    monkeypatch.setattr(config.modelmetadata, "service_key", service_key)
    monkeypatch.setattr(
        config.auth,
        "get_json",
        lambda url, timeout=15: {
            "bad": 3,
            "nomodels": {"models": []},
            "skip": {"models": {"m": {"name": "M"}}},
        },
    )
    assert config.sync_catalog("https://catalog") == 0

    monkeypatch.setattr(
        config.auth,
        "get_json",
        lambda url, timeout=15: {
            "valid": {
                "api": "https://svc",
                "models": {
                    "bad": [],
                    "empty": {},
                    "m": {"name": "Model", "cost": {"input": 1, "output": 2}},
                    "ns": {"cost": {"input": 1, "output": 2}},
                },
            }
        },
    )
    monkeypatch.setattr(config.modelmetadata, "service_key", lambda api, fallback="": "svc")
    assert config.sync_catalog("https://catalog") >= 1


def test_config_model_changes_with_explicit_window_and_invalid_services(monkeypatch):
    monkeypatch.setattr(config, "context_window", lambda model, api_base=None: 1000)
    monkeypatch.setattr(config, "model_efforts", lambda cfg, model: [])
    changed = config.model_changes(
        {"model_options": {"m": {"context_window": 2000}}, "model_defaults": {}},
        "m",
    )
    assert changed["context_window"] == 2000

    layers = config._service_layers({"services": {"bad": 3, "good": {"models": {"m": {"context_window": 10}}}}})
    assert layers[0] == {"good": {"m": {"context_window": 10}}}

    monkeypatch.setattr(config, "context_window", lambda *a, **k: None)
    assert config.model_metadata("zzz-unknown", cache={"schema": config.CACHE_SCHEMA}) == {}


def test_config_settings_lock_without_fcntl(monkeypatch):
    monkeypatch.setattr(config, "fcntl", None)
    with config._settings_lock():
        pass


def test_export_journal_timeline_and_store_image_edges(tmp_path, monkeypatch):
    d = tmp_path / "session"
    (d / "log").mkdir(parents=True)
    (d / "log" / "journal.jsonl").write_text('{"kind": "user", "text": "hi"}\nnot json\n', encoding="utf-8")
    assert list(export.journal(d)) == [{"kind": "user", "text": "hi"}]

    raw = '{"command": "line\nbreak"}'
    assert export._args(raw) == {"_truncated": raw}

    (d / "transcript.json").write_text(
        json.dumps(
            {
                "items": [
                    {"role": "assistant", "content": [{"text": "short"}]},
                    {"arguments": "123"},
                ]
            }
        ),
        encoding="utf-8",
    )
    assert export._known_calls(d) == {}

    events = [
        {"kind": "reasoning", "text": "thinking", "ts": 1},
        {"kind": "model_call", "model": "m", "input_tokens": 1},
        {"kind": "tool_result", "tool": "bash"},
        {"kind": "tool_call", "tool": "bash", "args": "{}"},
        {"kind": "tool_result", "tool": "bash"},
        {"kind": "unknown"},
    ]
    timeline = list(export._timeline(d, events))
    assert any(e["kind"] == "reasoning" for e in timeline)
    assert any(e["kind"] == "step" for e in timeline)
    assert any(e["kind"] == "bash" and e["result"] is not None for e in timeline)

    folder = tmp_path / "store" / "images"
    folder.mkdir(parents=True)
    real_open = Path.open
    raced = []

    def racing_open(self, mode="r", *args, **kwargs):
        if mode == "xb" and not raced:
            raced.append(self)
            self.write_bytes(b"other writer")
            raise FileExistsError
        return real_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", racing_open)
    stored = export.store_image(tmp_path / "store", PNG)
    assert stored.name == "0002.png" and raced[0].name == "0001.png"


def test_session_export_markdown_handles_missing_journals_bad_lines_and_bash_results(tmp_path):
    d = session.create(tmp_path, interactive=True)
    assert "# " in session.export_markdown(d)
    (d / "log").mkdir()
    journal = d / "log" / "journal.jsonl"
    out = tmp_path / "cmd.out"
    out.write_text("$ echo hi\nhi\n", encoding="utf-8")
    journal.write_text(
        "not json\n"
        + json.dumps({"kind": "tool_call", "tool": "bash", "args": json.dumps({"command": "echo hi"})})
        + "\n"
        + json.dumps({"kind": "tool_result", "tool": "bash", "output": str(out), "exit_code": 0, "duration_s": 0.1})
        + "\n"
        + json.dumps(
            {
                "kind": "tool_result",
                "tool": "bash",
                "output": str(tmp_path / "missing"),
                "exit_code": 1,
                "duration_s": 0.2,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    markdown = session.export_markdown(d)
    assert "````console" in markdown and "hi" in markdown and "[exit 1, 0.2s]" in markdown


def test_session_clip_title_cuts_long_words_and_keeps_word_boundaries():
    assert session.clip_title("word " * 30).endswith("…")
    assert session.clip_title("x" * 100) == "x" * 79 + "…"


def test_session_first_user_text_skips_earlier_non_user_items(tmp_path):
    saved = session.create(tmp_path, interactive=True)
    (saved / "transcript.json").write_text(
        json.dumps(
            {
                "items": [
                    {"role": "assistant", "content": [{"type": "output_text", "text": "hello"}]},
                    {"role": "user", "content": [{"type": "input_text", "text": "real"}]},
                ]
            }
        ),
        encoding="utf-8",
    )
    assert session.first_user_text(saved) == "real"


def test_session_auto_titles_reads_the_setting():
    import conftest

    config.save_setting("session_titles", "off")
    assert conftest.real_auto_titles() is False
    config.save_setting("session_titles", "auto")
    assert conftest.real_auto_titles() is True


def test_session_auto_title_returns_none_when_the_model_returns_nothing(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    untitled = session.create(work, interactive=True)
    (untitled / "log").mkdir()
    (untitled / "log" / "journal.jsonl").write_text(
        json.dumps({"kind": "user", "text": "hello"}) + "\n", encoding="utf-8"
    )
    import fhl.runtime.agent as agent_module

    class EmptyAgent:
        def __init__(self, h):
            self.log_to_stderr = True
            self.provider = SimpleNamespace(
                user=lambda parts: {"type": "message", "content": parts},
                digest=lambda output, flag: ([], 0, ""),
            )

        def start(self):
            pass

        def call_model(self):
            return None

    monkeypatch.setattr(agent_module, "Agent", EmptyAgent)
    assert session.auto_title(untitled) is None


def test_session_front_matter_without_closing_delimiter_and_project_dirs_fallback(tmp_path, monkeypatch):
    assert session.front_matter("---\nname: demo\n") == {"name": "demo"}

    cwd = tmp_path / "outside" / "nested"
    cwd.mkdir(parents=True)
    monkeypatch.setattr(session, "git_root", lambda path: Path("/not-an-ancestor"))
    dirs = session.project_dirs(cwd)
    assert dirs[0] == Path("/") and dirs[-1] == cwd


def test_session_own_command_without_fhl_on_path_or_frozen(monkeypatch):
    import shlex
    import shutil
    import sys

    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert session.own_command() == f"{shlex.quote(sys.executable)} -m fhl"


@pytest.mark.parametrize(
    "fields, expected",
    [({"provider": "anthropic"}, "anthropic"), ({"api_format": "openai-chat", "provider": "anthropic"}, "openai-chat")],
)
def test_session_api_format_migrates_on_save(tmp_path, fields, expected):
    from fhl.runtime.agent import Agent
    from fhl.ui import Interactive

    d = session.create(tmp_path, interactive=True)
    path = d / "session_config.json"
    assert "api_format" in json.loads(path.read_text())
    path.write_text(json.dumps(fields))
    agent = Agent(d)
    agent.load_config()
    assert agent.cfg["api_format"] == expected
    assert "provider" not in agent.cfg
    assert json.loads(path.read_text()) == fields
    app = Interactive.__new__(Interactive)
    app.dir = d
    app.agent = agent
    app.set_session_config("model", "test-model")
    assert json.loads(path.read_text()) == {"api_format": expected, "model": "test-model"}


def test_first_user_text_strips_only_a_leading_context_block(tmp_path):
    d = session.create(tmp_path, interactive=True)
    text = "<context>env</context>\nexplain </context> handling"
    (d / "transcript.json").write_text(
        json.dumps({"items": [{"role": "user", "content": [{"type": "input_text", "text": text}]}]}),
        encoding="utf-8",
    )
    assert session.first_user_text(d) == "explain </context> handling"


def test_non_object_session_config_is_a_value_error_and_exports_survive(tmp_path):
    from fhl.runtime import sessionconfig

    d = session.create(tmp_path, interactive=True)
    (d / "session_config.json").write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError):
        sessionconfig.read(d)
    assert "# " in session.export_markdown(d)
    assert "<html" in export.export_html(d)


def test_markdown_export_strips_the_whole_multiline_command_header(tmp_path):
    d = session.create(tmp_path, interactive=True)
    (d / "log").mkdir(exist_ok=True)
    outputs = d / "log" / "outputs"
    outputs.mkdir()
    out = outputs / "t001_c1.txt"
    out.write_text("$ echo one\necho two\none\ntwo\n", encoding="utf-8")
    journal = d / "log" / "journal.jsonl"
    journal.write_text(
        json.dumps({"kind": "tool_call", "tool": "bash", "args": json.dumps({"command": "echo one\necho two"})})
        + "\n"
        + json.dumps({"kind": "tool_result", "tool": "bash", "output": str(out), "exit_code": 0, "duration_s": 0.1})
        + "\n",
        encoding="utf-8",
    )
    markdown = session.export_markdown(d)
    assert markdown.count("echo two") == 1 and "one\ntwo" in markdown


def test_markdown_export_restores_a_clipped_assistant_reply(tmp_path):
    d = session.create(tmp_path, interactive=True)
    full = "y" * 5000
    (d / "transcript.json").write_text(
        json.dumps({"items": [{"role": "assistant", "content": [{"type": "output_text", "text": full}]}]}),
        encoding="utf-8",
    )
    (d / "log").mkdir(exist_ok=True)
    (d / "log" / "journal.jsonl").write_text(
        json.dumps({"kind": "assistant", "text": full[:4000]}) + "\n", encoding="utf-8"
    )
    assert full in session.export_markdown(d)


def test_session_info_survives_a_metadata_stat_race(tmp_path, monkeypatch):
    d = session.create(tmp_path / "work", interactive=True)
    (d / ".state").mkdir(exist_ok=True)
    (d / ".state" / "meta.json").write_text(json.dumps({"turn": 1}), encoding="utf-8")
    real_stat = Path.stat
    meta = d / ".state" / "meta.json"

    def racy_stat(self, *a, **k):
        if self == meta:
            raise FileNotFoundError(self)
        return real_stat(self, *a, **k)

    monkeypatch.setattr(Path, "stat", racy_stat)
    assert session.info(d) == {}


def test_auto_title_rechecks_the_title_under_the_session_lock(tmp_path, monkeypatch):
    import fhl.runtime.agent as agent_module

    work = tmp_path / "work"
    work.mkdir()
    d = session.create(work, interactive=True)
    (d / "log").mkdir()
    (d / "log" / "journal.jsonl").write_text(json.dumps({"kind": "user", "text": "hello"}) + "\n", encoding="utf-8")

    class Agent:
        def __init__(self, h):
            self.log_to_stderr = True
            self.provider = SimpleNamespace(
                user=lambda parts: {"type": "message", "content": parts},
                digest=lambda output, flag: ([], 0, "Auto Title"),
            )

        def start(self):
            pass

        def call_model(self):
            return {}

    monkeypatch.setattr(agent_module, "Agent", Agent)
    from contextlib import contextmanager

    real_locked = session._title_lock
    events = []

    @contextmanager
    def locked(path):
        events.append("lock")
        data = json.loads((path / "session.json").read_text(encoding="utf-8"))
        data["title"] = "Manual"
        (path / "session.json").write_text(json.dumps(data), encoding="utf-8")
        with real_locked(path):
            yield

    monkeypatch.setattr(session, "_title_lock", locked)
    assert session.auto_title(d) is None
    assert events == ["lock"]


def test_markdown_export_falls_back_when_the_bash_header_differs(tmp_path):
    d = session.create(tmp_path, interactive=True)
    (d / "log").mkdir(exist_ok=True)
    outputs = d / "log" / "outputs"
    outputs.mkdir()
    out = outputs / "t001_c1.txt"
    out.write_text("$ legacy command\necho continuation\nresult\n", encoding="utf-8")
    (d / "log" / "journal.jsonl").write_text(
        json.dumps({"kind": "tool_call", "tool": "bash", "args": json.dumps({"command": "echo other"})})
        + "\n"
        + json.dumps({"kind": "tool_result", "tool": "bash", "output": str(out), "exit_code": 0, "duration_s": 0.1})
        + "\n",
        encoding="utf-8",
    )
    markdown = session.export_markdown(d)
    assert "legacy command" not in markdown and "echo continuation" in markdown and "result" in markdown


def test_export_timeline_survives_a_scalar_transcript_and_marks_exact_4000_complete(tmp_path):
    d = session.create(tmp_path, interactive=True)
    (d / "log").mkdir()
    text = "y" * export.OLD_TEXT_CUT
    (d / "log" / "journal.jsonl").write_text(json.dumps({"kind": "assistant", "text": text}) + "\n", encoding="utf-8")
    (d / "transcript.json").write_text("123", encoding="utf-8")
    entries = list(export.timeline(d))
    assert entries and entries[0]["partial"] is True

    (d / "transcript.json").write_text(
        json.dumps({"items": [{"role": "assistant", "content": [{"type": "output_text", "text": text}]}]}),
        encoding="utf-8",
    )
    entries = list(export.timeline(d))
    assert entries[0]["text"] == text and entries[0]["partial"] is False


def test_metadata_service_lookup_prefers_the_exact_model_id(monkeypatch):
    from fhl import modelmetadata

    seen = []

    def service_lookup(table, api_base, names):
        seen.append(list(names))
        return {}

    monkeypatch.setattr(modelmetadata, "service_lookup", service_lookup)
    monkeypatch.setattr(config, "_service_layers", lambda root: [{}])
    monkeypatch.setattr(config, "context_window", lambda *a, **k: None)
    config.model_metadata("alibaba/deepseek-v4-pro")
    assert seen and seen[0][0] == "alibaba/deepseek-v4-pro"


def test_auto_title_returns_none_when_the_session_lock_is_busy(tmp_path, monkeypatch):
    import fhl.runtime.agent as agent_module

    work = tmp_path / "work"
    work.mkdir()
    d = session.create(work, interactive=True)
    (d / "log").mkdir()
    (d / "log" / "journal.jsonl").write_text(json.dumps({"kind": "user", "text": "hello"}) + "\n", encoding="utf-8")

    class Agent:
        def __init__(self, h):
            self.log_to_stderr = True
            self.provider = SimpleNamespace(
                user=lambda parts: {"type": "message", "content": parts},
                digest=lambda output, flag: ([], 0, "Auto Title"),
            )

        def start(self):
            pass

        def call_model(self):
            return {}

    monkeypatch.setattr(agent_module, "Agent", Agent)
    from contextlib import contextmanager

    @contextmanager
    def busy(path):
        raise RuntimeError("the model is working in that session")
        yield

    monkeypatch.setattr(session, "_title_lock", busy)
    assert session.auto_title(d) is None
