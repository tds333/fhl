# Rules for coding agents in this repository

FreeHand-lite (fhl) itself loads this file into the first message of a session started here. Other agents that read `AGENTS.md`
do the same.

## Commands

```bash
uv sync                                 # set up
uvx ruff check src tests        # lint source and tests
uvx ruff format src tests       # format source and tests
uvx ty check src tests          # type check source and tests
uv run pytest -q tests/test_runtime.py -k <name>   # targeted test (fast: run this while iterating)
# Broad local check (pytest-xdist runs workers automatically):
uv run --no-sync pytest -q
```

While iterating locally, run `uvx ruff check src tests` and only the directly affected test file(s); leave the full
parallel suite to GitHub CI rather than running `uv run pytest -q` after every edit.

## Layout

- `src/fhl/runtime/`: the agent loop and providers. Python 3.15+.
- `src/fhl/`: the command line and the interactive interface (prompt_toolkit, rich), Python 3.15+.
- `packaging/`: PyInstaller entry point and script for the standalone `fhl` binary.
- `src/fhl/mcp.py`: the MCP client behind `fhl mcp`. Servers are reached from bash; they are never turned
  into tools of the model.
- `src/fhl/data/prompt.md`: the system prompt.
- `tests/`: offline tests. `fakes.py` and `fake_providers.py` script the model APIs; `repl_driver.py` drives the
  interactive interface in a pseudo-terminal.

## Rules

- What the model sees (`prompt.md`, the tool descriptions in `tool_specs`, the status line, harness notes, the
  first message's context block in `session.context_block`) is not changed as part of another task. Ask first.
- Do not add a feature that decides something for the model: no plan mode, todo tool, sub-agent tool, automatic
  compaction or approval prompt.
- A change in behaviour comes with a test. Never call a real model API from a test.
- The version comes from the Git tag and is recorded in the package metadata.
- Format `src` and `tests` with `uvx ruff format src tests` (line length 120, configured in `pyproject.toml`). Keep formatting-only
  changes separate from behavioural changes when practical. Comments say why, not what.
- Never write credentials, tokens or the contents of `~/.config/fhl/auth.json` to a log, transcript or test fixture.
- Do not commit temporary debugging or reproduction artifacts (such as local `reproductions/` scripts or screenshots).
- After implementing a feature, verify that the tests pass and that type checks and lint are clean.
- Leave unrelated or pre-existing changes untouched unless explicitly asked to include them.
- Do not commit, push or tag unless asked.
- Keep test coverage `make test-cov` at 100%.
