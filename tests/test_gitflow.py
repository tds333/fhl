"""The header's Git action, worktree conversations, project scripts and putting single files back: all started by
the person, offline, with no model call."""
from __future__ import annotations

import pytest

from fhl import gitflow



@pytest.mark.parametrize("state, expected", [
    ({"repo": False}, None),
    ({"branch": "", "changes": 1}, None),
    ({"changes": 2, "remote": ""}, "commit"),
    ({"changes": 2, "behind": 1}, "commit"),
    ({"changes": 2, "branch": "main"}, "commit-push"),
    ({"changes": 2, "branch": "feature"}, "commit-push-pr"),
    ({"changes": 2, "branch": "feature", "pr": {"state": "OPEN"}}, "commit-push"),
    ({"behind": 3}, "pull"),
    ({"behind": 3, "ahead": 1}, None),
    ({"ahead": 1, "branch": "main"}, "push"),
    ({"ahead": 1, "branch": "feature"}, "push-pr"),
    ({"branch": "feature", "pr": {"state": "OPEN"}}, "view-pr"),
    ({"branch": "feature"}, "pr"),
    ({"branch": "main"}, None),
])
def test_the_quick_action_follows_the_branch(state, expected):
    base = {"repo": True, "branch": "feature", "changes": 0, "remote": "origin", "upstream": "origin/x",
            "ahead": 0, "behind": 0, "default": "main", "pr": None}
    found = gitflow.quick_action({**base, **state})
    assert found["action"] == expected and found["label"]
    assert expected or found["hint"]


def test_web_addresses_of_remotes():
    assert gitflow.web_url("git@github.com:me/proj.git") == "https://github.com/me/proj"
    assert gitflow.web_url("https://github.com/me/proj.git") == "https://github.com/me/proj"
    assert gitflow.web_url("ssh://git@gitlab.example.com:22/team/proj.git") == "https://gitlab.example.com/team/proj"
    assert gitflow.web_url("/some/local/path") is None










