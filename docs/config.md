# Configuration

fhl keeps user configuration under `~/.config/fhl/` (or `$XDG_CONFIG_HOME/fhl`, `$FHL_CONFIG_HOME`), runtime
data under `~/.local/share/fhl/` (or `$XDG_DATA_HOME/fhl`, `$FHL_DATA_HOME`) and caches under `~/.cache/fhl/`
(or `$XDG_CACHE_HOME/fhl`, `$FHL_CACHE_HOME`).

| Path | Contents |
|---|---|
| `~/.config/fhl/config.json` | your settings: the defaults of new sessions, and how the interface looks |
| `~/.config/fhl/auth.json` | credentials (mode 0600): the ChatGPT sign-in and API keys saved with `fhl login` |
| `~/.agents/AGENTS.md` | your own instructions, given to the model at the start of every session |
| `~/.agents/skills/` | your skills (see [Skills](usage.md#skills)) |
| `~/.cache/fhl/models.json` | cached model lists and catalog metadata, grouped by service |
| `~/.local/share/fhl/sessions/` | one directory per session |
| `~/.local/share/fhl/workspaces/` | persistent working directories for No project sessions; kept when conversations are deleted |
| `~/.local/share/fhl/history` | what you typed, for the up arrow |
| `~/.local/share/fhl/skills/` | bundled skills copied here when a session starts or `fhl skills --sync` runs (kept up to date; your own skills go in `~/.agents/skills/`) |

## `config.json`

One JSON object. Every key is optional. Slash commands write some of them (`/model`, `/effort`, `/theme`,
`/thinking`), and so does the question about trusting a folder.

A file that is not valid JSON stops fhl at startup with the line and column of the mistake. It is never
replaced by defaults and never written over.

### Model and API format

| Key | Values | Default | Meaning |
|---|---|---|---|
| `api_format` | `openai-responses`, `anthropic`, `openai-chat` | OpenCode Go or Zen (`openai-chat`) when unset | the API format for new sessions; `fhl run --api-format` overrides it for one task |
| `model` | a model name | `deepseek-v4.1-flash` for the default OpenCode services, `gpt-6.1-sol` for OpenAI Responses, or `claude-opus-5-5` with `anthropic` | written by `/model`; `--model` overrides it |
| `reasoning_effort` | `none`, `low`, `medium`, `high`, `xhigh`, `max`, `persistent` | `high` | `none` turns thinking off where the model allows it; `persistent` is the opt-in long-running mode; written by `/effort`; `--effort` overrides it |
| `service_tier` | a tier name or `null` | none | `openai-responses` only: explicit processing tier; unset omits it |
| `api_base` | a URL | the provider's own | final API URL (no redirects); OpenAI URLs include `/v1` |
| `api_key_env` | a variable name | the provider's own, at its own address | which key signs requests (see below) |
| `auth` | `auto`, `chatgpt`, `api_key`, `none` | `auto` | `auto` uses the ChatGPT sign-in when there is one, else the key |
| `request_extra` | an object | none | `openai-chat` only: extra fields for every request |
| `send_reasoning` | `auto`, `true`, `false` | `auto` | `openai-chat` only: send earlier reasoning back where the model expects it; `auto` follows the service and model |
| `max_output_tokens` | tokens or `null` | none | cap on output tokens per model call; not sent with a ChatGPT sign-in |
| `context_window` | tokens or `null` | model metadata for the configured service | the model's context window shown in the footer and used for compaction |
| `image_max_bytes` | bytes, 1024–4000000 | `4000000` | largest image message; pasted or dropped images over it are resized |
| `model_options` | object | none | per-model overrides keyed by exact model ID: `context_window`, `max_output_tokens`, `image_max_bytes`, `reasoning_effort`, `request_extra`, `service_tier` |
| `mid_turn_steering` | `auto`, `true`, `false` | `auto` | send a message typed while the model works into its running response (Responses WebSocket mode); `auto`: the GPT-6 family at `api.openai.com`, in interactive sessions (see [usage](usage.md#steering-a-running-response)) |
| `bash_timeout_s` | seconds | `120` | how long a command runs when the model does not say |
| `cache_keepalive_s` | seconds | `240` | Anthropic cache refresh interval during commands; `0` or `null` disables it |
| `cache_keepalive_max` | count or `null` | `null` | optional cap on refreshes per command |
| `request_max_retries` | 0–100 | `4` | retries for HTTP 5xx and failed request connections |
| `stream_max_retries` | 0–100 | `5` | retries for interrupted responses, per transport |
| `unbounded_connection_retries` | boolean | `true` | keep waiting for a lost remote network until stopped |
| `stream_idle_timeout_ms` | milliseconds | `300000` | timeout waiting for response data; a connection that sends only keep-alives gets four times as long |
| `retry_budget_s` | nonnegative seconds (fractions allowed) or `null` | `null` | optional cap on accumulated retry waits, excluding request time |
| `gateway` | an object | none | one service for several model families: see [gateway.md](gateway.md) |
| `mcp_servers` | `{"<name>": {...}}` | none | MCP servers, written by `fhl mcp add`: see [MCP servers](usage.md#mcp-servers) |

In `config.json` and saved connections, fhl still reads the old `provider` key. If both keys are present,
`api_format` wins. The next settings save writes only `api_format`.

Saved connections live under `connections` in `config.json`. Their keys are readable: `fhl login kimi` saves
`connections.kimi`, `fhl login kimi-cn` saves `connections.kimi-cn`. Custom servers use the connection name as the
key when it is valid (`--name work` saves `connections.work`), and otherwise a slug of the name or address (for
example `localhost-11434`). `fhl logout` without arguments lists saved connections, the ChatGPT
sign-in and unreferenced keys without removing them; `fhl logout <key or name>` (or `/logout`) removes the chosen
connection and deletes its API key only when no other saved connection still uses it.

Use `fhl --provider work` or `fhl run --provider work TASK` to select `connections.work` for a new session
without changing the default. Use the exact key, not the display name. To switch the current session and change
the default, use `/provider`.

For a one-off task, `fhl run` also accepts `--api-format`, `--api-base` and `--api-key-env` instead of `--provider`.
When you select a different API format, the run does not inherit `model`, `api_base`, `api_key_env`, `auth`,
`request_extra` or `service_tier` from the default connection.

### Responses processing tier

`service_tier` sets a processing tier for an OpenAI Responses connection, independently of model and reasoning
effort. Unset or `null` omits the request field; it is not the same as explicitly setting the default tier. A
per-model `service_tier` in `model_options` overrides the connection's tier; an absent or `null` per-model value
inherits it. New sessions take defaults from `~/.config/fhl/config.json`; existing sessions keep their saved
configuration.

Set this in `~/.config/fhl/config.json` for new sessions, or in a session's `session_config.json` before resuming it:

```json
{
  "api_format": "openai-responses",
  "service_tier": "priority"
}
```

Unset or `null` omits `service_tier`; an explicit value is sent unchanged, including over WebSocket transport.
fhl does not change model, effort or authentication, silently downgrade the tier, or retry a rejected tier
without it. The service decides availability and actual processing; requesting a tier does not guarantee it is used.
`request_extra` remains Chat Completions only; this setting does not add a tier to Chat or Anthropic requests.

Authentication differences (official documentation checked 2026-12-03; no live inference probe):

- **OpenAI API key:** [Fast mode](https://developers.openai.com/api/docs/guides/fast-mode) documents both
  `priority` and `fast` on supported models, at a per-token premium over Standard. The
  [Responses reference](https://developers.openai.com/api/reference/resources/responses/methods/create) also lists
  `auto`, `default`, `flex`, `scale` and `ultrafast`; access and availability vary. With no tier supplied, OpenAI uses
  project defaults, which may themselves enable Fast mode. Its response can report a different actual tier, for
  example `default` after a service-side downgrade. fhl's local token-cost estimates are not a tier-aware bill.
- **ChatGPT sign-in:** uses the same public Responses endpoint but draws on ChatGPT plan usage, not API-key billing.
  The [plan API requirements](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations)
  require `store: false` and `stream: true`, and reject fields such as `max_output_tokens`; fhl preserves these
  restrictions. They do not list `service_tier` as unsupported, but do not explicitly confirm `priority` availability
  or its plan-usage treatment either. **Priority on ChatGPT plans is unconfirmed**, not implied by API-key support.
  fhl forwards an explicitly chosen tier with either authentication method and surfaces any service rejection;
  it never falls back to an API key to obtain a tier. Leave it unspecified if unsure.
- **Compatible Responses services:** support and pricing are defined by that service. Saved tier names not in the
  dropdown are preserved; fhl does not maintain a model-specific tier allowlist.

### Retries and recovery

Requests use exponential backoff starting at 200 ms with ±10% jitter. Server `Retry-After` seconds or HTTP dates
are respected without shortening a long delay. After HTTP retries, only server advice permits another batch of
5xx requests. Typed rate limits and interrupted streams use the stream retry count; quota, authentication and
invalid-request errors stop. An expired ChatGPT access token is refreshed once.

When a remote connection cannot be established, the default is to keep the turn alive: after request retries,
wait 5, 10, 20, 40, then 60 seconds between new batches. Stop interrupts the wait immediately. Set
`unbounded_connection_retries` to `false` for bounded unattended runs. A refused local endpoint stops after
three attempts so the missing server can be fixed. A configured `retry_budget_s`, including an older session's
300-second default, remains an additional cap on waits; it is not a wall-clock deadline. Existing sessions keep
their saved configuration; new sessions take defaults from `~/.config/fhl/config.json`.

WebSocket failures can fall back to HTTPS; fhl announces the switch. The terminal shows retry counts, waits and
diagnostics, and reconnections restore the live retry state. Failed streamed blocks are removed together before a
new attempt; completed tool results stay. Final errors keep the provider's details. Rewinding and sending the message
again retries it; files stay.

### Reasoning effort

For providers with an effort field, fhl sends the selected `reasoning_effort` unchanged. It does not
upgrade or downgrade levels to fit a model. An unsupported level can return a provider error; choose a supported
level explicitly. Provider-specific field names still differ. Models with only a thinking on/off switch do not
have a numeric or named effort control. For Chat Completions, `request_extra` remains an explicit wire override.

For `gpt-6.3-astra` on the OpenAI Responses API with an API key, `persistent` runs a task for up to 24 hours and
may cost substantially more. It sends the hosted clock and a 24-hour deadline instead of `reasoning.effort`; tool
continuations replay the original cutoff. It is not supported with a ChatGPT sign-in, a gateway, or a custom
endpoint. Switch back with `/effort high`.

### Progress updates

Interactive sessions give brief progress updates by default: one short sentence before the first tool call, then
meaningful updates at findings, changes of direction or blockers, without narrating internal deliberation. The extra
instructions, messages and reminders use a few more tokens. Set `"progress_updates": false` in
`~/.config/fhl/config.json` for new sessions, or in a session's `session_config.json` before resuming it, to turn it off.
Headless runs (`fhl run`) and runs of the bare runtime leave it off unless their config sets it. A change to a working
session's `session_config.json` takes effect after its current turn. Sessions created before it became the default keep it off
until it is turned on.

When enabled, the runtime also adds a reminder to an existing continuation request after five consecutive responses
without assistant text, or after at least one such response and 60 seconds without an update. A reminder re-arms both
thresholds; at most three are sent until the next assistant update. Each user turn starts fresh. Tool output and
reasoning do not count as progress reports. Reminders do not start extra model calls, interrupt running tools or
force the model to continue after a final reply. A long-running tool can delay the next opportunity to remind it.

The bash tool's schema always has a required `description` string, whether or not progress updates are on: a
brief, user-facing title in the person's language. The field asks for clear active voice, no repeated command text,
flags or paths, brief descriptions for simple commands and enough context for pipes or unfamiliar options. The
terminal shows it during execution. Older calls without a description still fall back to Working or the
actual command. Inside expanded work, each step also uses the description as its title; opening that step
reveals the full original command and output. Described steps start collapsed; failures still open automatically.
The description never participates in command execution. The latest description stays visible between commands
and model calls until a new description replaces it or the turn ends, so fast commands do not make it flash back
to Working.
No extra inference request is needed, and no reasoning summary is required.

When disabled, neither the extra prompt nor new reminders are added; earlier conversation history is left intact.

### Optional context compaction

Context remains model-managed by default: fhl does not summarize or remove history on a schedule. The one
exception is a last-resort fallback, described below, for a context that would no longer fit the model's window.
To opt into rolling automatic summaries, add this object to `~/.config/fhl/config.json` for new sessions:

```json
{
  "compaction": {
    "enabled": true,
    "threshold_tokens": 100000,
    "reserve_tokens": 16384,
    "keep_recent_tokens": 20000
  }
}
```

| Key inside `compaction` | Default | Meaning |
|---|---|---|
| `enabled` | `false` | opt into automatic summaries; `false` preserves model-managed context |
| `threshold_tokens` | `null` | fixed absolute token threshold; `null` uses the model window minus reserve |
| `reserve_tokens` | `16384` | headroom below the model's context window, not the summary's output length |
| `keep_recent_tokens` | `20000` | recent tokens retained, rounded to safe message boundaries |
| `model_overrides` | `{}` | token-budget overrides keyed by exact `api_format/model`, e.g. `anthropic/claude-opus-5-5` |

When a context window is known, the effective threshold is the smaller of `threshold_tokens` and
`context_window - reserve_tokens`. Without a known window, set an explicit threshold. The check runs before
ordinary model requests; it triggers when context **exceeds** the threshold, not at a fixed percentage. The last
successful request's token usage plus estimates for subsequent messages is preferred; after edits or a model
switch, fhl falls back to approximate character-based counting. This is not a precise tokenizer or a
hard upper bound, especially for images and non-English text. Use enough headroom for your workload.

The current model and provider generate a structured summary of older messages, updating any previous summary.
Recent messages keep their native API format and tool calls stay with their results. For Anthropic Messages,
fhl omits thinking and redacted thinking blocks tied to the replaced history from the active conversation.
If a long task must be split, its early messages get a separate summary. The summarizer has no
tools and cannot receive live steering; messages typed during it remain queued for the task. This works with
Responses, Anthropic Messages and Chat Completions, including compatible gateways; it does not use a provider's
native compact endpoint or automatically select a different model.

**Fallback.** While `enabled` is `false`, fhl still summarizes the same way as a last resort, but only when
the context exceeds the model's window less `reserve_tokens` (`threshold_tokens` is ignored; without a known window,
only an overflow error triggers it), or when the service reports an overflow. A turn that reaches that point would
otherwise end as *context full*; a model that keeps its own context short never reaches it. Small models with short
windows are the case it is for.

Summaries are **lossy** and incur additional model usage, included in normal totals and marked as `compaction`
in the model-call journal. Thinking blocks are excluded from summary input; each older tool result is limited
to its first 2,000 characters. File paths and operations are retained through the summary, not inferred from
arbitrary shell commands. Unsuccessful, refused, incomplete, non-shrinking or cancelled summaries do not replace
the original context. With compaction enabled, a context-overflow error can trigger one compaction and retry;
a sole oversized message or history with no safe removable prefix can still overflow. If the service rejects the
compacted history as invalid, fhl restores the pre-compaction conversation and stops the turn rather than
paying to summarize it again.

Before replacement, the entire original transcript is archived under
`<session>/log/outputs/compaction-*.json`. Conversation history already displayed in the terminal is retained. The model's active
`transcript.json` becomes a summary user message followed by the recent native messages, and the model can still
edit it. Setting `enabled` back to `false` stops future automatic summaries; it does not undo past ones.

For different models, for example:

```json
{
  "compaction": {
    "enabled": true,
    "threshold_tokens": 100000,
    "model_overrides": {
      "anthropic/claude-opus-5-5": {
        "threshold_tokens": 150000,
        "keep_recent_tokens": 30000
      }
    }
  }
}
```

Changes to a session's `session_config.json` take effect after its current turn. Edit the defaults file for new sessions,
or the existing session's `session_config.json` while it is idle; the next turn reloads it. No main prompt, tool description,
or status-line format is changed by this setting.

### Credentials

A key is looked up by the name in `api_key_env`: first in the environment, then among the keys saved with
`fhl login openai`, `fhl login anthropic` or `fhl login --api-key-env NAME`. To remove the saved key, run
`fhl logout --api-key-env NAME`. This does not unset the environment variable, and keeps the saved key while a
saved connection still references it; remove those connections first, or use `fhl logout <key or name>`.

A saved key sits in `auth.json`, which only your account can read; a key in the environment is passed on to every command the model
runs (unless `shell_environment_policy` leaves it out). `fhl status` shows which credentials are there without showing them.

`OPENAI_API_KEY` and `ANTHROPIC_API_KEY` are sent only to OpenAI's and Anthropic's own addresses. With an `api_base`
of your own (a gateway, a proxy, a local server, any `openai-chat` service) no key is sent unless `api_key_env`
names one, so a key is never handed to a service it was not issued for. To send the OpenAI key through a proxy of
yours, say so: `"api_key_env": "OPENAI_API_KEY"`.

### Commands, trust and hooks

fhl has no sandbox: commands run with your account's permissions. See the
[security model](security.md).

| Key | Values | Default | Meaning |
|---|---|---|---|
| `shell_environment_policy` | object | inherit all | subprocess env policy: `inherit` (`all`/`core`/`none`), `ignore_default_excludes` (`false` scrubs `*KEY*`/`*SECRET*`/`*TOKEN*`), `exclude`, `include_only`, `set` |
| `hooks` | `{"<event>": [...]}` | none | user-only lifecycle hooks (`on_session_start`, `on_session_end`, `pre_bash`, `post_bash`, `post_turn`); non-zero `pre_bash` blocks the command |
| `model_catalog_url` | URL or `null` | `https://models.dev/api.json` | catalog read in the background at terminal start (when a day old) and by `fhl models --sync` for context windows and pricing; `null` disables both |
| `projects` | `{"<path>": "trusted" \| "untrusted"}` | none | your answers to "Do you trust the files in this folder?": whether its `AGENTS.md`, `.agents/AGENTS.md` and project skills are loaded |
| `instruction_fallbacks` | list of file names | `[]` | project instruction files read in a directory that has no `AGENTS.md` (plain, visible names only; `AGENTS.md` always takes precedence, and `.agents/AGENTS.md` is read after these) |
| `disabled_skills` | list of skill names | `[]` | skills left out of the model's context and the `/` commands (case-insensitive; the files stay where they are); copied into each new session's `session_config.json`, where editing it changes that session only |
| `manual_skills` | list of skill names | `[]` | skills omitted from the initial model skill list but still available as slash commands when allowed by the skill (case-insensitive); copied into new sessions |

fhl waits for a hook's own command; processes the hook starts in the background keep running after it exits.
Redirect such a process's output (`cmd > /dev/null 2>&1 &`, or to a log file): otherwise what it prints is kept in a
hidden temporary file until it exits.

See [Trust and permissions](usage.md#trust-and-permissions).

### Interface

| Key | Values | Default | Meaning |
|---|---|---|---|
| `theme` | `dark`, `light`, `auto` | asked of the terminal | written by `/theme`; `auto` asks the terminal at every start |
| `editor_mode` | `emacs`, `vim` | `emacs` | the input's keys; written by `/vim` |
| `mouse` | `true`, `false` | `true` | `false` leaves selection and scrolling to the terminal; written by `/mouse` |
| `show_thinking` | `titles`, `full`, `off` | `titles` | terminal only (`/thinking`) |
| `context_bar` | `line`, `wide`, `block` | `wide` | the shape of the context bar in the footer |
| `notify` | `bell`, `system`, `off` | `bell` | what happens when a turn longer than 30 seconds ends |
| `session_titles` | `auto`, `off` | `auto` | `auto` names a session after its first exchange, with one small call to its model (low effort, not counted in its cost); `off` keeps the first line of your first message. A name you give is never replaced |
| `update_check` | `true`, `false` | `true` | terminal only: says at the start of a session when a newer release exists; `false` never checks |

## A session's own `session_config.json`

Each session directory has a `session_config.json` with the settings it runs with, copied from the above when it is
created. Older sessions that still have `config.json` keep loading it; writing a setting saves
`session_config.json`. Once `session_config.json` exists, `config.json` is ignored. Its keys, with one line each, are
under `_doc` in `DEFAULT_CONFIG`
([`runtime/agent.py`](https://github.com/tds333/fhl/blob/main/src/fhl/runtime/agent.py)): among them `max_turns`, `max_cost_usd`,
`pricing_per_token`, `context_window`, `tool_output_max_chars` and `writable_roots`. (`project_instructions` and
`disabled_skills` and `manual_skills` are read by the session wrapper rather than the runtime and are not in that list.) Edit it between
runs to change one session only.

Session files use `api_format` just like the global settings. Older `provider` keys still work; `api_format`
takes precedence if both exist. Saving a setting or forking a session writes `api_format` without changing the
original file on read.

`disabled_skills` is copied here from `config.json` when the session is created: edit it in a session's file
between runs to hide or re-enable skills for that session only (an empty list re-enables every skill). A running
session keeps the settings it loaded at startup; resume it to apply the edit. `manual_skills` is copied and edited the same way, but changing it does not remove a skill description already present in the session transcript; use `/context` to edit that transcript or start a new session.

`max_turns` limits agent loop iterations per run or user message, not across the whole session. Headless sessions
(default `1000`) get a fresh budget on each resume; interactive sessions default to `null` (no cap). Session turn
numbers and usage totals remain cumulative. `max_cost_usd` still limits the total cost of the session.

## Environment variables

| Variable | Meaning |
|---|---|
| `FHL_CONFIG_HOME` | user configuration directory, instead of `$XDG_CONFIG_HOME/fhl` (`~/.config/fhl`) |
| `FHL_DATA_HOME` | runtime data directory, instead of `$XDG_DATA_HOME/fhl` (`~/.local/share/fhl`) |
| `FHL_CACHE_HOME` | cache directory, instead of `$XDG_CACHE_HOME/fhl` (`~/.cache/fhl`) |
| `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_CACHE_HOME` | standard XDG base directories; fhl uses their `fhl/` subdirectory |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` | API keys; any other name can be set with `api_key_env` |
| `VISUAL`, `EDITOR` | the editor `/context` and Ctrl-G open |
| `FHL_INSTALL_SPEC` | for `install.sh`: what to install instead of the PyPI release, such as the GitHub source or a local checkout |
| `FHL_NO_UPDATE_CHECK` | set to `1`: no update check and no notice, whatever `update_check` says |

An entry of `mcp_servers` is `{"command": "...", "args": [...], "env": {...}}` for a server started as a process,
or `{"url": "...", "headers": {...}}` for one over HTTP. `${NAME}` in `env` and `headers` values is read from the
environment at each call. An HTTP server that asks for OAuth needs no header: the first call that gets a `401`
opens the browser (or prints the link), and the token is stored under `$FHL_DATA_HOME/mcp-oauth.json` (mode 0600)
and renewed by itself. `fhl mcp login NAME` signs in on request and `fhl mcp logout NAME` forgets it;
`FHL_MCP_AUTOLOGIN=0` disables the automatic sign-in.

## There is no project configuration

A repository cannot change fhl's settings: a file in it could point requests (and your key) at another
server, add a hook, or add an MCP server. What a repository can give the model is instructions
(`AGENTS.md` or `.agents/AGENTS.md`) and skills, and only in a folder you trust.
