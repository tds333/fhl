#!/bin/sh
# Build a single-file standalone CLI executable for this OS/architecture. Never copy a developer's home,
# settings or credentials into the bundle.
set -eu
cd "$(dirname "$0")/.."
uv run --with pyinstaller pyinstaller --noconfirm --clean --onefile --name fhl \
  --distpath dist --workpath build/pyinstaller --specpath build/pyinstaller \
  --collect-all fhl --copy-metadata fhl --collect-all anthropic --collect-all prompt_toolkit --collect-all rich \
  --hidden-import fhl.terminal_child --hidden-import fhl.__main__ packaging/bundle_entry.py
FHL_CONFIG_HOME="$(mktemp -d)" FHL_DATA_HOME="$(mktemp -d)" \
  FHL_CACHE_HOME="$(mktemp -d)" dist/fhl --version
