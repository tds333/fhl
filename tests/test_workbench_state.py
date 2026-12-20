"""The workbench's own UI state: small patches, drafts with revision guards, and validation."""

import json

import pytest

from fhl import workbench_state as ws


def test_read_starts_empty_and_size_starts_at_zero():
    assert ws.size() == 0
    assert ws.read() == {}
    assert ws.size() > 0


def test_patch_round_trips_values_and_reports_size():
    assert ws.patch({"folded": "yes", "fhl.note": "hello"}) == {"ok": True}
    assert ws.read() == {"folded": "yes", "fhl.note": "hello"}
    assert ws.size() > 0


def test_patch_deletes_none_and_removes_missing_keys():
    ws.patch({"folded": "yes"})
    assert ws.patch({"folded": None}) == {"ok": True}
    assert ws.read() == {}
    assert ws.patch({"folded": None}) == {"ok": True}


def test_draft_patches_merge_and_respect_client_revisions():
    assert ws.patch({"fhl.drafts": {"a": 1}}, client="tab1", seq=1) == {"ok": True}
    assert ws.patch({"fhl.drafts": {"b": 2}}, client="tab2", seq=1) == {"ok": True}
    # tab1 is stale for "a" (same seq) but may still add a new draft "c".
    assert ws.patch({"fhl.drafts": {"a": 3, "c": 4}}, client="tab1", seq=1) == {"ok": True}
    drafts = json.loads(ws.read()["fhl.drafts"])
    assert drafts == {"a": 1, "b": 2, "c": 4}
    assert ws.patch({"fhl.drafts": {"a": None}}, client="tab1", seq=2) == {"ok": True}
    assert json.loads(ws.read()["fhl.drafts"]) == {"b": 2, "c": 4}


def test_corrupt_stored_drafts_are_replaced_and_missing_are_empty():
    with ws.connect() as db:
        db.execute("INSERT OR REPLACE INTO ui VALUES (?, ?)", ("fhl.drafts", "not json"))
    assert ws.patch({"fhl.drafts": {"x": 1}}) == {"ok": True}
    assert json.loads(ws.read()["fhl.drafts"]) == {"x": 1}

    ws.patch({"fhl.drafts": None})
    assert ws.patch({"fhl.drafts": {"y": 2}}) == {"ok": True}
    assert json.loads(ws.read()["fhl.drafts"]) == {"y": 2}


@pytest.mark.parametrize("changes, kwargs", [
    ([], {}),
    ({str(i): "x" for i in range(101)}, {}),
    ({"folded": "x"}, {"client": 1}),
    ({"folded": "x"}, {"client": "c" * 81}),
    ({"folded": "x"}, {"seq": True}),
    ({"folded": "x"}, {"seq": -1}),
    ({"folded": "x"}, {"seq": "1"}),
    ({"unknown": "x"}, {}),
    ({1: "x"}, {}),
    ({"x" * 201: "x"}, {}),
])
def test_patch_rejects_invalid_requests(changes, kwargs):
    with pytest.raises(ValueError):
        ws.patch(changes, **kwargs)


def test_patch_rejects_invalid_and_oversized_values(monkeypatch):
    with pytest.raises(ValueError, match="too large or invalid"):
        ws.patch({"folded": 1})
    monkeypatch.setattr(ws, "LIMIT", 5)
    with pytest.raises(ValueError, match="too large or invalid"):
        ws.patch({"folded": "123456"})
    assert ws.read() == {}
