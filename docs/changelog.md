# Changelog

## Unreleased

### Changed

- Your own instructions and skills are now read only from `~/.agents/AGENTS.md` and `~/.agents/skills/`, not from
  `~/.config/fhl/`; move any files you keep there. `.agents/AGENTS.md` is also read in a trusted project where a
  directory has no `AGENTS.md` (after any `instruction_fallbacks`).
- The Anthropic provider now uses fhl's own HTTP/SSE client; the `anthropic` package is no longer a
  dependency, so installs and the standalone bundle are smaller.
- Bundled model metadata was refreshed.
- A reply without tool calls no longer waits for the file snapshot to finish before it is shown or the turn
  ends; snapshot diffing is skipped for such turns.

### Removed

- `fhl acp`, the session MCP bridge used by ACP clients, and the ACP-only programmatic controller were removed.
  Interactive sessions, headless `fhl -p`, and configured MCP servers are unchanged.

## 0.5.0 - 2026-12-24

### Changed

- Model API and sign-in HTTP connections are now pooled and reused across calls, including between turns; idle
  connections are kept for up to five minutes.
- Service-scoped pricing metadata is loaded once per process instead of re-read on every model call.
- The model's bash tool runs commands with `bash -c` instead of `bash -lc`, so login profiles are not sourced for
  every command; it falls back to POSIX `sh -c` when bash is not installed. The first message's context names
  your login shell separately from the shell that runs commands.
- Hooks are read from `config.json` once when a session starts instead of on every command; changes to hook
  configuration take effect in new sessions.
- Status and activity lines keep fixed layout as labels, timers, token counts, and command output change.

### Fixed

- Terminal output no longer flickers or jumps when a short command finishes, while `!` command output arrives, or
  when streamed command output grows and shrinks.
- Socket tracking for cancellation and stall handling now follows the socket doing the I/O on reused HTTPS
  connections and proxy tunnels.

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
