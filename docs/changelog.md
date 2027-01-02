# Changelog

## 0.15.0 - 2027-01-02

### Added

- `manual_skills` hides selected skills from the initial model skill list while keeping their slash commands.
- `/btw QUESTION` streams a temporary, tool-free answer from the completed conversation context without
  interrupting the current turn or adding to the transcript. Token usage and cost are shown separately.

### Changed

- Queued messages now look like user messages and are marked as waiting, so they don't blend into command output.
  Delivery is unchanged.
- Refreshed the bundled model metadata.

### Fixed

- Input history preserves literal `[Image #n]` text when it doesn't refer to an attachment.
- More provider context-overflow messages trigger the existing recovery path without treating rate limits
  or image-size errors as context overflow.
- Synced prices can match model names with configured gateway prefixes without borrowing another service's prices.
- Malformed stream events and usage no longer discard otherwise valid replies. If spending can't be determined,
  a configured cost cap stops further requests instead of treating the reply as free.

## 0.14.0 - 2026-12-31

### Added

- `/new FOLDER` starts a fresh session in another folder. `/fork FOLDER` (or `/branch FOLDER`) continues
  a copy of the conversation there without carrying over file checkpoints. Type `@` to browse folders.
- `/status` shows the session's working directory.
- `/compact` asks the current model to summarize older messages while keeping recent history, even when
  automatic compaction is off.

### Removed

- The `/clear` alias for `/new` was removed. Use `/new` to start a fresh session.

### Fixed

- After compaction, the resume notice, context meter and `/status` show estimated context usage instead of
  the previous request's token count until the next regular model request reports usage.

## 0.13.0 - 2026-12-30

### Changed

- Long-running terminal sessions continue checking for updates at most once a day.
- Each session keeps up to 100 file checkpoints. File history expires after 30 days of inactivity, and fhl
  automatically reclaims unused snapshots. `fhl gc --dry-run` previews cleanup.
- File snapshots now cover files up to 10 MiB, skip partial downloads and use a 100 MiB budget per turn.
- Headless turns record their messages and file checkpoints for later rewind.
- Tool calls and their results are saved during a turn, improving recovery after an interrupted process.

### Fixed

- Resuming a session by ID from another directory now uses the session's recorded folder for the interface,
  including `@` files, history, and `!` commands.
- Snapshots keep private copies of uncommitted content and borrowed trees that Git might prune.
  Restores verify and materialize saved content before changing files; missing content stops undo or
  rewind without changing files or dropping checkpoints.
- Retry budget validation now accepts zero and fractional seconds and rejects negative or nonfinite values.
- The context meter now uses the new model's context window as soon as you switch models, even after a context
  edit or compaction.
- Context exhaustion no longer executes partial tool calls; HTTP 413 byte limits are reported without needless compaction.
- Avoid retries for exhausted credits and context overflow, and handle malformed Chat tool-call streams more safely.
- Include upstream costs in OpenRouter bring-your-own-key accounting and match provider hostnames by domain.
- Concurrent credential writes use separate temporary files, and the browser no longer reports sign-in before it is saved.
- `/undo` reports snapshot check failures without dropping the checkpoint.
- ChatGPT sign-ins and service preset API keys are no longer sent to custom `api_base` addresses.
- Anthropic certificate errors fail fast instead of retrying indefinitely.
- Corrupt `auth.json`, transcripts, session metadata and snapshot indexes recover or fail cleanly instead of crashing.
- Forked sessions copy their tool outputs and keep them readable after the original session is removed.
- MCP daemons survive client timeouts and the HTTP client reports malformed responses cleanly.
- Invalid `--resume` IDs exit with an error, `!command` failures no longer crash the interface, and `fhl check`
  respects the configured authentication mode.
- History keeps pasted placeholders expanded and reloads after `/resume` switches folders.
- Long reasoning titles in `/thinking full` keep their indentation when wrapped.

## 0.12.0 - 2026-12-30

### Added

- `--trust` loads project instructions and skills for a new interactive or `fhl run` session without saving folder trust.

### Changed

- `fhl --provider KEY` and `fhl run --provider KEY TASK` select a saved connection for a new session without
  changing the default. `KEY` is a connection key, not an API format.
- **Breaking:** Interactive startup no longer accepts `--api-format`, `--api-base` or `--api-key-env`.
  Use `fhl login` to save a connection, then select it with `--provider`. `fhl run` still accepts the API flags.
- **Breaking:** Use `--fork` instead of the removed `--fork-session` alias.
- Bundled model metadata was refreshed.

### Fixed

- `/status` shows the credentials in use and reports the active account correctly after switching connections.

## 0.11.0 - 2026-12-28

### Changed

- **Breaking:** Replace `--provider` with `--api-format` in commands and scripts. It selects the API protocol, not the service provider.
- **Breaking:** `fhl login` and `fhl logout` now use `--api-key-env` instead of `--key-env`, matching the main CLI option.
- Renamed the `provider` key to `api_format` in settings, saved connections and sessions. Existing files still work
  and use the new key when saved.
- Clarified the distinction between providers, connections and API formats in the documentation and command help.
- `/provider` now lists only saved connections from `config.json`; `fhl login` and `/login` create or update the
  connection for the chosen provider and switch to it.
- Services that read the same `api_key_env` (such as `kimi` and `kimi-cn`) can share one saved API key.
- `fhl logout` and `/logout` keep a saved API key while a saved connection still references it.
- `/login` sets up Ollama, LM Studio, or another local server or gateway as a saved connection, asking for the
  address, API format, model and API key variable instead of only pointing to the documentation.
- `fhl login` accepts `--api-base`, `--api-format`, `--model` and `--name` to create a custom server or gateway
  connection; `/login` asks for the connection name there.
- New connections use readable keys in `config.json`: the service name (`kimi`, `kimi-cn`), the connection name
  when it is a valid key (`--name work`), or a slug of the name or address for custom servers, instead of a random
  identifier.
- `fhl logout <connection>` accepts any saved connection key or name and removes it, deleting its API key only when
  no other connection still uses it (same for `/logout`). `fhl logout` without an argument now lists what can be
  removed instead of signing out of ChatGPT; use `fhl logout chatgpt` to sign out.
- `fhl login` without a service now lists the available sign-ins, services and custom-server flags instead of
  starting the ChatGPT sign-in; use `fhl login chatgpt` for the ChatGPT sign-in.
- OpenCode Zen now uses `OPENCODE_API_KEY`, the same key as OpenCode Go; new logins no longer create
  `OPENCODE_ZEN_API_KEY`, and the separate key-copy step is gone. If you used only
  `OPENCODE_ZEN_API_KEY`, rename the environment variable to `OPENCODE_API_KEY` or run `fhl login opencode-zen`
  to save your key again.

## 0.10.0 - 2026-12-28

### Added

- HTTP MCP servers can sign in with OAuth automatically or with `fhl mcp login`; `fhl mcp logout` forgets the sign-in.
- Opt-in `persistent` effort runs supported OpenAI Responses tasks for up to 24 hours and may cost substantially more.
- The `on_session_end` lifecycle hook runs when a session ends.

### Changed

- Interactive sessions check for new releases and refresh the model catalog in the background; both can be disabled.
- The model picker shows standard prices, and bundled model metadata was refreshed.
- `@` path completion supports absolute paths and paths outside the project via `../`.
- Undo preserves later, non-conflicting edits and asks before overwriting conflicts.
- Headless JSON runs report structured errors for startup failures.

### Fixed

- Transcript edits, compaction recovery, and exports preserve the right history, tool results, and images after rewinds
  or rejected requests.
- Snapshot handling protects ignored files and nested repositories and keeps checkpoints safe across interrupted writes.
- Mouse selection handles wide characters and copying more reliably.

## 0.9.0 - 2026-12-27

### Added

- `/provider` now offers ready-to-use built-in presets that have available credentials; choosing one saves it as a
  connection and switches to it. This includes sign-in and API-key presets.

### Changed

- Switching connections now refreshes session account settings, including gateway accounts.
- Package metadata links now point to the documentation site and its changelog.

### Fixed

- A ChatGPT sign-in now satisfies credential checks for the OpenAI Responses endpoint without an API key.
- Keyless connections no longer get isolated API-key variables; switching to keyless authentication removes an
  unused isolated key without deleting keys shared by other connections.

## 0.8.0 - 2026-12-27

### Added

- `fhl run TASK` runs one task without the interactive UI, with activity on stderr and the final summary on
  stdout; `--json` prints one JSON event per line.

### Changed

- Bundled model metadata was refreshed.
- Headless runs start faster: the command line and headless renderer import interactive modules only when they
  are used, and bundled model metadata is loaded once per process.
- The exit line shown when leaving a session is shorter and gives `fhl --resume <id>`.
- The `/review` skill now recommends choosing a higher effort for the reviewer instead of a particular model tier.

### Removed

- The `-p`/`--print` flag and the top-level `--json` flag; use `fhl run TASK` and `fhl run --json` instead.
- The interactive custom status line (`status_line` or `footer_command` in `config.json`); the model's per-turn
  status note (`status_line` in a session's `session_config.json`) is unchanged.

## 0.7.0 - 2026-12-26

### Added

- `disabled_skills` in `~/.config/fhl/config.json` hides skills by name from the model's context and the `/`
  commands; each new session copies the list into its `session_config.json`, where editing it changes that session
  only.
- `/subagent` is a bundled skill that delegates work to a fresh headless `fhl -p` process.
- `/fhl-config` is a bundled skill that helps with settings in `~/.config/fhl/config.json` and points to the
  `docs/config.md` reference.
- `fhl skills --sync` copies the bundled skills into `$FHL_DATA_HOME/skills/` and exits.
- Skills complete after `/` in the middle of a message, not only at the start.

### Changed

- A session's own settings file is now `session_config.json`; older sessions keep loading `config.json`, and
  writing a setting saves the new name.
- `/init` and `/review` are bundled skills copied to `$FHL_DATA_HOME/skills/` when a session starts and kept up to
  date; your own skill of the same name in `~/.agents/skills/` overrides the bundled one. `/review` now dispatches
  a fresh headless fhl reviewer with a bundled code-reviewer brief instead of reviewing the changes inline.
- Model API request bodies above a size threshold are gzip-compressed when the endpoint supports it, with a
  one-time fallback to plain JSON when it does not.
- OpenAI-compatible chat requests send the session id as `prompt_cache_key` to improve prompt caching.
- Bundled model metadata was refreshed.

### Fixed

- Working directory handling is consistent across snapshots, relative paths and tool and image paths, including
  sessions started from another directory or a worktree.

## 0.6.0 - 2026-12-25

### Added

- Shell completion for `!` and `!!` commands: Tab completes command names, file paths and environment variables in
  the word at the cursor, preserving shell quoting.
- `F1` shows or hides the shortcut list (`?` does the same while the input is empty); the help stays open while you
  type and after a command runs.
- The model picker shows display names from the service's model list or the model catalog and accepts either a name
  or a model ID.
- `fhl doctor -v` shows where this folder's instructions and skills come from, including which are left out.

### Changed

- Your own instructions and skills are now read only from `~/.agents/AGENTS.md` and `~/.agents/skills/`, not from
  `~/.config/fhl/`; move any files you keep there. `.agents/AGENTS.md` is also read in a trusted project where a
  directory has no `AGENTS.md` (after any `instruction_fallbacks`).
- The Anthropic provider now uses fhl's own HTTP/SSE client; the `anthropic` package is no longer a
  dependency, so installs and the standalone bundle are smaller.
- Bundled model metadata was refreshed.
- The WebSocket connection used by the Responses provider is kept between calls and reopened once when an idle
  connection has died; HTTP proxy CONNECT tunnels are pooled too.
- `!` and `!!` commands run in the same shell as the model's bash tool (`bash -c`, or `sh -c` when bash is not
  installed), and their output streams live while they run.
- Commands across the model calls of one run share one activity summary; `Ctrl-O` expands or folds all command
  output, including your own `!` commands, and commands that fail show up to three failures with an overflow line.
- A reply without tool calls no longer waits for the file snapshot to finish before it is shown or the turn
  ends; snapshot diffing is skipped for such turns.

### Fixed

- Command output no longer flickers or redraws completed or failed commands as later output grows; expanded output
  follows a running command only when it grows.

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
