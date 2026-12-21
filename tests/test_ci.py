"""Workflow contracts for the simple CI and release workflows."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"

def test_only_the_ci_and_release_workflows_exist():
    assert {p.name for p in WORKFLOWS.glob("*.yml")} == {"ci.yml", "release.yml"}
    assert not (ROOT / ".github" / "scripts").exists()

def test_ci_runs_the_suite_on_linux_and_macos_with_python_315():
    source = (WORKFLOWS / "ci.yml").read_text()
    assert "workflow_call:" in source
    assert "os: [ubuntu-latest, macos-latest]" in source
    assert "continue-on-error: ${{ matrix.os == 'macos-latest' }}" in source
    assert "timeout-minutes: 30" in source
    assert 'python-version: "3.15"' in source
    assert "uv sync --locked --group dev" in source
    assert "pytest -q" in source

def test_release_runs_ci_and_publishes_on_version_tags():
    source = (WORKFLOWS / "release.yml").read_text()
    assert 'tags: ["v*.*.*"]' in source
    assert "uses: ./.github/workflows/ci.yml" in source
    assert "needs: test" in source
    assert "id-token: write" in source
    assert "uv build" in source
    assert "gh-action-pypi-publish@release/v1" in source

def test_workflows_use_action_tags_not_sha_pins():
    for path in WORKFLOWS.glob("*.yml"):
        for line in path.read_text().splitlines():
            if line.strip().startswith("uses:"):
                assert not re.search(r"@[0-9a-f]{40}\b", line), (path.name, line)
