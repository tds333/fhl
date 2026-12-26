---
name: review
description: Review uncommitted changes or a git range with a fresh headless fhl reviewer, then act on its findings.
disable-model-invocation: true
---

# Requesting Code Review

Dispatch a code reviewer as a fresh headless fhl process so the review happens in its own context and only the
findings come back. fhl has no subagent tool: the reviewer is a `fhl -p` run started from bash.

## When to Request Review

**Mandatory:**
- After completing a major feature
- Before merge to main

**Optional but valuable:**
- When stuck (a fresh perspective)
- Before refactoring (a baseline check)
- After fixing a complex bug

## How to Request

1. Determine what to review:
   - Uncommitted work: base `HEAD`, head the working tree; include `git status --short`, `git diff HEAD` and any
     untracked files.
   - A branch: base `git merge-base origin/main HEAD`, head `git rev-parse HEAD`.
   - The last commit: `git rev-parse HEAD~1` and `git rev-parse HEAD`.
2. Fill the reviewer template at [code-reviewer.md](code-reviewer.md) (next to this file) into a brief file. Its
   placeholders are `[DESCRIPTION]`, `[PLAN_OR_REQUIREMENTS]`, `[BASE_SHA]` and `[HEAD_SHA]`. Pass the brief's path
   or its contents to the reviewer; do not hand over your own session history.
3. Run the reviewer read-only on this checkout, with its own session and context:

   ```bash
   fhl -p - < brief.md > review.md 2> review.err
   ```

   Use a strong model and effort for review (for example `fhl --model ... --effort high -p -`); the findings decide
   the next edits. A review can take longer than a minute: run it in the background if needed and poll the output.
   The reviewer is read-only; never let it edit files, commit, stage or rewrite history.
4. Read the report: Strengths, Issues (Critical / Important / Minor), Declined to judge, Recommendations, and the
   Assessment verdict.

## Act on Feedback

- Fix **Critical** issues immediately.
- Fix **Important** issues before proceeding.
- Note **Minor** issues for later.
- If the reviewer is wrong, push back with technical reasoning and evidence (code, tests).
- A behaviour fix comes with a test; never call a real model API from a test.
- Do not commit, stage or rewrite history unless the person explicitly asks; leave the changes in the working tree.

## Common Rationalizations

| Excuse | Reality |
|--------|---------|
| "I'll review the diff myself instead of dispatching a reviewer" | The reviewer's context holds the diff and the evaluation; yours is needed to keep driving the work. |
| "The reviewer needs my whole session history" | Give it the template brief, never your session history. |
| "It's simple, skip review" | Review early; simple changes still hide bugs. |

## Red Flags

**Never:**
- Skip review because "it's simple"
- Ignore Critical issues
- Proceed with unfixed Important issues
- Argue with valid technical feedback
