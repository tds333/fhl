"""Fresh installs must retain the SDK authentication contract exercised by the provider tests."""

import ast
import re
from pathlib import Path

import pytest
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "version,allowed",
    [
        ("1.12.0", False),
        ("1.13.0", True),
        ("1.99.0", True),
        ("2.0.0", False),
        ("2.16.0", False),
    ],
)
def test_anthropic_dependency_preserves_the_supported_api_key_contract(version, allowed):
    source = (ROOT / "pyproject.toml").read_text()
    match = re.search(r"(?ms)^dependencies = (\[.*?\])", source)
    assert match is not None
    dependencies = ast.literal_eval(match.group(1))
    requirement = next(Requirement(value) for value in dependencies if Requirement(value).name == "anthropic")
    assert requirement.specifier.contains(version) is allowed
