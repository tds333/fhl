# fhl FreeHand-Lite

[![Documentation](https://img.shields.io/badge/docs-github--pages-blue)](https://tds333.github.io/fhl/)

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

## Documentation

- [Usage](https://tds333.github.io/fhl/usage/)
- [Configuration](https://tds333.github.io/fhl/config/)
- [ACP](https://tds333.github.io/fhl/acp/)
- [Security](https://tds333.github.io/fhl/security/)

## Development

Use the make commands; `make help` lists them.

```bash
make install
make test
```

## License

MIT
