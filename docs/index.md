# fhl — FreeHand-Lite

A minimal command line agent harness that leaves the decisions to the model.


## Description

FreeHand Lite gives a frontier model a runtime description of about 200 words,
one bash tool, and control over its own context.
Against other tools like Codex, Claude Code, Gemini CLI, OpenCode, Pi and DeepSeek Harness,
it mostly consumes less tokens and is faster.

It has no complicated plugin mechanism or multiple tools, configure it for your own needs
with using Skills and AGENTS.md.

Use it with a frontier model. Freehand leaves the decisions to the model, so it pays off when
the model can make them well: with weaker models, traditional harnesses still do better.

## Installation

Install the latest release from PyPI:

```bash
curl -LsSf https://raw.githubusercontent.com/tds333/fhl/main/install.sh | sh
```

The script installs [uv](https://docs.astral.sh/uv/) if needed and uses it to install
fhl with Python 3.15.

Or, with [uv](https://docs.astral.sh/uv/) already installed:

```bash
uv tool install --upgrade fhl
```

Set `FHL_INSTALL_SPEC` to install something else, such as the GitHub source
(`git+https://github.com/tds333/fhl`) or a local checkout.

## Start here

- [Usage](https://tds333.github.io/fhl/usage/): commands, providers, sessions, skills, MCP servers and headless runs
- [Configuration](https://tds333.github.io/fhl/config/): every setting in `~/.config/fhl/config.json`
- [Gateway](https://tds333.github.io/fhl/gateway/): one endpoint for several model families
- [Security model](https://tds333.github.io/fhl/security/): what fhl does with your permissions, and its limits
- [Running fhl in a container](https://tds333.github.io/fhl/container/): a sandbox for untrusted repositories
- [CI](https://tds333.github.io/fhl/ci/): what the test and release workflows run
- [Changelog](https://tds333.github.io/fhl/changelog/): release history

## Development

Use the make commands; `make help` lists them.

```bash
make install
make test
```


Source: [github.com/tds333/fhl](https://github.com/tds333/fhl)
