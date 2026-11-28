# 0012. Claude Code hooks recorder: synchronous script hooks, local settings, safe undo

- Status: accepted
- Date: 2026-11-28

## Context

Session logs give only approximate timing: tool time runs from the
`tool_use` record to the `tool_result` record and includes any permission
prompt (PRD 5.1). Claude Code hooks fire at the exact moments we need
(`PreToolUse`, `PermissionRequest`, `PostToolUse`/`PostToolUseFailure`, ...).
A recorder runs on every tool call, so it must be fast (< 30 ms), must never
change agent behaviour, and must be fully reversible.

Facts checked against code.claude.com/docs/en/hooks on 2026-11-28:

- All PRD 5.2 events exist; `PermissionDenied`, `SubagentStart`,
  `SubagentStop` also exist and are recorded.
- `PreToolUse` runs before the permission prompt; `PermissionRequest` runs
  only when a prompt is about to be shown, and carries **no `tool_use_id`**.
  (Answers PRD open question 19.2 #1.)
- `PostToolUse`/`PostToolUseFailure` may carry `duration_ms` (execution
  time).
- Plain stdout of `SessionStart`/`UserPromptSubmit` hooks is injected into
  the model's context; exit 0 with no output is a no-op.
- An omitted `matcher` matches every occurrence.

## Options

1. **Synchronous command hook running `python -I -S hook_entry.py EVENT`.**
   Exact timestamps; ~18 ms per call measured (below).
2. `async: true` hooks. Zero blocking, but background scheduling can delay
   the timestamp, defeating the point.
3. `lookahead-hook` console script. Same work, but the wrapper adds
   start-up cost and showed a 541 ms outlier in 200 runs.
4. HTTP hook to a running gateway. Fastest, but needs the gateway (day 10);
   kept as the fallback if the budget is ever exceeded.

## Decision

Option 1, with `timeout: 5`. The entry script is stdlib-only, prints nothing,
always exits 0, and writes one content-free line (hashes and byte counts) to
`~/.lookahead/spool/<session_id>.jsonl` with `O_APPEND`.

- `--user` writes `~/.claude/settings.json`; `--project` writes
  `.claude/settings.local.json` (not the shared, committed
  `.claude/settings.json`, because the command holds machine-specific paths).
- Install backs up the original bytes (or records that the file did not
  exist) under `~/.lookahead/hooks/backups/` and records the sha256 of the
  file it wrote. Uninstall restores the backup byte-for-byte when the file is
  unchanged since install; if the user edited it since, only Lookahead's
  entries are removed (with a warning) unless `--restore-backup` is given.
  Install and uninstall both have `--dry-run` showing a unified diff.
- Merger joins by `tool_use_id`. `PermissionRequest` is matched to the
  pending `PreToolUse` with the same `tool_name` and `tool_input` hash.
  Execution start = `t_end − duration_ms`, and
  `wait_human_s = execution start − permission request`. Without
  `duration_ms` the wait cannot be separated and the call is flagged
  `wait_human_unseparated`.

## Consequences

- Measured overhead (`scripts/measure_hook_overhead.py`, 200 runs each,
  numbers in docs/PROGRESS.md): worst installed-command p95 22.6 ms against a
  30 ms budget.
- Merger is validated on a synthetic spool only; a real hooked session
  is needed to confirm `duration_ms` presence and event ordering.
- If the venv is deleted, the hook command fails with a non-blocking error;
  `lookahead hooks status` and `uninstall` still work.
