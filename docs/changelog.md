# Changelog

## 0.4.0 - 2026-12-23

### Added

- Skills are slash commands again: `/NAME` (or a `/NAME` in a message) tells the model to read that `SKILL.md`
  first. `disable-model-invocation: true` keeps a skill out of the model's context while leaving it as a slash
  command, and `user-invocable: false` keeps it out of slash commands while leaving it available to the model.

### Changed

- Model context windows and cached catalog metadata are now resolved per configured service; cached model lists and
  catalog data use schema v2 grouped by service, so older caches are ignored and rebuilt. Bundled model metadata was
  refreshed.
- `fhl acp` is enabled again and marked experimental.

## 0.3.0 - 2026-12-21

### Added

- Documentation site built with Zensical, deployed to GitHub Pages, with local
  `make docs` and `make docs-serve` targets.

### Changed

- `fhl acp` is disabled from the command line for now; the implementation is
  kept behind `ACP_ENABLED` in `src/fhl/cli.py`.
- The macOS CI job is advisory and no longer blocks the workflow.
- The footer no longer repeats the provider; `/status` names it instead.
- `AGENTS.md` and skill lookup searches every directory from the current folder up to `$HOME` when inside it,
  and stops at the repository root outside it.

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
