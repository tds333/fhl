# Changelog

## Unreleased

### Added

- Documentation site built with Zensical, deployed to GitHub Pages, with local
  `make docs` and `make docs-serve` targets.

### Changed

- `fhl acp` is disabled from the command line for now; the implementation is
  kept behind `ACP_ENABLED` in `src/fhl/cli.py`.
- The macOS CI job is advisory and no longer blocks the workflow.

### Fixed

- Backported fixes from FreeHand for TCP/WebSocket transport, authentication,
  snapshots, hooks, transcript export and the status line.

## 0.2.0 - 2026-12-20

### Added

- Installation instructions for installing from source and from PyPI.
- Test coverage reporting.

### Changed

- Removed unused web, workbench, terminal and model-icon code left over from
  the FreeHand spin-off.
- Removed the Pillow dependency; resizing large images now uses an installed
  command-line tool.
- Runtime and import cleanup, plus type and lint fixes.

## 0.1.0 - 2026-12-20

### Added

- Initial release of fhl: a command-line agent harness that leaves the
  decisions to the model.
