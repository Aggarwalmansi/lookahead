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

## 2026-11-29 (day 3)

10. **Open-SWE-Traces composition.** The PRD describes 207,489 trajectories
    from SWE-agent and OpenHands with a licence to verify. The dataset card
    at revision `4fa4c2ae9afc6b397bc50391d43450c79993c138` states
    CC-BY-4.0, says v1.0 was cleaned (git-hacking trajectories removed),
    and adds configs v1.1–v2.0 with three more scaffolds (Claude Code,
    OpenCode, mini-swe-agent) and more teacher models. With the owner's
    agreement the 20,000-row sample is stratified over all five scaffolds
    (ADR 0013). nebius/SWE-agent-trajectories is CC-BY-4.0 as the PRD says.
11. **Sampling method.** The PRD suggests `datasets` streaming. Uniform
    sampling by streaming still reads most of each file, so the downloader
    reads chosen Parquet row groups and only the needed columns over HTTP
    range requests (`huggingface_hub` + `pyarrow`), pinned to a commit sha
    (ADR 0013). `datasets` is not a dependency.
12. **Privacy fix to day-2 canonicalisation.** `args_canonical` kept the
    text of edit/write arguments (`old_string`, `new_string`, `content`, …),
    which are file contents, contrary to ADR 0002. These fields
    (`CONTENT_FIELDS` in `ltf/canonical.py`) are now stored as
    `{"sha256", "bytes"}`. Equality classes are unchanged (same text, same
    digest), but `args_key` values of such calls differ from day-2 output,
    so day-2 LTF files must be re-ingested. The committed fixtures are raw
    redacted logs, not LTF, so they are unaffected.
13. **No `tool_call_id` in Open-SWE.** `tool` messages carry only `role`,
    `content` (and empty `tool_calls`), so results are matched by position
    after each assistant message; extra and missing results are counted.
14. **No trajectory id in nebius.** The same `instance_id` appears in many
    rows (different models and runs), so session ids use the source file
    and row index at the pinned revision.
15. **PRD open question 4 (per-step status).** Outputs are full text in both
    datasets, so `output_features` are computed for every call. An explicit
    status exists only for OpenHands (`[Command finished with exit code
    N]`), mini-swe-agent (`returncode`) and Claude Code (`<tool_use_error>`);
    SWE-agent (both datasets) and OpenCode have none, recorded as
    `status_source = "none"`.

## 2026-11-29 (day 4)

16. **Amdahl ceiling denominator.** PRD 6.2 defines the hideable fraction f
    without fixing the base. Over wall time, the owner's real sessions
    (95.1% of 122.9 h spent waiting for the user) give a ceiling of 1.00x
    regardless of the tools. The profiler uses **active time** (wall −
    waiting on you) as the base and still reports wall-time shares
    (ADR 0014).
17. **Interactive tools are human time.** `AskUserQuestion` and
    `ExitPlanMode` block on the user; in the real logs one call took
    7,098 s. They are counted as waiting on you, not tool stall, and are
    never hideable (`profile/decompose.py: HUMAN_TOOLS`).
18. **Report charts without matplotlib.** PRD 3/14.3 name matplotlib for
    inline SVG. Its runtime dependency Pillow is licensed MIT-CMU, which is
    not on the Section 0 list, and numpy + matplotlib imports would take
    part of the first-run budget. The report uses small hand-written SVG
    (`ui/svg.py`) instead; output is still one offline file (ADR 0014).
19. **Spend in the day-4 report.** PRD 6.4 lists spend in the headline, but
    prices are verified on day 5 (PRD 11.3). Day 4 shows token counts and
    the cache hit rate; spend reads "not priced" and the pricing version is
    `none`.

## 2026-11-29 (day 5)

20. **Prices verified.** `cachelens/pricing.yaml` holds the Anthropic,
    OpenAI and Google prices exactly as quoted on their official pages on
    2026-11-29 (URLs in the file). The PRD gives no figures to correct.
    Notes for readers:
    - Opus 5.5 and Sonnet 5.5 cache reads are 0.05x input, not the usual
      0.1x.
    - Haiku 5.5 is priced by prompt length (more than 100,000 tokens costs
      more).
    - Gemini 4 Carbon prices double on 2026-12-01.
21. **Claude Code uses the 1-hour cache TTL.** The PRD treats cache writes
    as one number. The owner's logs show 18,078,802 tokens written at
    1 hour against 53,892 at 5 minutes. LTF gains the optional
    `LLMCall.cache_write_1h_tokens`, filled from
    `usage.cache_creation.ephemeral_1h_input_tokens`. This is a
    backward-compatible schema addition; `docs/ltf/schema.json` is
    regenerated.
22. **No `tiktoken`.** PRD 3 and 11.2 name `tiktoken`, but it downloads
    its vocabulary over the network on first use (Section 0 rule 7). Token
    counts for prefix blocks use a local regex split, labelled an estimate
    (ADR 0015).
23. **Redactor keeps the cache TTL split.** `ingest/redact.py` now keeps the
    two integer fields of `usage.cache_creation`. The 3 real fixtures were
    re-redacted from the same source logs. Records, timestamps and
    structure are unchanged; only the random keyed stand-ins differ (a new
    key each run). The leak test still passes.
24. **Study scope on day 5.** F1–F3 and F6 use the owner's Claude Code
    sessions only, which have approximate timing; there are no exact-timing
    sessions yet. F3's simulated ceilings for the datasets need the day-11
    latency models. Figures are hand-written SVG (CORRECTIONS 18). F4
    reports plug-in entropy, which is biased low for sparse contexts; the
    Miller-Madow values are in `docs/study/study.json`.
