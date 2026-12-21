# fhl — FreeHand-Lite

A command line agent harness that leaves the decisions to the model.

FreeHand-Lite is a TUI-only spin-off from [FreeHand](https://github.com/microsoft/FreeHand).

## Installation

Install it from the GitHub source:

```bash
curl -LsSf https://raw.githubusercontent.com/tds333/fhl/main/install.sh | sh
```

The script installs [uv](https://docs.astral.sh/uv/) if needed and uses it to install
fhl with Python 3.15.

Or, with [uv](https://docs.astral.sh/uv/) already installed, install the latest
release from PyPI:

```bash
uv tool install --upgrade fhl
```

## Start here

- [Usage](usage.md): commands, providers, sessions, skills, MCP servers and headless runs
- [Configuration](config.md): every setting in `~/.config/fhl/config.json`
- [Gateway](gateway.md): one endpoint for several model families
- [Security model](security.md): what fhl does with your permissions, and its limits
- [Running fhl in a container](container.md): a sandbox for untrusted repositories
- [ACP](acp.md): fhl in an editor or another client
- [CI](ci.md): what the test and release workflows run
