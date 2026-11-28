# Corrections and clarifications to the PRD

Each entry: what the PRD says, what was found, what the code does, date.

## 2026-11-28 (day 1)

1. **Truncated table cells in Section 4.** The `prompt_segments` and `spec`
   rows of the LLMCall/ToolCall tables are cut off at a `|` inside a code span
   (`{kind: system |` and `{outcome: hit |`). Reconstructed as:
   `PromptSegment{kind ∈ system|tools|history|user|assistant|tool_result|other,
   sha256, tokens_est, bytes}` and `SpecInfo{outcome ∈
   hit|partial|miss|squash|not_eligible, predicted_p, saved_s, wasted_cpu_s,
   squash_reason}` (outcomes taken from the badges in Section 14.4).
2. **External paths.** The PRD says absolute paths outside the repo become
   "`<external>/basename` hashes". Hashing only the basename would give two
   different files (`/etc/passwd`, `/var/passwd`) the same `args_key`, which
   breaks "args_key equality = same call". Code uses
   `<external>/<sha256(full normalised path)[:16]>`.
3. **Volatile fields.** The PRD says drop "known-volatile fields (request ids,
   timestamps)". Dropping a field that changes the result would merge two
   different calls into one key (a stale-hit risk). Code drops only clearly
   meta fields globally (`request_id`, `trace_id`, `span_id`, `nonce`,
   `idempotency_key`, `_meta`) and label-only fields per tool (Claude Code
   `Bash`/`Task`/`Agent` `description`). Generic `timestamp` fields are kept.
4. **Shell whitespace normalisation.** "Tokenise with shlex" and re-join loses
   quoting (`echo $HOME` vs `echo '$HOME'` would collide). Code uses a
   quote-aware scanner that collapses only unquoted whitespace (newlines kept as
   separators; here-documents untouched). `shlex` tokenisation is used for
   vocabulary classification (test runner detection, targets), not for the key.

## 2026-11-28 (day 2)

5. **LLM timing source.** The PRD estimates LLM time as timestamp(assistant)
   − timestamp(previous user/tool_result). Current logs (Claude Code 2.1.3xx)
   also hold `api-request` records, linked from each response by
   `requestRef`, whose timestamp is when the request was sent. The ingester
   uses that as `t_request` when present and falls back to the PRD rule
   otherwise.
6. **Split assistant messages.** One API response is written as several
   `assistant` records (one per content block) that repeat the same `usage`.
   Counting usage per record would over-count by 2–6×; the ingester counts it
   once per `message.id` (checked: usage identical across all 970 split
   groups in the 5 local logs).
7. **Hook events.** All PRD 5.2 event names exist. `PermissionRequest` has
   no `tool_use_id`, so the merger matches it by tool name + input hash.
   `PermissionDenied`, `SubagentStart` and `SubagentStop` are also recorded.
   `PreToolUse` fires before the permission prompt (ADR 0012).
8. **`--project` scope** writes `.claude/settings.local.json`, not the
   shared `.claude/settings.json` (the hook command holds local paths).
9. **Subagent transcripts** live in
   `<session-id>/subagents/agent-<agent-id>.jsonl` (not inline sidechains);
   they carry the parent's `sessionId` plus `agentId`. The parent's
   `Agent` tool result holds `toolUseResult.agentId`, used to link
   `parent_call_id`.
