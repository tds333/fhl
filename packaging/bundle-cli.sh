#!/bin/sh
# Build a single-file standalone CLI executable for this OS/architecture. Never copy a developer's home,
# settings or credentials into the bundle.
set -eu
cd "$(dirname "$0")/.."
# Build the wheel first so the bundled metadata carries the version computed now rather than whatever
# stale editable install happens to live in the dev environment.
wheel_dir="$(mktemp -d)"
trap 'rm -rf "$wheel_dir"' EXIT
uv build --wheel -o "$wheel_dir"
wheel="$(ls "$wheel_dir"/fhl-*.whl)"
uv run --isolated --with pyinstaller --with "$wheel" pyinstaller --noconfirm --clean --onefile --name fhl \
  --distpath dist --workpath build/pyinstaller --specpath build/pyinstaller \
  --collect-all fhl --copy-metadata fhl --collect-all anthropic --collect-all prompt_toolkit --collect-all rich \
  --hidden-import fhl.__main__ packaging/bundle_entry.py
FHL_CONFIG_HOME="$(mktemp -d)" FHL_DATA_HOME="$(mktemp -d)" \
  FHL_CACHE_HOME="$(mktemp -d)" dist/fhl --version
