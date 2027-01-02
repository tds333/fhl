# Usage

## Commands

```bash
fhl login            # list sign-in choices and services (removes nothing)
fhl login chatgpt    # Continue with ChatGPT: requests count toward your ChatGPT plan (Plus or Pro)
fhl login anthropic  # or save an API key instead (also: login openai); it is asked for, never an argument
fhl logout           # list saved connections and keys that can be removed, without removing anything
fhl logout kimi-cn   # remove a saved connection by key or name, and its API key when no other connection uses it
fhl status           # the default connection and available credentials
cd your/project
fhl                  # interactive session in this directory
fhl -c               # continue the last session here (--resume to pick one)
fhl run "fix the failing test"   # headless: activity on stderr, the final summary on stdout
fhl run "..." --json  # headless with one JSON event per line on stdout
fhl run -c "and now the tests"   # headless: the next message of the last session here (--resume ID for another)
git diff | fhl run -  # headless: the task is read from standard input
fhl check            # a few small live requests that confirm the sign-in works end to end
fhl --provider work  # use saved connection work for this session only
fhl models           # the models you can use (--sync to refresh catalog)
fhl skills           # the skills a session here is told about (`--sync` copies the bundled ones)
fhl mcp              # MCP servers: list, add (--persistent for long-lived stdio), remove (see below)
fhl sessions         # list (--all), `sessions export <id> [-o page.html]`, `sessions rm <id>`
fhl trace            # what each model call of a session was sent and got back
fhl stats            # token use over the last 7 days, next to Codex and Claude Code from their local logs
fhl doctor           # offline environment and security self-check (no API calls; -v shows the files it uses)
fhl gc               # reclaim disk space under the data home (--days 30, --dry-run)
fhl update           # upgrade with whichever tool installed fhl
```

If you haven’t configured a default connection, new sessions use OpenCode Go when `OPENCODE_API_KEY` is
available in the environment or saved by `fhl login`. Without that key, they fall back to OpenCode Zen
with the free `deepseek-v4.1-flash` model.
Both OpenCode services use `OPENCODE_API_KEY`. ChatGPT and OpenAI remain available: with no sign-in, OpenAI
Responses uses the OpenAI API key `OPENAI_API_KEY` or the one saved with `fhl login openai`. With no usable credential, an interactive session
opens on the choices (continue with ChatGPT, paste an OpenAI or an Anthropic API key, or set up a local server or
gateway) and sends nothing until one is there; a pasted key is typed unseen and kept in
`~/.config/fhl/auth.json` only. `/login` brings the same list back at any time and saves the chosen server as a
connection in `config.json`.

## Providers

A **provider** is a service that offers models. A **connection** specifies how to reach it, including the
API format, address, credentials and model. `fhl --provider KEY` selects a saved connection for a new session
without changing your default. Use the exact key from `connections` in `config.json`, not the display name or
API format. To switch connections and change the default, use `/provider`.

You can combine `--provider` with `--model` and `--effort`, but not with `-c` or `--resume`. To configure an
endpoint, use `fhl login`. Interactive startup does not accept `--api-format`, `--api-base` or `--api-key-env`.

For both `fhl` and `fhl run`, `--effort none` turns off thinking where supported. On supported models,
`--effort persistent` lets a task run for up to 24 hours and can cost substantially more.

| Provider or service | API format | Credentials |
|---|---|---|
| OpenCode Go (default when its key is available) | `openai-chat` | `fhl login opencode-go` or `OPENCODE_API_KEY` |
| OpenCode Zen (fallback default, free DeepSeek model) | `openai-chat` | `fhl login opencode-zen` or `OPENCODE_API_KEY` |
| OpenAI | `openai-responses` | `fhl login chatgpt` (ChatGPT plan), `fhl login openai` or `OPENAI_API_KEY` |
| Anthropic | `anthropic` | `fhl login anthropic` or `ANTHROPIC_API_KEY` |
| Other Chat Completions services | `openai-chat` | `fhl login --api-base <url> --api-key-env <VAR>` or the variable itself |

For a custom server or gateway, run `fhl login --api-base <url> --api-format <format> --model <id> --api-key-env <VAR>`.
You can omit `--api-key-env` only for `localhost`, `127.0.0.1` or `::1`. Use `--name NAME` to name the connection.
Alternatively, choose "Local server or gateway" in `/login` for Ollama, LM Studio or another server and enter
the connection name when prompted. Both methods save the connection in `config.json`.

OpenCode Go uses `https://opencode.ai/inference/go/openai/v1` and OpenCode Zen uses
`https://opencode.ai/zen/v1`; `fhl models --sync` refreshes their model metadata. Both use `OPENCODE_API_KEY`,
and each is kept as its own connection so a session uses whichever one you choose; signing in to the second reuses
the saved key.
Subscription usage limits stay in OpenCode Console.

Built-in API-key presets are also available through `fhl login <service>` (listed by `fhl login`):
`openrouter`, `aimlapi`, `gemini`, `deepseek`, `kimi` and `kimi-cn`, `qwen` and `qwen-cn`, `zai` and `zhipu`,
`minimax` and `minimax-cn`, `xai`, `groq`, `mistral`, `bedrock` and `bedrock-openai`, and `azure` and
`azure-claude`. A preset knows its provider, API address, key variable and starting model; it becomes the
default for new sessions when you log in. `--region`, `--resource` and
`--deployment` fill in regional or Azure names.

Claude subscriptions cannot be used; Claude models need an API key.

Choose a frontier model, such as GPT-6-astra, Claude Opus 5.5 or Gemini 4 Carbon. fhl leaves the decisions to the
model; with lower-tier models (GPT-6 Sol, Claude Sonnet 5.5, DeepSeek V4.1 Flash) the paper found each model's
first-party harness scoring higher.

`"api_format": "anthropic"` in `~/.config/fhl/config.json` sets the default API format, and so does
`fhl login anthropic`. A saved key is kept in
`~/.config/fhl/auth.json`, which only your account can read; a key in the environment is passed on to commands.
Every setting is in [config.md](config.md).

## In a session

The conversation scrolls up: your messages, the model's replies as rendered Markdown, a run of commands as one line
("Read 2 files, ran 3 shell commands"), and a line whenever the model edits its own context. A command that failed
stays under that line with how it ended and the end of its output; Ctrl-O shows every command with all of its output.
While the model works, a line above the input names the command that is running and for how long. Below sit the
input and a footer with the model, effort, context use and cost.

The context meter updates immediately when you switch models. It shows the percentage of the active model's
context window in use. After a context edit or compaction, it uses an estimated token count until the next
request reports actual usage.

| Key | What it does |
|---|---|
| Enter | send; while the model works, the message is delivered at its next step |
| ↑, ↓ | go through what you sent; past the newest, back to what you were typing |
| ↑ on an empty input, while the model works | take back the last queued message before the model reads it |
| Ctrl-R | search what you sent (also while the model works); the pick goes in the input |
| Ctrl-F | find words in the conversation: Enter or `n` older, `N` newer, Esc closes |
| Alt-↑, Alt-↓ (Ctrl-↑, Ctrl-↓) | go to your previous or next message in the conversation |
| End | back to the newest, after scrolling |
| Alt-P | switch model |
| Ctrl-L | draw the screen again |
| Alt+Enter, Ctrl-J | new line (Shift+Enter too, in terminals that tell it apart) |
| Ctrl-G, Ctrl-X Ctrl-E | write the message in `$VISUAL` or `$EDITOR`; what is saved comes back to send |
| Ctrl-Z | suspend to the shell; `fg` brings it back |
| Esc, Ctrl-C | stop the turn (the model call and the running command); the model keeps what it had written |
| Esc Esc | clear the input (↑ brings it back), or rewind to before one of your messages |
| Ctrl-V | paste an image (or drag an image file in) |
| Ctrl-O | show the commands' output in full (a running one as it comes), and fold it again |
| PgUp, PgDn | scroll the conversation |
| Ctrl-D | quit; the conversation stays in the terminal's scrollback (while the model works, a second Ctrl-D) |
| `F1` | show or hide the help (`?` does the same while the input is empty) |

Type `/` for commands and `@` for files (the model reads a file itself if it wants to). A long paste is shown
collapsed. Start a line with `!` to run a command yourself and share its output with the model; `!!` runs it without
sharing.

A `/btw` question uses the context completed when it is asked, not text still streaming in the main turn.

| Command | What it does |
|---|---|
| `/model`, `/effort`, `/thinking`, `/theme`, `/resume` | arrow-key pickers; `/model` shows standard prices and also takes a name it does not list |
| `/provider` | arrow-key picker of saved connections from `config.json`; uses the selected connection for this conversation and new sessions (`/provider NAME` picks directly; `/login` adds a provider connection) |
| `/theme auto` | follow terminal appearance where supported; run again to recheck the background |
| `/resume` keys | Ctrl-A every folder's sessions, Ctrl-R rename, Ctrl-D delete (to `~/.local/share/fhl/trash`) |
| `/init`, `/review`, `/subagent`, `/fhl-config` | bundled skills: write an AGENTS.md for this repository, review changes with a fresh headless fhl reviewer, delegate work to a headless fhl process, or help with settings in `~/.config/fhl/config.json` |
| `/btw` QUESTION | ask a temporary, tool-free side question without interrupting the current turn; the answer is not added to the conversation; usage appears in its window and is not included in `/usage` |
| `/compact` | summarize older context now using the current model, even when automatic compaction is off |
| `/context` | open the model's editable transcript in `$EDITOR` |
| `/skills` | the skills this folder's sessions are told about |
| `/diff` | what the files changed since your last message (`/diff all`: the whole session; `/diff PATH` for one) |
| `/undo` | restore the files to before one of your messages, one turn at a time |
| `/copy` | copy the model's last reply as Markdown; `/copy N` the Nth from the end, `/copy code` a code block |
| `/fork` (or `/branch`) | continue a copy here or use `/fork FOLDER` to continue elsewhere. Type `/fork @` to browse folders. The original session stays unchanged (`--resume ID --fork` from the shell). |
| `/vim` | vim keys in the input, or the usual ones again (`editor_mode` in config) |
| `/mouse` | leave selection and scrolling to the terminal, or take them back (`mouse` in config) |
| `/export` | save the session as a self-contained web page |
| `/status`, `/usage` | model, provider, credentials, working directory, context, token use, MCP servers and skills |
| `/new`, `/new FOLDER`, `/rename` | start a fresh session here or in FOLDER (asking whether to trust a folder not recorded yet), name this one. Type `/new @` to list folders; Tab browses deeper, Enter starts in the selected folder, Esc closes the menu. |
| `/mcp` | your MCP servers; pick one to list its tools (`/mcp NAME`) |
| `/login` | pick a provider to sign in to or paste an API key (typed unseen), or set up a local server or gateway (asking for its name); creates or updates its connection in `config.json` |
| `/logout` | use `/logout NAME` for one saved connection, or pick a saved connection, an unreferenced saved key, or the ChatGPT sign-in; removes the connection and deletes its API key only when no other connection uses it (asks which when there are several) |
| `/help`, `/quit` (or `/exit`) | commands by group and the keys; leave |

For example, `/fork @../feature/` continues the conversation in an existing checkout. As with `/new`,
Tab browses folders, Enter selects one, and fhl asks about trust if the destination has no saved decision.
The copy keeps the conversation and model settings, loads the destination’s context and starts with no undo
checkpoints from the original folder. No project files are copied and no Git worktree is created.

With `auto`, supported terminals notify fhl when their appearance changes. Other terminals are detected at
startup; run `/theme auto` again to request a fresh background reading. Explicit `light` and `dark` selections stay
fixed. If the terminal does not answer a fresh query, the current palette stays in use.

A word after `/` that is no command is not sent to the model: fhl says so and offers the closest one. Skills are
commands too: `/NAME` sends a note telling the model to read that skill first, and a `/NAME` in the middle of a
message adds the same note.

A turn longer than 30 seconds rings the terminal bell when it ends; set `"notify": "system"` (macOS notification) or
`"off"` in `~/.config/fhl/config.json`.

## What the model is given

The first message of a session carries the environment (cwd, OS, shell, date, git root), your own
`~/.agents/AGENTS.md` if you keep one, every instruction file from the current directory up to your home
directory when inside it (outside it, up to the repository root, or the current directory when there is no
repository), and one line per skill. In each directory the first of `AGENTS.md`, a configured
`instruction_fallbacks` name and `.agents/AGENTS.md` is read. The system prompt is
[`src/fhl/data/prompt.md`](https://github.com/tds333/fhl/blob/main/src/fhl/data/prompt.md): seven lines.

## Skills

A skill is a directory with a `SKILL.md` that opens with its name and description (the
[Agent Skills](https://agentskills.io) format):

```markdown
---
name: release
description: Cut a release: bump the version, tag, build, publish.
---
1. ...
```

fhl looks in the bundled skills it copies to `$FHL_DATA_HOME/skills/` when a session starts, in
`~/.agents/skills/`, and in a folder you trust also in `.agents/skills/` of the same directories it reads project
instructions from; a later directory replaces an earlier one of the same name. The model is told each skill's name,
description and path, and reads the file itself when a task matches; nothing of a skill is in the context until
then. A skill is also a slash command: `/release v1.2` (or a `/release` mentioned in a message) tells the model to
read that `SKILL.md` first and follow it. `fhl skills` (or `/skills`) lists available skills, including those hidden from model discovery;
`fhl skills --sync` copies the bundled skills into `$FHL_DATA_HOME/skills/` and exits without listing them. Without
skills the first message is what it was.

Two frontmatter keys change who may use a skill: `disable-model-invocation: true` leaves it out of the model's
context while keeping it as a slash command; `user-invocable: false` keeps it away from the `/` menu and the text
expansion while still offering it to the model. Both accept `true`/`yes`/`on`/`1` and `false`/`no`/`off`/`0`.

To switch skills off for every session, list their names in `~/.config/fhl/config.json`:

```json
{"disabled_skills": ["release", "deploy"], "manual_skills": ["xlsx"]}
```

`manual_skills` omits names from the initial model skill list while keeping their slash commands when the skill allows
user invocation. Names are case-insensitive; `disabled_skills` takes precedence. This controls discovery, not file
access: the model can still read a skill file if given its path.

Three skills ship with fhl and are only reached by name: `init`, `review` and `subagent` (`disable-model-invocation`
in their `SKILL.md` keeps them out of the model's skills list until a `/name` command asks the model to read one). A
fourth bundled skill, `fhl-config`, helps with settings in `~/.config/fhl/config.json`; the model also sees it when
a task matches its description. The `review` skill ships its code-reviewer brief template next to its `SKILL.md`, so
the model can dispatch a fresh headless reviewer with `fhl run`.

A disabled skill is left out of the model's skills list and is not a `/name` command, as if the directory were not
there; project skills can be disabled this way in a folder you trust. The setting is for yourself and is never
read from a repository. Each new session copies the list into its `session_config.json`, where editing
`disabled_skills` between runs changes that session only: remove a name (or set it to `[]`) to use that skill in that
session again. `manual_skills` is copied and edited the same way. A running session keeps the settings it loaded at
startup; resume it to apply the edit. The initial skill list is already part of an existing transcript, so changing
`manual_skills` does not remove descriptions already there: edit them with `/context` or start a new session.

## MCP servers

fhl gives the model one tool, bash, and MCP does not change that: a server is reached with a command.

```bash
fhl mcp add files -- npx -y @modelcontextprotocol/server-filesystem ~/notes   # a server started as a process
fhl mcp add docs --url https://example.com/mcp --header 'Authorization=Bearer ${DOCS_TOKEN}'   # one over HTTP
fhl mcp                      # list them; `fhl mcp remove NAME` removes one
fhl mcp tools files          # a server's tools, one line each
fhl mcp tools files read_file   # one tool with its description and input schema
fhl mcp call files read_file '{"path": "todo.md"}'
```

Servers are kept under `mcp_servers` in `~/.config/fhl/config.json`. `${NAME}` in `--env` and `--header` values is
read from the environment at each call, so a token does not have to be in the file.

A server that asks for OAuth (it answers `401` with a `WWW-Authenticate` challenge) can be added by URL alone:
the first call that gets the `401` opens the browser and prints the link, then saves and renews the token
automatically. Use `fhl mcp login NAME` to sign in explicitly and `fhl mcp logout NAME` to forget it. A server
that does not allow client registration accepts `"oauth": {"client_id": "...", "client_secret": "${NAME}"}` in
its `mcp_servers` entry; an `Authorization` header of your own is used instead of a sign-in.

A session whose first message is sent while servers are set up is told their names and the `tools` and `call`
commands, nothing more. The model lists a server's tools when it wants them, so no tool description is in the
context before that, and a session without servers starts as it always did.

A server is started (or connected to) for each call, with your permissions, like any other command. Tools are all
this client asks a server for; a server's own requests (sampling, roots, elicitation) are declined. A repository cannot add servers.

## Headless runs

`fhl run TASK` works on one task and prints the model's summary on stdout; what it does on the way goes to
stderr. The exit status is 0 when the run ended normally, 1 on an error or a reached usage limit, 2 when it could
not start (no credentials, no task) and 130 when interrupted.

- `fhl run --provider work TASK` uses the saved connection with key `work` for a new session without changing
  the default. You can override its `--model` and `--effort`. Do not combine `--provider` with `-c`, `--resume`,
  `--api-format`, `--api-base` or `--api-key-env`.
- `fhl run -` reads the task from standard input. Standard input is read only when asked for like this.
- `fhl run -c TASK` sends TASK as the next message of the most recent session in this directory, and
  `fhl run --resume ID TASK` selects a specific session. Add `--fork` to work in a copy and leave the original
  unchanged. The session keeps its provider; `--model` and `--effort` apply to this run.
- Nobody is asked whether to trust the folder, so a folder you have not trusted runs without its project
  instructions (`AGENTS.md`, `.agents/AGENTS.md`) and skills, and stderr says so when it has them.
- A task or message that is a slash command of the kind that is a message (a skill by name; `/init`, `/review`,
  `/subagent` and `/fhl-config` are bundled skills)
  is sent as the text it stands for, as in the terminal. fhl's own commands (`/model`, `/undo`, ...) are
  interactive only.

With `--json`, stdout carries one JSON object per line instead:

| `type` | Fields | When |
|---|---|---|
| `session` | `schema`, `id`, `path`, `version`, `resumed` | first |
| `model_call` | `turn` | before each request to the model |
| `text`, `reasoning` | `delta` | as the reply or a reasoning summary streams |
| `tool_start` | `name`, `args` | before a tool runs |
| `tool_end` | `name`, `result` | after it |
| `context_edit` | counts before and after, `when` | the model (or you) edited the transcript |
| `compaction_start`, `compaction`, `compaction_failed` | token estimates, archive path or error | optional auto-compaction |
| `retry` | `reason`, `status`, `wait_s`, `attempt` | a failed model call is tried again (its streamed text is sent again) |
| `result` | `status`, `summary`, `session`, `model`, `usage` | last |

`schema` is 1. It goes up when an event changes its meaning or loses a field; new events and new fields do not
change it, so ignore what you do not know.

## Trust and permissions

fhl has no sandbox and does not ask before a command runs. Every command the model runs, and every MCP server it
calls, does whatever your account can do: read and write any of your files, use the network, push with your git
credentials. That is by design: you draw the boundary around fhl, not inside it. For a repository or a task
you do not trust, run fhl in a container or a VM ([container.md](container.md) has a ready setup).

The first interactive start in a folder asks whether you trust it; the answer is kept per repository under `projects`
in `~/.config/fhl/config.json`. Trust decides one thing: whether the folder's instructions (`AGENTS.md`,
`.agents/AGENTS.md`) and its project skills (`.agents/skills/`) go into the first message of a session. A folder
you have not trusted cannot add instructions to the model that way. It does not limit what commands can do.

What still keeps a mistake small:

- **Undo.** `/undo` and rewinding restore the working directory's files from per-turn snapshots (below). They do not
  undo anything outside it, anything a command sent over the network, or a `git push`.
- **Environment.** `shell_environment_policy` in `config.json` keeps variables out of commands, for example
  `{"ignore_default_excludes": false}` to leave out every `*KEY*`, `*SECRET*` and `*TOKEN*` variable
  ([config.md](config.md)).
- **Hooks.** A `pre_bash` hook in `config.json` sees every command first and can refuse it, which is where a policy
  of your own goes (for example, no `git push`).

See the [security model](security.md).

## Undo

Interactive sessions and `fhl run` take file snapshots in a private Git repository shared by sessions in the same
folder, under `~/.local/share/fhl/snapshots/`. It can read the project's Git objects to avoid copying them, but
never writes to the project's repository, index or branches. `/undo` restores one turn at a time. In the terminal,
the snapshot starts alongside the first model call; the first command waits for it. Undo is off when working
directly in your home directory.

Snapshots keep a private copy of uncommitted file contents that Git might otherwise prune, such as a file you
staged and then unstaged. If a restore needs saved content that is no longer available, fhl stops before
changing any files and keeps the checkpoints.

Snapshots skip files excluded by `.gitignore`, partial downloads (`.part`, `.crdownload`, `.download`), files over
10 MiB and rebuildable folders such as `node_modules`, `.venv`, `venv`, `__pycache__` and tool caches. A file that
grows past the limit stops being captured. Undo won't truncate it to an earlier, smaller version.

The start and end of a turn share a budget of 100 MiB of changed regular file contents before compression. The
first scan may count the whole folder except unchanged files borrowed from Git. If the budget is exceeded or disk
space is low, fhl skips the file checkpoint rather than offering a partial undo. This does not limit the files
fhl can work on.

Each session keeps up to **100 file checkpoints**. After **30 days** without a new checkpoint or recorded turn
end, its file history expires. Older file diffs and restores may become unavailable. Conversations and working
files are not deleted. Other sessions, including recoverable sessions in the trash, keep their own references.

Finishing a checkpoint can trigger a background sweep at most once a day. It skips busy stores and gives unused
snapshots at least a day before reclamation. `fhl gc --dry-run` previews unused references and stale temporary
data; `fhl gc` also asks Git to compact eligible stores. `--days` does not change the file history limits.

## Files

| Path | Contents |
|---|---|
| `~/.config/fhl/auth.json` | credentials (mode 0600): the ChatGPT sign-in and saved API keys |
| `~/.config/fhl/config.json` | your settings: every key is in [config.md](config.md) |
| `~/.agents/AGENTS.md` | your own instructions for every session, shared with other agents |
| `~/.agents/skills/` | your skills, shared with other agents |
| `~/.local/share/fhl/sessions/` | one directory per session: transcript, journal, call trace, its list of snapshots |
| `~/.local/share/fhl/snapshots/` | one repository per folder worked in, holding the snapshots of all its sessions |
| `~/.cache/fhl/models.json` | cached model lists and catalog metadata, grouped by service |

At terminal start, when the catalog copy is more than a day old, fhl refreshes model prices and limits in the
background from `https://models.dev/api.json` by default. A failed attempt waits an hour. `fhl models --sync`
does it immediately; `model_catalog_url: null` turns both off.

When the cached model list is more than a day old and you have a ChatGPT login, fhl also refreshes it from
`<api_base>/models` (by default `https://api.openai.com/v1/models`). The model picker may also fetch a list
in the background from the configured provider or gateway.

During interactive terminal sessions, fhl checks `https://pypi.org/pypi/fhl/json` in the background at most
once a day, even if you leave a session open for several days. If a newer release exists, the next session
opens with a line naming `fhl update`. Nothing is installed automatically.
Headless runs and source checkouts never check; `"update_check": false` or
`FHL_NO_UPDATE_CHECK=1` turns it off.

## Long commands and the prompt cache

While a command runs, fhl can refresh the Anthropic prompt cache rather than pay to rewrite the conversation
when its five-minute lifetime ends. By default it repeats the last cached request every 240 seconds from request
start, with `max_tokens: 0`. It never generates a reply or sends refreshes while waiting for you.

Each refresh is a paid request. Reported usage counts toward the session total and is logged as `cache_keepalive`
in `log/journal.jsonl`. fhl skips refreshes when prices are unknown or the cache has already expired, and
stops refreshing that request on a miss or error. It also stops if the next read would use up the savings or exceed
`max_cost_usd`. Set `cache_keepalive_s` to `0` or `null` to turn it off, or `cache_keepalive_max` to limit refreshes
per command.

## Prices

The cost shown to you and to the model comes from a built-in table of list prices
(`PRICING` in [`runtime/agent.py`](https://github.com/tds333/fhl/blob/main/src/fhl/runtime/agent.py), with the date each block was read). Providers
change prices; when the table is out of date, set `pricing_per_token` in a session's `session_config.json`. A model the table
does not know shows no cost rather than a wrong one. With a ChatGPT sign-in the figure is what the tokens would cost
at API prices, not what you are charged.

## Steering a running response

A message you send while the model works normally waits for its next step: after the command it is running, before
it is called again. With the GPT-6 family at OpenAI (a ChatGPT sign-in or an OpenAI API key), the interactive
session instead uses the Responses API's WebSocket mode and sends the message into the response the model is
writing (`response.steer`). The service lets the model finish the item it is on (a paragraph of its reply,
a thought, a tool call) and continues in a new response that has your message, so the model changes course without
first finishing what it was doing. A response that ends in a command is not continued by the service; your message
then goes with the command's output, as before. `"mid_turn_steering": false` in `config.json` turns this off,
`true` turns it on for a gateway that supports it; headless runs never use it.

### Local images in an edited transcript

An explicit image attachment in a user message can point to a local image, for example a `file:///tmp/shot.png`
URL or a path relative to the session's working directory. fhl reads only regular PNG, JPEG, GIF or WebP
files under the working directory, the session's `images` folder or the system temporary directories. Local
files are limited to `image_max_bytes` (4 MB by default). Images attached by pasting or dropping can be up to
20 MB and are resized to that budget with ImageMagick (`magick` or `convert`) or macOS `sips`; if no resizer is
installed, they are rejected. Plain text paths and tool arguments do not attach files.

When fhl takes up a local attachment, the image is copied to `image-blobs/` in that session. The transcript
keeps a short content reference. Each request sends the saved image, even if the original file later changes or
is deleted. Add the path again to show a newer screenshot. If a local file cannot be used, a text note replaces
only that attachment. Keep `image-blobs/` with the transcript when moving a session; forks copy it automatically.

### Manual context compaction

Use `/compact` between turns to summarize older messages without changing your automatic compaction settings.
The summary uses model tokens and may lose detail. The recent history budget still applies: if there is no
safe older portion to summarize, fhl skips the request. Esc cancels the operation. Successful compaction
archives the original transcript in the session’s `log/outputs/compaction-*.json`.

### Optional fixed-threshold context compaction

By default, the model decides what to keep by editing its own transcript. To enable automatic rolling summaries,
set `compaction` in `~/.config/fhl/config.json` for new sessions, or in a session's `session_config.json` before resuming it,
for example `"compaction": {"enabled": true, "threshold_tokens": 100000}`. Turning it off restores model-managed
behavior for future requests; existing summaries remain. While it is off, a last-resort fallback still summarizes
once if the context would no longer fit the model's window. See
[configuration](config.md#optional-context-compaction) for JSON settings, per-model overrides, archives, token
estimates and the information that summaries may lose.
