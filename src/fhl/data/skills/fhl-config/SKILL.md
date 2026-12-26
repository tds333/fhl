---
name: fhl-config
description: Help with fhl settings in ~/.config/fhl/config.json
disable-model-invocation: false
---

# fhl configuration

Help the person change fhl's user settings. The complete reference is `config.md` next to this file (a bundled copy
of `docs/config.md` in the fhl repository, https://github.com/tds333/fhl/blob/main/docs/config.md); read the relevant
section before answering questions about a key's values, default or scope instead of guessing.

- Settings live in `~/.config/fhl/config.json` (or `$FHL_CONFIG_HOME/config.json`; `config.md` lists the XDG
  overrides): one JSON object, every key optional. Show the current file before changing it, keep the keys you are
  not changing, and leave valid JSON; invalid JSON stops fhl at startup.
- The same directory's `auth.json` holds credentials (written by `fhl login`). Never copy secrets into
  `config.json`, a reply or a log; use `api_key_env` for keys kept in the environment.
- Tell the person to use the slash commands that write settings for them (`/model`, `/effort`, `/thinking`,
  `/theme`, `/vim`, `/mouse`) where they fit, and `fhl mcp add` for MCP servers; edit `config.json` for the rest.
- Changes apply to new sessions; a running session keeps its saved configuration. To change one session only, edit
  `session_config.json` in its directory (`$FHL_DATA_HOME/sessions/<id>/session_config.json`, usually
  `~/.local/share/fhl/sessions/<id>/session_config.json`); see "A session's own `session_config.json`" in
  `config.md` next to this file.
- `projects` records trust per folder, `disabled_skills` hides skills by name and is copied into new sessions, and
  hooks, environment policy and instruction fallbacks are user-only settings. There is no project config file.

Relative links in `config.md` such as `gateway.md` or `usage.md` refer to sibling documentation in the fhl
repository (https://github.com/tds333/fhl/blob/main/docs/), not files next to this skill.
