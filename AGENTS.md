# Rules for coding agents in this repository

FreeHand-lite (fhl) itself loads this file into the first message of a session started here. Other agents that read `AGENTS.md`
do the same.

## Commands

```bash
uv sync                                 # set up
uv run ruff check src tests          # lint; must print nothing
uv run ruff format src tests # format src and tests
uv run ty check src # type check src
uv run pytest -q tests/test_runtime.py -k <name>   # targeted test (fast: run this while iterating)
# Broad local check (pytest-xdist runs workers automatically):
uv run --no-sync pytest -q
```

While iterating locally, run `ruff check` and only the directly affected test file(s); leave the full cross-OS suite to
GitHub CI rather than running single-threaded `uv run pytest -q` after every edit.

When changing `src/fhl/runtime/`, verify stdlib-only Python 3.15 imports:

```bash
uv run --no-project --python 3.15 python -I -c \
  "import sys; sys.path.insert(0, 'src/fhl/runtime'); import agent, providers, auth, shellenv, wsclient, calltrace"
```

## Layout

- `src/fhl/runtime/`: the agent loop and providers. Standard library only, and it must import on Python 3.15,
  because it is copied into task containers. Do not add a dependency or syntax newer than Python 3.15.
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
- The version lives is get from tag and placed in metadata of package.
- Lines are at most 88 characters. Comments say why, not what.
- Never write credentials, tokens or the contents of `~/.config/fhl/auth.json` to a log, transcript or test fixture.
- Do not commit temporary debugging or reproduction artifacts (such as local `reproductions/` scripts or screenshots).
- After implementing a feature, verifying that tests pass, type check and lint is fine.
- Leave unrelated or pre-existing changes untouched unless explicitly asked to include them.
- Do not commit, push or tag unless asked.
