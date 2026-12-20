# fhl (FreeHand-lite)

FreeHand-lite is a TUI-only clone of [FreeHand](https://github.com/microsoft/FreeHand):
an agent harness that leaves the decisions to the model.

This project is a work in progress. The interface is being reduced to the
terminal UI only.

## Development

```bash
uv sync
uv run pytest -q tests/test_runtime.py -k <name>
uv run ruff check src tests
uv run ty check src
```

The version is derived only from the git tag by `uv-dynamic-versioning` and read from the package metadata.

## License

MIT
