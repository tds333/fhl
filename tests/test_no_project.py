"""No project is a persistent workspace, not a server launch directory or a temporary folder."""

import json
from pathlib import Path

from fhl import session


def test_workspace_is_unique_persistent_and_separate_from_session_metadata(isolated_home):
    first = session.create(None, interactive=True, overrides={"workdir": "/", "project_instructions": True})
    second = session.create(None, interactive=True)
    a, b = session.info(first), session.info(second)
    assert a["project"] is b["project"] is None
    assert Path(a["cwd"]) == isolated_home / "workspaces" / first.name
    assert Path(b["cwd"]) == isolated_home / "workspaces" / second.name
    assert a["cwd"] != b["cwd"] and Path(a["cwd"]).is_dir() and Path(b["cwd"]).is_dir()
    cfg = json.loads((first / "session_config.json").read_text())
    assert cfg["workdir"] == a["cwd"] and cfg["project_instructions"] is False
    assert not (Path(a["cwd"]) / "transcript.json").exists()
    output = Path(a["cwd"]) / "kept.txt"
    output.write_text("keep this")
    session.trash(first)
    assert output.read_text() == "keep this"
