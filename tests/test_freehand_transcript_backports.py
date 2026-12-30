"""Regression tests backported from FreeHand for transcript edits and provider replay."""

import itertools
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fakes import FakeResponses, call, load_runtime, make_session, meta, read_json, say, transcript
from test_anthropic_images import PNG

from fhl.runtime import providers


@pytest.fixture(autouse=True)
def _no_request_gzip(monkeypatch):
    monkeypatch.setattr(providers, "REQUEST_GZIP_MIN_BYTES", 10**9)


def serve(handler_cls):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def reply(handler, status, payload):
    data = json.dumps(payload).encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def test_responses_digest_preserves_nonempty_message_phase():
    resp = {
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "id": "rs_1",
                "phase": "commentary",
                "content": [{"type": "output_text", "text": "Working on it."}],
            },
            {
                "type": "message",
                "role": "assistant",
                "id": "msg_2",
                "phase": "final_answer",
                "content": [{"type": "output_text", "text": "Done."}],
            },
            {
                "type": "message",
                "role": "assistant",
                "id": "msg_3",
                "phase": None,
                "content": [{"type": "output_text", "text": "Plain."}],
            },
            {
                "type": "message",
                "role": "assistant",
                "id": "msg_4",
                "phase": "",
                "content": [{"type": "output_text", "text": "Empty."}],
            },
        ]
    }
    kept, calls, text = providers.Responses().digest(resp)
    assert calls == [] and text == "Working on it.Done.Plain.Empty."
    assert [m.get("phase") for m in kept] == ["commentary", "final_answer", None, None]
    assert "phase" not in kept[2] and "phase" not in kept[3]


def test_responses_replays_assistant_message_phase_without_id(tmp_path):
    commentary = {
        "type": "message",
        "id": "rs_commentary_1",
        "role": "assistant",
        "status": "completed",
        "phase": "commentary",
        "content": [{"type": "output_text", "text": "Checking files."}],
    }
    srv = FakeResponses([[commentary, call("bash", 1, command="true")], [say("done")]])
    try:
        h = make_session(tmp_path, srv.url)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    replayed = [m for m in srv.requests[1]["input"] if m.get("type") == "message" and m.get("role") == "assistant"]
    assert len(replayed) == 1
    assert replayed[0]["phase"] == "commentary"
    assert "id" not in replayed[0]


def test_responses_prune_transformations_drops_only_removed_reasoning():
    items = [
        {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "go"}]},
        {"type": "reasoning", "id": "rs_org", "summary": [], "encrypted_content": "e1"},
        {"type": "reasoning", "id": "rs_pfx", "summary": [], "encrypted_content": "e2"},
        {"type": "reasoning", "id": "rs_keep", "summary": [], "encrypted_content": "e3"},
        {"type": "reasoning", "id": "rs_new", "summary": [], "encrypted_content": "e4"},
        {"type": "reasoning", "summary": [], "encrypted_content": "e_noid"},
        {
            "type": "message",
            "role": "assistant",
            "id": "rs_org",
            "content": [{"type": "output_text", "text": "ok"}],
        },
    ]
    entries = [
        {"type": "reasoning", "id": "rs_org", "action": "removed", "reason": "organization_mismatch"},
        {"type": "reasoning", "id": "rs_pfx", "action": "removed", "reason": "prefix_mismatch"},
        {"type": "reasoning", "id": "rs_keep", "action": "kept"},
        {"type": "reasoning", "id": "rs_new", "action": "removed", "reason": "prefix_mismatch"},
        {"type": "message", "id": "rs_org", "action": "removed"},
        {"type": "reasoning", "id": "", "action": "removed"},
        "malformed",
    ]
    dropped = providers.Responses.prune_transformations(items, entries, keep_ids={"rs_new"})
    assert dropped == 2
    remaining = [(it.get("type"), it.get("id")) for it in items]
    assert remaining == [
        ("message", None),
        ("reasoning", "rs_keep"),
        ("reasoning", "rs_new"),
        ("reasoning", None),
        ("message", "rs_org"),
    ]


IMAGE_INTO_TRANSCRIPT = """python3 - <<'PY'
import base64, json, os
from pathlib import Path
p = Path(os.environ['FHL_SESSION']) / 'transcript.json'
t = json.loads(p.read_text())
data = base64.b64encode(Path('img.png').read_bytes()).decode()
t['items'].append({'type': 'message', 'role': 'user', 'content': [
    {'type': 'input_image', 'image_url': 'data:image/png;base64,' + data}]})
p.write_text(json.dumps(t))
PY
"""


def test_reappending_an_image_keeps_the_reasoning_prefix(tmp_path):
    srv = FakeResponses(
        [
            [call("bash", 1, command=IMAGE_INTO_TRANSCRIPT)],
            [call("bash", 2, command=IMAGE_INTO_TRANSCRIPT)],
            [say("seen")],
        ]
    )
    try:
        h = make_session(tmp_path, srv.url)
        (tmp_path / "work" / "img.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    inputs = [request["input"] for request in srv.requests]
    assert len(inputs) == 3
    images = []
    for i, (previous, sent) in enumerate(itertools.pairwise(inputs)):
        assert sent[: len(previous)] == previous
        reasoning, tool_call, tool_result, image = sent[len(previous) : len(previous) + 4]
        assert reasoning["type"] == "reasoning" and reasoning["encrypted_content"] == f"enc{i}"
        assert tool_call["type"] == "function_call" and tool_call["call_id"] == f"call_bash_{i + 1}"
        assert tool_result["type"] == "function_call_output" and tool_result["call_id"] == tool_call["call_id"]
        assert image["role"] == "user" and image["content"][0]["type"] == "input_image"
        images.append(image["content"][0]["image_url"])
    assert images[0] == images[1] and images[0].startswith("data:image/png;base64,")
    assert meta(h)["transcript_edits"] == 2 and meta(h)["status"] == "done"
    edits = [
        json.loads(ln) for ln in (h / "log" / "journal.jsonl").read_text().splitlines() if '"transcript_edit"' in ln
    ]
    assert [e["viewed"] for e in edits] == [[{"kb": 0, "w": 0, "h": 0}], None]


@pytest.mark.parametrize("length, edit", [(400, "append"), (401, "append"), (10, "mixed"), (10, "rewrite")])
def test_image_order_depends_on_the_edit_not_the_caption_limit(tmp_path, length, edit):
    h = tmp_path / "session"
    agent = load_runtime(h).Agent(h)
    agent.start()
    first = {"role": "user", "content": "check the screenshot"}
    agent.items = [first]
    agent.save_transcript()
    tail = {"type": "reasoning", "id": "rs_1"}
    agent.items.append(tail)
    image = {
        "role": "user",
        "content": [
            {"type": "input_text", "text": "x" * length},
            {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
        ],
    }
    note = {"role": "user", "content": "separate message"}
    edited = {"append": [first, image], "mixed": [first, note, image], "rewrite": [note, image]}[edit]
    (h / "transcript.json").write_text(json.dumps({"items": edited}))
    agent.load_transcript_if_edited(when="mid-turn")
    if edit == "append":
        assert agent.items == [first, tail, image]
        event = json.loads((h / "log" / "journal.jsonl").read_text().splitlines()[-1])
        assert (event["viewed"] is not None) == (length == 400)
    else:
        assert agent.items == edited + [tail]


@pytest.mark.parametrize("second_edit", [slice(1, None), slice(None)])
def test_a_second_edit_before_a_save_does_not_repeat_or_drop_items(tmp_path, second_edit):
    h = make_session(tmp_path, "http://127.0.0.1:1")
    agent = load_runtime(h).Agent(h)
    agent.items = [{"role": "user", "content": "u1"}, {"role": "assistant", "content": "a1"}]
    agent.save_transcript()
    grown = agent.items + [{"role": "user", "content": "u2"}, {"role": "assistant", "content": "a2"}]
    (h / "transcript.json").write_text(json.dumps({"items": grown}))
    agent.load_transcript_if_edited()
    agent.items.append({"role": "user", "content": "u3"})
    (h / "transcript.json").write_text(json.dumps({"items": grown[second_edit]}, indent=1))
    agent.load_transcript_if_edited(when="mid-turn")
    assert [item["content"] for item in agent.items] == [item["content"] for item in grown[second_edit]] + ["u3"]


def test_a_second_edit_after_shortening_history_keeps_the_unsaved_tool_call_and_result(tmp_path):
    h = make_session(tmp_path, "http://127.0.0.1:1")
    agent = load_runtime(h).Agent(h)
    agent.items = [{"role": "user", "content": "question"}, {"role": "assistant", "content": "old answer"}]
    agent.save_transcript()
    path = h / "transcript.json"
    path.write_text(json.dumps({"items": agent.items[:1]}))
    agent.load_transcript_if_edited()
    call_item = {"type": "function_call", "name": "bash", "call_id": "c1", "arguments": "{}"}
    result = {"type": "function_call_output", "call_id": "c1", "output": "done"}
    agent.items.extend([call_item, result])
    edited = {"role": "user", "content": "revised question"}
    path.write_text(json.dumps({"items": [edited]}))
    agent.load_transcript_if_edited(when="mid-turn")
    assert agent.items == [edited, call_item, result]


@pytest.mark.parametrize("resume", [False, True], ids=["same-run", "resumed-edit"])
def test_rejected_edit_keeps_the_new_message_and_attachment(tmp_path, resume):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            items = read_json(self)["input"]
            requests.append(items)
            if resume and len(requests) == 2:
                reply(self, 401, {"error": {"message": "Authentication failed"}})
            elif any(i.get("call_id") == "orphan" for i in items):
                error = {
                    "code": "validation_error",
                    "message": "No tool call found for function call output with call_id orphan.",
                }
                reply(self, 400, {"error": error})
            else:
                reply(
                    self,
                    200,
                    {
                        "status": "completed",
                        "output": [say("ok")],
                        "usage": {"input_tokens": 10, "output_tokens": 1},
                    },
                )

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, stream=False)
        mod = load_runtime(h)
        agent = mod.Agent(h)
        agent.start()
        assert agent.submit("first") == ("replied", "ok")
        orphan = {"type": "function_call_output", "call_id": "orphan", "output": "invalid edit"}
        (h / "transcript.json").write_text(json.dumps({"items": [*transcript(h), orphan]}))
        image = mod.image_part(PNG)
        snapshot = {**image, "image_url": "fhl-image:" + mod.sha(PNG)}
        if resume:
            agent.queue_message("queued", [image])
            assert agent.submit("next", [image])[0] == "error"
            assert requests[-1][-1]["content"] == [{"type": "input_text", "text": "queued"}, image]
            saved_meta = (h / ".state" / "meta.json").read_text()
            assert "data:image/" not in saved_meta
            tail = json.loads(saved_meta)["transcript_edit_tail"]
            assert [item["content"][-1] for item in tail if item.get("role") == "user"] == [snapshot, snapshot]
            agent = mod.Agent(h)
            agent.start()
            agent.add_user_context("context before restart")
            agent = mod.Agent(h)
            agent.start()
            assert agent.submit("again") == ("replied", "ok")
        else:
            assert agent.submit("next", [image]) == ("replied", "ok")
    finally:
        server.shutdown()
        server.server_close()

    assert len(requests) == (4 if resume else 3) and orphan in requests[-2]
    expected = [[{"type": "input_text", "text": "first"}], [{"type": "input_text", "text": "next"}, image]]
    if resume:
        expected.append([{"type": "input_text", "text": "queued"}, image])
        expected.extend([[{"type": "input_text", "text": text}] for text in ("context before restart", "again")])
    for items in requests[-2:]:
        assert [i["content"] for i in items if i.get("role") == "user"] == expected
    stored = [[snapshot if part == image else part for part in content] for content in expected]
    assert [i["content"] for i in transcript(h) if i.get("role") == "user"] == stored
    assert orphan not in requests[-1] and orphan not in transcript(h)


def test_rejected_edit_does_not_bring_back_a_rewound_message(tmp_path):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            items = read_json(self)["input"]
            requests.append(items)
            if len(requests) == 2:
                reply(self, 401, {"error": {"message": "Authentication failed"}})
            elif any(i.get("call_id") == "orphan" for i in items):
                reply(self, 400, {"error": {"message": "No tool call found for function call output"}})
            else:
                reply(
                    self,
                    200,
                    {
                        "status": "completed",
                        "output": [say("ok")],
                        "usage": {"input_tokens": 10, "output_tokens": 1},
                    },
                )

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, stream=False)
        agent = load_runtime(h).Agent(h)
        agent.start()
        assert agent.submit("first") == ("replied", "ok")
        orphan = {"type": "function_call_output", "call_id": "orphan", "output": "invalid edit"}
        (h / "transcript.json").write_text(json.dumps({"items": [*transcript(h), orphan]}))
        agent.add_user_context("kept")
        before = len(agent.items)
        assert agent.submit("rewound")[0] == "error"
        agent.cut_items(before)
        agent.save_transcript()
        agent.save_meta()
        assert agent.submit("again") == ("replied", "ok")
    finally:
        server.shutdown()
        server.server_close()

    texts = [i["content"][0]["text"] for i in requests[-1] if i.get("role") == "user"]
    assert texts == ["first", "kept", "again"]


@pytest.mark.parametrize("rejection", ["http-400", "response.failed", "error"])
@pytest.mark.parametrize("resume", [False, True], ids=["same-run", "resumed-edit"])
def test_api_rejected_transcript_edit_restores_last_accepted_context(tmp_path, rejection, resume):
    requests = []
    edit = (
        "python3 - <<'PY'\n"
        "import json, os\n"
        "from pathlib import Path\n"
        "p = Path(os.environ['FHL_SESSION']) / 'transcript.json'\n"
        "t = json.loads(p.read_text())\n"
        "t['items'] = t['items'][:1] + [{'type': 'function_call_output', 'call_id': 'orphan', 'output': 'invalid edit'}]\n"
        "p.write_text(json.dumps(t))\n"
        "PY"
    )

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            request = read_json(self)
            requests.append(request)
            if any(i.get("call_id") == "orphan" for i in request["input"]):
                error = {
                    "code": "validation_error",
                    "message": "No tool call found for function call output with call_id orphan.",
                }
                if rejection == "http-400":
                    reply(self, 400, {"error": error})
                elif rejection == "response.failed":
                    from fakes import send_sse

                    send_sse(self, [{"type": rejection, "response": {"status": "failed", "error": error}}])
                else:
                    from fakes import send_sse

                    send_sse(self, [{"type": rejection, **error}])
            else:
                output = [call("bash", 1, command=edit)] if len(requests) == 1 else [say("recovered")]
                reply(
                    self,
                    200,
                    {
                        "id": f"resp{len(requests)}",
                        "status": "completed",
                        "output": output,
                        "usage": {"input_tokens": 10, "output_tokens": 1},
                    },
                )

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, max_turns=1 if resume else 4)
        if resume:
            assert load_runtime(h).Agent(h).run() == 0
            assert meta(h)["transcript_edit_pending"] is True
            good = json.loads((h / ".state" / "transcript.last_good.json").read_text())["items"]
            assert good == requests[0]["input"]
            config = json.loads((h / "session_config.json").read_text())
            config["max_turns"] = 4
            (h / "session_config.json").write_text(json.dumps(config))
            assert load_runtime(h).Agent(h).run() == 0
        else:
            assert load_runtime(h).Agent(h).run() == 0
    finally:
        server.shutdown()
        server.server_close()
    assert len(requests) == 3 and meta(h)["status"] == "done"
    completed = [i for i in requests[1]["input"] if i.get("call_id") == "call_bash_1"]
    assert [i["type"] for i in completed] == ["function_call", "function_call_output"]
    assert [i for i in requests[2]["input"] if i.get("call_id") == "call_bash_1"] == completed
    saved = [i for i in transcript(h) if i.get("call_id") == "call_bash_1"]
    assert saved == [{**completed[0], "id": "fc_bash_1"}, completed[1]]


def _reasoning_removal_case(tmp_path, empty):
    seen = []
    rewrite_cmd = """python3 - <<'PY'
import json, os
from pathlib import Path
p = Path(os.environ['FHL_SESSION']) / 'transcript.json'
t = json.loads(p.read_text())
t['items'][0]['content'] = [{'type': 'input_text', 'text': 'shortened task'}]
p.write_text(json.dumps(t))
PY
"""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            body = read_json(self)
            k = len(seen)
            seen.append(body)
            if k == 0:
                out = [
                    {"type": "reasoning", "id": "rs_0", "summary": [], "encrypted_content": "enc_0"},
                    call("bash", 1, command=rewrite_cmd),
                ]
                xform = None
            elif k == 1:
                out = (
                    []
                    if empty
                    else [
                        {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "enc_1"},
                        call("bash", 2, command="true"),
                    ]
                )
                xform = [{"type": "reasoning", "id": "rs_0", "action": "removed", "reason": "prefix_mismatch"}]
            elif k == 2:
                out = [
                    {"type": "reasoning", "id": "rs_2", "summary": [], "encrypted_content": "enc_2"},
                    call("bash", 3, command="true"),
                ]
                xform = None
            else:
                out = [
                    {"type": "reasoning", "id": "rs_3", "summary": [], "encrypted_content": "enc_3"},
                    say("finished"),
                ]
                xform = None
            resp = {
                "id": f"resp_{k}",
                "status": "completed",
                "model": "gpt-6.3-astra",
                "output": out,
                "usage": {
                    "input_tokens": 1000 + k,
                    "input_tokens_details": {"cached_tokens": 0},
                    "output_tokens": 20,
                    "output_tokens_details": {"reasoning_tokens": 10},
                },
            }
            if xform:
                resp["input_transformations"] = xform
            reply(self, 200, resp)

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, stream=False)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        server.shutdown()
        server.server_close()

    assert len(seen) == 4
    r = [[it["encrypted_content"] for it in req["input"] if it.get("type") == "reasoning"] for req in seen]
    retained = [] if empty else ["enc_1"]
    assert r == [[], ["enc_0"], retained, [*retained, "enc_2"]]
    saved_r_ids = [it.get("id") for it in transcript(h) if it.get("type") == "reasoning"]
    assert saved_r_ids == (["rs_2", "rs_3"] if empty else ["rs_1", "rs_2", "rs_3"])
    events = [json.loads(ln) for ln in (h / "log" / "journal.jsonl").read_text().splitlines()]
    assert any(e.get("kind") == "input_transformations" and e["entries"][0]["id"] == "rs_0" for e in events)


@pytest.mark.parametrize("empty", [False, True], ids=["tool-call", "empty-retry"])
def test_rejected_reasoning_from_input_transformations_is_pruned_from_transcript(tmp_path, empty):
    _reasoning_removal_case(tmp_path, empty)


def test_edit_made_while_stopped_is_reverted_when_the_api_rejects_it(tmp_path):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            request = read_json(self)
            requests.append(request)
            if any(i.get("call_id") == "orphan" for i in request["input"]):
                reply(self, 400, {"error": {"message": "No tool call found for function call output"}})
            else:
                reply(
                    self,
                    200,
                    {
                        "id": f"resp{len(requests)}",
                        "status": "completed",
                        "output": [say("ok")],
                        "usage": {"input_tokens": 10, "output_tokens": 1},
                    },
                )

    server, url = serve(Handler)
    try:
        h = make_session(tmp_path, url, stream=False)
        first = load_runtime(h).Agent(h)
        first.start()
        assert first.submit("first") == ("replied", "ok")
        accepted = transcript(h)
        orphan = {"type": "function_call_output", "call_id": "orphan", "output": "invalid edit"}
        (h / "transcript.json").write_text(json.dumps({"items": [*accepted, orphan]}), encoding="utf-8")

        resumed = load_runtime(h).Agent(h)
        resumed.start()
        assert resumed.submit("second") == ("replied", "ok")
    finally:
        server.shutdown()
        server.server_close()
    good = json.loads((h / ".state" / "transcript.last_good.json").read_text())["items"]
    assert good[: len(accepted)] == accepted and orphan not in good
    assert orphan not in transcript(h)
    assert "second" in [i["content"][0]["text"] for i in requests[-1]["input"] if i.get("role") == "user"]


def test_mid_turn_batch_is_reattached_before_items_the_edit_appended(tmp_path):
    h = make_session(tmp_path, "http://127.0.0.1:1")
    agent = load_runtime(h).Agent(h)
    first = {"role": "user", "content": "question"}
    agent.items = [first]
    agent.save_transcript()
    call = {"type": "function_call", "name": "bash", "call_id": "c1", "arguments": "{}"}
    result = {"type": "function_call_output", "call_id": "c1", "output": "done"}
    agent.items.extend([call, result])
    image = {
        "role": "user",
        "content": [
            {"type": "input_text", "text": "look"},
            {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
        ],
    }
    (h / "transcript.json").write_text(json.dumps({"items": [first, call, result, image]}))
    agent.load_transcript_if_edited(when="mid-turn", batch=[call, result])
    assert agent.items == [first, call, result, image]


def test_mid_turn_batch_stays_before_an_image_appended_during_a_later_tool(tmp_path):
    h = make_session(tmp_path, "http://127.0.0.1:1")
    agent = load_runtime(h).Agent(h)
    u0 = {"role": "user", "content": "question"}
    agent.items = [u0]
    agent.save_transcript()
    a1 = {"role": "assistant", "content": "looking"}
    call = {"type": "function_call", "name": "bash", "call_id": "c1", "arguments": "{}"}
    agent.items.extend([a1, call])
    batch = [a1, call]
    agent.save_mid_turn(batch)
    assert agent.saved_len == 3
    u0_edited = {"role": "user", "content": "edited question"}
    image = {
        "role": "user",
        "content": [
            {"type": "input_text", "text": "look"},
            {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
        ],
    }
    (h / "transcript.json").write_text(json.dumps({"items": [u0_edited, a1, call, image]}))
    result = {"type": "function_call_output", "call_id": "c1", "output": "done"}
    agent.items.append(result)
    batch.append(result)
    agent.save_mid_turn(batch)
    assert agent.items == [u0_edited, a1, call, result, image]
