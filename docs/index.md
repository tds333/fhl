# fhl — FreeHand-Lite

A minimal command line agent harness that leaves the decisions to the model.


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

- [Usage](https://tds333.github.io/fhl/usage/): commands, providers, sessions, skills, MCP servers and headless runs
- [Configuration](https://tds333.github.io/fhl/config/): every setting in `~/.config/fhl/config.json`
- [Gateway](https://tds333.github.io/fhl/gateway/): one endpoint for several model families
- [Security model](https://tds333.github.io/fhl/security/): what fhl does with your permissions, and its limits
- [Running fhl in a container](https://tds333.github.io/fhl/container/): a sandbox for untrusted repositories
- [CI](https://tds333.github.io/fhl/ci/): what the test and release workflows run
- [Changelog](https://tds333.github.io/fhl/changelog/): release history
- FreeHand-Lite is a TUI-only spin-off from [FreeHand](https://github.com/microsoft/FreeHand).

## Development

Use the make commands; `make help` lists them.

```bash
make install
make test
```


## License

MIT
