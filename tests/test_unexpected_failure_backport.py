"""Unexpected turn exceptions are saved as a failed turn and can be resumed."""

import json

from fakes import load_runtime, make_session, say


def test_unexpected_turn_failure_is_persisted_and_resumable(tmp_path):
    h = make_session(tmp_path, "http://127.0.0.1:1", stream=False)
    mod = load_runtime(h)
    agent = mod.Agent(h)
    agent.start()

    def fail():
        raise RuntimeError("private provider diagnostic")

    agent.call_model = fail
    status, summary = agent.submit("check this")
    assert status == "error" and "RuntimeError" in summary and "private provider diagnostic" not in summary
    saved = json.loads((h / ".state" / "meta.json").read_text())
    assert saved["status"] == "error" and saved["finish_summary"] == summary and saved["turn"] == 1
    journal = [json.loads(line) for line in (h / "log" / "journal.jsonl").read_text().splitlines()]
    assert any(e.get("kind") == "turn_end" and e.get("status") == "error" for e in journal)

    resumed = mod.Agent(h)
    assert resumed.start()
    resumed.call_model = lambda: {
        "status": "completed",
        "output": [say("Recovered.")],
        "usage": {"input_tokens": 10},
    }
    assert resumed.submit("again") == ("replied", "Recovered.")
    assert resumed.meta["status"] == "idle"
