# Rules for coding agents in this repository

FreeHand-lite (fhl) itself loads this file into the first message of a session started here. Other agents that read `AGENTS.md`
do the same.

## Commands

```bash
uv sync                                 # set up
uv run ruff check src              # lint source; tests excluded for now
uv run ruff format src             # format source
uv run ty check src                # type check source; tests excluded for now
uv run pytest -q tests/test_runtime.py -k <name>   # targeted test (fast: run this while iterating)
# Broad local check (pytest-xdist runs workers automatically):
uv run --no-sync pytest -q
```

While iterating locally, run `ruff check src` and only the directly affected test file(s); leave the full
cross-OS suite to GitHub CI rather than running single-threaded `uv run pytest -q` after every edit.

## Layout

- `src/fhl/runtime/`: the agent loop and providers. Python 3.15+.
- `src/fhl/`: the command line and the interactive interface (prompt_toolkit, rich), Python 3.15+.
- `packaging/`: PyInstaller entry point and script for the standalone `fhl` binary.
- `src/fhl/mcp.py`: the MCP client behind `fhl mcp`. Servers are reached from bash; they are never turned
  into tools of the model.
- `src/fhl/prompt.md`: the system prompt.
- `tests/`: offline tests. `fakes.py` and `fake_providers.py` script the model APIs; `repl_driver.py` drives the
  interactive interface in a pseudo-terminal.

## Rules

- What the model sees (`prompt.md`, the tool descriptions in `tool_specs`, the status line, harness notes, the
  first message's context block in `session.context_block`) is not changed as part of another task. Ask first.
- Do not add a feature that decides something for the model: no plan mode, todo tool, sub-agent tool, automatic
  compaction or approval prompt.
- A change in behaviour comes with a test. Never call a real model API from a test.
- The version comes from the Git tag and is recorded in the package metadata.
- New and changed lines should stay within 88 characters where practical; the existing tree is not uniformly
  formatted. Comments say why, not what.
- Never write credentials, tokens or the contents of `~/.config/fhl/auth.json` to a log, transcript or test fixture.
- Do not commit temporary debugging or reproduction artifacts (such as local `reproductions/` scripts or screenshots).
- After implementing a feature, verify that the tests pass and that type checks and lint are clean.
- Leave unrelated or pre-existing changes untouched unless explicitly asked to include them.
- Do not commit, push or tag unless asked.
