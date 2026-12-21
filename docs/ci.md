# CI

The entry point is [CI](https://github.com/tds333/fhl/blob/main/.github/workflows/ci.yml). It runs on pull requests, pushes to `main`, and when called
by the release workflow. The separate docs workflow (`.github/workflows/docs.yml`) builds the site with Zensical
and deploys it to GitHub Pages on pushes to `main` and `docs`.

## What runs

| Check | Coverage |
| --- | --- |
| Test | `uv sync --locked --group dev` and `pytest -q` on Ubuntu (macOS disabled for now) |

The macOS leg is kept in the matrix but commented out while GitHub's macOS runners are unreliable. When
re-enabled it stays advisory: `continue-on-error` keeps a macOS failure (or a job that cannot start) from
failing the workflow or blocking the release publish.

`pytest-xdist` runs tests in parallel by default (`-n auto`); pass `-n 0` when debugging one process.
JUnit and slow-test reporting are not configured; the test command is the same one used locally.

The release workflow (`.github/workflows/release.yml`) triggers on `v*.*.*` tags, calls the CI workflow, verifies
the tag matches the package version, builds with `uv build`, and publishes through PyPI trusted publishing.

## Reproduce locally

```sh
uv sync --locked --group dev
uvx ruff check src tests
uvx ty check src tests
uv run --no-sync pytest -q
```
