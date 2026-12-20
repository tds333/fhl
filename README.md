# fhl (FreeHand-Lite)

FreeHand-Lite is a TUI-only spin-off from [FreeHand](https://github.com/microsoft/FreeHand):
an agent harness that leaves the decisions to the model.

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

- [Usage](docs/usage.md)
- [Configuration](docs/config.md)
- [ACP](docs/acp.md)
- [Security](docs/security.md)

## Development

Use the make commands; `make help` lists them.

```bash
make install
make test
```

## License

MIT
