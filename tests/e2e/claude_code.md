# E2E checklist: a real Claude Code session through the gateway (PRD 10, 16.1)

This is a manual, signed-off check, so no script stands in for it. It
uses the owner's own Claude Code and the owner's usage, and the owner runs
it in a repository they choose. The gateway runs in **shadow** mode, so
results are compared but never served.

## Setup

1. Pick a project with a git repo and a test command. If it has no
   `.mcp.json`, wrap creates one that holds only the built-in tools.
2. Preview: `lookahead gateway wrap --project . --dry-run`
   (add `--bundle data/models/<id>` to speculate with the trained
   predictor). Read the diff.
3. Apply: `lookahead gateway wrap --project .`
4. Check that `lookahead doctor` shows `Mode: shadow`.
5. Start `claude` in the project. Approve the `lookahead` project server
   when asked, then check `/mcp`: it should list `lookahead`, connected,
   with its tools.
6. In a second terminal, run `lookahead top`.

## During the session (30 minutes or more)

Do ordinary work: read and edit files, search, run the tests, check git
status and diffs. Ask Claude to prefer the `mcp__lookahead__*` tools (for
example "use mcp__lookahead__read_file to read …").

| Check | Result |
|---|---|
| Every `mcp__lookahead__*` tool call returns normally (no errors from the gateway itself) | |
| Wrapped upstream tools (`mcp__lookahead__<server>__<tool>`) work as before | |
| `lookahead top` updates: calls, shadow comparisons, upstream health | |
| Shadow mismatches at the end: **0** | |
| No noticeable added latency | |
| Session length (minutes) | |

## Teardown

1. Quit Claude Code.
2. `lookahead gateway unwrap --project .`, then check that `git status`
   or `git diff .mcp.json` shows no change to the original file.
3. Record the session id from `~/.lookahead/sessions/latest` and the
   metrics from `<id>.metrics.json` in `docs/PROGRESS.md`.

Signed off by: ____  Date: ____  Lookahead commit: ____
