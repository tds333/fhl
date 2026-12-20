# CI

The entry point is [CI](../.github/workflows/ci.yml). It runs on pull requests, pushes to `main`, and when called
by the release workflow.

## What runs

| Check | Coverage |
| --- | --- |
| Test | `uv sync --locked --group dev`, Python 3.15 runtime imports, and `pytest -q` on Ubuntu and macOS |

`pytest-xdist` runs tests in parallel by default (`-n auto`); pass `-n 0` when debugging one process.
JUnit and slow-test reporting are not configured; the test command is the same one used locally.

The release workflow (`.github/workflows/release.yml`) triggers on `v*.*.*` tags, calls the CI workflow, verifies
the tag matches the package version, builds with `uv build`, and publishes through PyPI trusted publishing.

## Reproduce locally

```sh
uv sync --locked --group dev
uv run pyflakes src tests
uv run pytest -q
```
