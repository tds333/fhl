"""Older sessions could have a workspace without a project."""

import json

import pytest

from fhl import session


@pytest.mark.parametrize("has_config", [True, False])
def test_legacy_workspace_fork_keeps_files_and_disabled_instructions(isolated_home, has_config):
    work = isolated_home / "workspaces" / "legacy"
    work.mkdir(parents=True)
    output = work / "kept.txt"
    output.write_text("keep this")
    original = session.create(work, interactive=True)
    metadata = original / "session.json"
    metadata.write_text(json.dumps({**json.loads(metadata.read_text()), "project": None}))
    if not has_config:
        (original / "session_config.json").unlink()
    session.set_trust(work, True)

    branch = session.fork(original)
    assert session.info(original)["project"] is None
    assert session.info(branch)["cwd"] == str(work)
    assert session.info(branch)["project"] == str(work)
    config = json.loads((branch / "session_config.json").read_text())
    assert config["workdir"] == str(work)
    assert config["project_instructions"] is False
    session.trash(original)
    assert output.read_text() == "keep this"
