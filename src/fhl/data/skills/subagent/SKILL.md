---
name: subagent
description: Delegate large, self-contained work to a separate fhl process in headless mode (`fhl run`), keeping the main conversation clean and running several in parallel. Use when the user asks for subagents, parallel agents, delegation, or a second opinion, and when a task means reading or searching many files, reviewing a whole area, or independently implementing a disjoint piece of work.
disable-model-invocation: true
---

# Subagents with headless fhl

A subagent is just `fhl run TASK`: a fresh fhl process with its own session, its own context, and its own tools.
Its final reply arrives on stdout; its activity goes to stderr. Nothing from this conversation is passed to it,
so its brief has to stand alone, and its final reply is all you get back.

## If you are the headless worker

A headless run sees this skill too. Do the task yourself and do not spawn subagents unless your task explicitly
asks you to delegate. If delegation would clearly help, say so in your final reply instead of doing it.

## When it pays off

- Wide reading, searching, or review: many files, one narrow question.
- Several independent work items that can run at the same time.
- A second opinion on a design, a diff, or a bug.
- Work noisy enough that its exploration would crowd this context.

Do quick lookups, and anything that leans on what was said in this conversation, yourself.

## The basic call

- `fhl run "TASK"` runs in the current directory, and that directory is the child's working directory; fhl has no
  `--cwd` flag. To run elsewhere, `cd` first: `(cd /path/to/checkout && fhl run "...")`. A new git worktree is a
  new trust key (trust is recorded per repository root, else per folder), so unless it is trusted separately the
  child runs without that checkout's `AGENTS.md` and project skills and says so on stderr.
- `run -` reads the task from stdin; use it with a quoted heredoc (`<<'EOF'`) for long or multi-line briefs.
- Exit status: 0 when the run ended, 1 on an error or a reached usage limit, 2 when it could not start
  (credentials, empty task, unmatched resume), 130 when interrupted. Exit 0 also covers a run that stopped early
  (`context_full`, `stopped_max_turns`, `stopped_max_cost`), so read the final summary or `--json` status too,
  not only the exit code.
- The child's activity is on stderr, which your bash tool also shows you. Redirect stderr to a log file or
  `/dev/null` when you only want the result.
- `--model` and `--effort` pick the child's model and reasoning effort: a cheap, fast one for search and
  mechanics, a strong one for design or review. `--api-format`, `--api-base`, `--api-key-env` also exist.
- `--json` prints one JSON object per line on stdout (activity included): `tool_start`, `tool_end`, `text`, ...,
  then `result` with `status`, `summary`, `session`, `model`, `usage`. With `--json` there is no final stderr
  status line. Startup failures (empty task, unmatched resume) print no JSON; a missing-credentials `result` has
  only `type`, `status`, `summary`.
- The session id is the `session` event's `id` under `--json`, otherwise the basename of the session path in the
  last stderr line (`... · session <path>`). `--resume` takes an id or unique id prefix, never a path.
  `result.session` and the stderr path are directories, not ids.

## Writing the brief

The child cannot ask you anything. Include:

- the goal and why it matters; the working directory is the launch directory, not something the brief can change;
- which files, directories, or questions to look at;
- whether it may edit files. If not, say "read-only: report findings only", or it may start changing things;
- the exact output shape you want back, because its final reply is all you see;
- a demand for evidence: file paths, line numbers, commands run, test results;
- "Do not spawn subagents" unless you want nesting.

The child loads its own `AGENTS.md` and project skills when the folder is trusted, so you do not have to repeat
them. A headless worker sees the person's skills including this one, hence the rule against recursing.

## Follow-ups and resume

`fhl run --resume ID "next message"` continues the same child session, which is cheaper than restarting it for
iterative review and keeps its working directory and context. The child must have finished first: a child that
is still running (or has another process using it) fails with a busy error. Do not use `-c` from inside a
session: it picks the most recent session in this directory, which may be your own. Use the session id or a
unique prefix.

## Parallel runs

Launch independent children in one bash call, each writing its own output and error files, and check every exit
code. A child's error summary goes to stderr, so a failed child leaves its `.txt` empty; do not read that as
"no findings".

```bash
out=$(mktemp -d)
pids=(); names=(a b)
for n in "${names[@]}"; do
  fhl run "Review src/$n.py for bugs. Return a list of file:line and a one-line fix for each. Read-only; do not spawn subagents." \
    >"$out/$n.txt" 2>"$out/$n.err" &
  pids+=("$!")
done
for i in "${!names[@]}"; do
  n=${names[$i]}
  wait "${pids[$i]}"; rc=$?
  echo "== $n (exit $rc)"
  cat "$out/$n.txt"
  [ "$rc" -eq 0 ] || cat "$out/$n.err"
done
```

Parallel children share the working directory and filesystem. Reading in parallel is safe; for edits give each
child disjoint files, or use separate `git worktree` checkouts (launched with `cd` into them, after trusting
them) when they must build or test without colliding.

The bash tool kills a command that outlives `timeout_s` (default 120 s), process group included. Give a bash call
with a long child a larger `timeout_s`, or detach the child with `nohup fhl run ... >out 2>err & echo $! > pid`,
return, and poll the output later.

## What comes back

Only the final summary and exit code. The child's tool calls and reasoning stay in its own session; its
transcript is `<session dir>/transcript.json` (the session directory is printed). Treat the summary as a report,
not proof: when it matters, check the files, the diff (`git status`/`git diff`), or rerun the tests yourself.
Each child is a normal fhl session, listed by `fhl sessions`.

Child cost is billed to the same account and provider quota as yours; it is only the usage line that stays in
the child's session. Parallel children multiply token spend and can hit rate limits. Use a cheap model for
mechanical work, keep briefs bounded, and remember the child inherits headless limits: `max_turns` defaults to
1000 and `max_cost_usd` to unlimited, both settable in the person's config.

## With superpowers skills

Superpowers skills say "dispatch a subagent" and leave the how to the harness; they have no fhl reference, so
use this skill as the mapping:

- Their prompt templates (`implementer-prompt.md`, `code-reviewer.md`, ...) are self-contained. Fill one into a
  file and pipe it from the directory the brief names: `(cd "$worktree" && fhl run - < brief.md)`. Drop the
  template's `Subagent (general-purpose): description/model/prompt` wrapper; the text under `prompt:` is the
  task.
- Pass `--model` and `--effort` explicitly. A new child uses the person's configured default model, not your
  session's `--model`.
- The child's identity for fix rounds is its session id (`session.id` under `--json`, otherwise the basename
  of the stderr path). Resume rounds 1-3 with `fhl run --resume ID -`; a fresh implementer is a new `fhl run`.
- There is no live channel or completion notification. A child that asks a question ends its turn with the
  question; answer by resuming it. A running child cannot be resumed (busy error); for a slow or parallel
  child, raise `timeout_s` or use `nohup` and poll its output file.
- A child is an ordinary fhl session, so `using-superpowers`' subagent stop does not fire; the filled prompt
  and the worker note above are what give it its role.
- `using-git-worktrees`: launch children with `cd` into the worktree, after trusting it once, or the child runs
  without that checkout's `AGENTS.md` and project skills.

## Constraints worth knowing

- Every new child gets its own session directory under the fhl data home (`$FHL_DATA_HOME`, else
  `~/.local/share/fhl`)/sessions/<id>, so there are no locks or transcript clashes with you. `--resume` reuses
  the existing directory.
- Trust is recorded per repository root, else per folder. An untrusted folder runs its child without `AGENTS.md`
  and project skills, and the child's stderr says so when the folder has them; skills in `~/.agents/skills`
  still apply.
- Headless runs do not prompt. The `on_session_start`, `pre_bash`, and `post_bash` hooks still run; `post_turn`
  is interactive only.
- The child starts from your bash environment, which `shell_environment_policy` may filter. If a credential
  exists only as an env var that policy removes and is not saved in `~/.config/fhl/auth.json`, the child exits 2
  for missing credentials even though your session is signed in.
- There is no sandbox: the child has the same filesystem access and permissions as you.
- `FHL_SESSION` in your bash environment points at your session, but a nested `fhl run` ignores it and creates
  its own session.
