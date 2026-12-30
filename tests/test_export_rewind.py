"""Sharing an export must not bring back discarded messages or attachments."""

import base64
import json
import re

import pytest

from fhl import export, session
from fhl.runtime.agent import Agent


@pytest.mark.parametrize("separator", [" ", "\u2028", "\u2029", "\x85"])
def test_markdown_rewinds_before_rendering_even_with_unicode_separators(tmp_path, separator):
    d = session.create(tmp_path, interactive=True)
    a = Agent(d)
    a.journal("user", text="First")
    a.journal("user", text="Kept follow-up", queued=True)
    a.journal("user", text="Kept context", context_only=True)
    a.journal("user", text=f"Discard{separator}this")
    a.journal("assistant", text="Discarded answer")
    a.journal("user", text="Discarded follow-up", queued=True)
    a.journal("tool_call", tool="bash", args=json.dumps({"command": "echo Discarded"}))
    a.journal("rewind", users=1)
    a.journal("user", text="Discarded replacement")
    a.journal("rewind", users=1)
    a.journal("user", text="Final version")
    text = session.export_markdown(d)
    assert "Discard" not in text and "````console" not in text
    assert "Kept follow-up" in text and "Kept context" in text and "Final version" in text


@pytest.mark.parametrize("missing", [False, True])
@pytest.mark.parametrize("branch", [False, True])
def test_html_uses_original_image_numbers_even_when_messages_share_a_timestamp(tmp_path, missing, branch):
    d = session.create(tmp_path, interactive=True)
    images = [b"\x89PNG\r\n\x1a\n" + bytes([i]) * 32 for i in range(4)]
    first = export.store_image(d, images[0])
    for data in images[1:3]:
        export.store_image(d, data)
    if missing:
        first.unlink()
    agent = Agent(d)
    agent.journal("user", text="First", images=1, ts=1)
    agent.journal("user", text="Discarded", images=2, ts=1)
    if branch:
        d = session.fork(d, rewind_users=1)
        agent = Agent(d)
    else:
        agent.journal("rewind", users=1)
    export.store_image(d, images[3])
    agent.journal("user", text="Replacement", images=1, ts=1)
    page = export.export_html(d)
    embedded = [base64.b64decode(data) for data in re.findall(r'src="data:image/png;base64,([^"]+)"', page)]
    assert "Discarded" not in page and "Replacement" in page
    assert embedded == ([images[3]] if missing else [images[0], images[3]])


def test_rewind_to_start_discards_all_previous_turns(tmp_path):
    d = session.create(tmp_path, interactive=True)
    agent = Agent(d)
    agent.journal("user", text="Discarded")
    agent.journal("assistant", text="Discarded answer")
    agent.journal("rewind", users=0)
    agent.journal("user", text="New conversation")
    for text in (session.export_markdown(d), export.export_html(d)):
        assert "Discarded" not in text and "New conversation" in text


def test_fork_copies_and_rewrites_tool_output_paths(tmp_path):
    import shutil

    d = session.create(tmp_path, interactive=True)
    a = Agent(d)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    out = a.out_dir / "t001_c1.txt"
    out.write_text("$ echo hi\nhi\n", encoding="utf-8")
    a.journal("tool_call", tool="bash", args=json.dumps({"command": "echo hi"}))
    a.journal("tool_result", tool="bash", exit_code=0, duration_s=0.1, chars=3, output=str(out))

    branch = session.fork(d)
    saved = [
        json.loads(line)
        for line in (branch / "log" / "journal.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    result = next(ev for ev in saved if ev.get("kind") == "tool_result")
    assert result["output"] == str(branch / "log" / "outputs" / "t001_c1.txt")

    shutil.rmtree(d)
    text = session.export_markdown(branch)
    assert "hi" in text and "[exit 0, 0.1s]" in text


def test_fork_keeps_malformed_journal_lines_and_rewrites_only_local_outputs(tmp_path):
    d = session.create(tmp_path, interactive=True)
    (d / "log" / "outputs").mkdir(parents=True)
    outside = tmp_path / "outside.out"
    outside.write_text("elsewhere", encoding="utf-8")
    local = d / "log" / "outputs" / "t001_c1.txt"
    local.write_text("local", encoding="utf-8")
    journal = d / "log" / "journal.jsonl"
    journal.write_text(
        "not json\n"
        + json.dumps({"kind": "tool_result", "tool": "bash", "output": str(outside)})
        + "\n"
        + json.dumps({"kind": "tool_result", "tool": "bash", "output": str(local)})
        + "\n",
        encoding="utf-8",
    )
    branch = session.fork(d)
    lines = (branch / "log" / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "not json"
    assert json.loads(lines[1])["output"] == str(outside)
    assert json.loads(lines[2])["output"] == str(branch / "log" / "outputs" / "t001_c1.txt")


def test_fork_journal_rewrite_keeps_unicode_line_separators_and_escaping(tmp_path):
    d = session.create(tmp_path, interactive=True)
    (d / "log" / "outputs").mkdir(parents=True)
    local = d / "log" / "outputs" / "t001_c1.txt"
    local.write_text("local", encoding="utf-8")
    line = json.dumps(
        {"kind": "tool_result", "tool": "bash", "output": str(local), "note": "left\u2028right", "name": "Grüße"},
        ensure_ascii=False,
    )
    (d / "log" / "journal.jsonl").write_text(line + "\n", encoding="utf-8")
    branch = session.fork(d)
    text = (branch / "log" / "journal.jsonl").read_text(encoding="utf-8")
    saved = [json.loads(part) for part in text.split("\n") if part]
    assert len(saved) == 1 and saved[0]["note"] == "left\u2028right" and saved[0]["name"] == "Grüße"
    assert saved[0]["output"] == str(branch / "log" / "outputs" / "t001_c1.txt")
    assert "Grüße" in text
