# Build progress

Numbers below are copied from command output on the day; the command is
given next to each so it can be re-run.

## Day 1 — 2026-11-28: scaffold + LTF

### Done

- Scaffold: `uv`, `src/` layout, CI, pre-commit, `CLAUDE.md`, ADR template.
- LTF: `schema.py`, `io.py`, `validate.py`, `canonical.py`, `vocab.py`,
  `jsonschema.py`; JSON Schema at `docs/ltf/schema.json`.
- CLI `lookahead ltf validate|schema`.
- ADRs 0001, 0002.

### Acceptance criteria

| Criterion | Result | Evidence |
| --- | --- | --- |
| CI green on 3 Python versions | PASS: 6/6 jobs green ([run 46154810994](https://github.com/Aggarwalmansi/lookahead/actions/runs/46154810994)) | `.github/workflows/ci.yml` (Ubuntu + macOS × 3.11/3.12/3.13); locally: 150 passed on 3.11, 3.12, 3.13 with `HYPOTHESIS_PROFILE=ci` |
| LTF round-trip property test passes | PASS | `tests/property/test_ltf_roundtrip.py` (4 properties, 500 examples each under `ci`) |
| PyPI name checked | PASS: `lookahead-agent` free, `lookahead-ai` free, `lookahead` taken (2026-11-28T14:24:45Z) | `uv run python scripts/check_pypi_name.py lookahead-agent lookahead-ai lookahead` |

### Numbers measured

- Tests: 150 passed (`uv run pytest -q`).
- Coverage: 99% line+branch on the whole package (`make test`).
- `mypy --strict`: no issues in 12 source files.

### Deviations

- `mypy --strict` runs on the whole package, not only the four PRD modules.
- Parquet compaction + DuckDB are deferred to day 3, when there is enough data
  for them to matter; JSONL is the only LTF store today.
- Vocabulary tables for SWE-agent / OpenHands are deferred to day 3, so they
  can be written against real dataset rows instead of guessed.
- Effects recorded at ingest are conservative labels: every shell command and
  MCP tool is `UNKNOWN` until the day-8 classifier exists.
- PRD clarifications logged in `docs/CORRECTIONS.md` (4 entries).

### Open issues

- `ToolStatus` has no value for "result never seen" (e.g. session killed
  mid-call). Decide on day 2 with real logs.

## Day 2 — 2026-11-28: Claude Code ingest + hooks recorder

### Done

- Inspected the 5 local Claude Code logs (4 sessions + 1 subagent; 9,168
  records, 21 record types). Format notes in `docs/CORRECTIONS.md` 5–9.
- 3 real sessions redacted into `tests/fixtures/claude_code/projects/`
  (150, 1,817 and 6,695 records) and leak-checked: no string of 8+ chars
  from the originals survives except record types, model and tool names.
  Plus a synthetic edge-case fixture with a subagent.
- `ingest/claude_code_logs.py` (tolerant parser), `ingest/redact.py` +
  `scripts/redact_fixture.py`.
- `ingest/hook_entry.py` (stdlib-only hook process), `ingest/claude_code_hooks.py`
  (install / uninstall / status with backup and dry run; spool merger).
- CLI: `lookahead ingest claude-code`, `lookahead hooks install|uninstall|status`.
- ADR 0012 (hooks recorder).

### Acceptance criteria

| Criterion | Result | Evidence |
| --- | --- | --- |
| All fixture tool_use ids matched | PASS: 100% on all 3 real fixtures | `tests/unit/test_claude_code_logs.py::test_all_tool_use_ids_matched` (plus order, names, args-key classes and usage re-derived from raw JSONL) |
| Hook overhead measured and under budget | PASS: worst p95 22.61 ms < 30 ms | `uv run python scripts/measure_hook_overhead.py --n 200` (table below) |
| Uninstall byte-identical | PASS | `tests/unit/test_hooks_install.py::test_uninstall_is_byte_identical` (odd formatting, no trailing newline, user's own hooks) and `::test_install_into_missing_file_and_uninstall` (file absent before → absent after) |

### Numbers measured

Hook overhead, `scripts/measure_hook_overhead.py --n 200`, 2026-11-28T14:44:23Z,
macOS 27.2.1 arm64, Python 3.11.15 (fresh process per run, spawn + start-up included):

| case | n | p50 ms | p95 ms | p99 ms | max ms |
|---|---|---|---|---|---|
| baseline: python -I -S -c pass | 200 | 8.72 | 9.07 | 9.44 | 9.48 |
| installed command: PreToolUse | 200 | 17.53 | 18.75 | 23.34 | 23.98 |
| installed command: PostToolUse (50 KB output) | 200 | 17.83 | 18.06 | 18.65 | 18.69 |
| installed command: PostToolUse (1 MB output) | 200 | 22.29 | 22.61 | 23.28 | 23.42 |
| installed command: UserPromptSubmit | 200 | 17.46 | 17.81 | 18.18 | 18.61 |
| console script lookahead-hook: PreToolUse | 200 | 18.37 | 18.9 | 24.66 | 541.03 |

- Real ingest, `lookahead ingest claude-code` on `~/.claude/projects`: 5 sessions,
  998 steps, 976 tool calls, 0 unknown record types, 1 call without result
  (the command's own in-flight call in the live session), 1.4 s wall;
  `lookahead ltf validate` OK.
- Tests: 222 passed with `HYPOTHESIS_PROFILE=ci`; coverage 96.91%;
  `mypy --strict` clean on 18 files.

### Deviations

- Hooks were **not** installed into the real `~/.claude/settings.json`
  (it does not exist; installing changes the user's setup, which is the
  user's call). Install/uninstall were tested on temp files; overhead was
  measured by running the exact installed command.
- The spool merger is validated on a synthetic spool only. Whether
  `duration_ms` is actually present, and the real event order, still need a
  hooked session (open issue).
- `output_tokens_est` = ceil(UTF-8 bytes / 4) (labelled in
  `meta.tokens_est_method`); `tiktoken` arrives with the cache analyzer on day 5.
- Calls with no result (session killed mid-call) are `status = cancelled`
  with `output_features.result_missing = true` (closes the day-1 open issue
  without a schema change).

### Open issues

- Run one real session with `lookahead hooks install` to validate the merger
  (`duration_ms`, `PermissionRequest` ordering), then `lookahead hooks uninstall`.
- Only 4 local sessions exist today; the 500-session profile budget (day 4)
  will need synthetic scale-up or more usage.

## Day 3 — 2026-11-29: public datasets, splits, manifest

### Done

- Inspected both dataset cards and sample rows (all five Open-SWE scaffolds);
  format notes in the ingester docstrings and `docs/CORRECTIONS.md` 10–15.
- Network egress, the two licences (CC-BY-4.0 on both cards) and an
  Open-SWE sample stratified over all five scaffolds approved by the owner.
- `ingest/hf_download.py` + `scripts/download_datasets.py` (seeded row-group
  sampling, pinned revision, licence gate, `data/MANIFEST.json`, copy in
  `docs/data/MANIFEST.json`).
- `ingest/nebius_swe_agent.py`, `ingest/open_swe_traces.py`, shared
  `ingest/trajectory.py` / `ingest/dataset_common.py`; vocab tables for every
  scaffold, each entry unit-tested.
- `ingest/splits.py` (repo-level 70/15/15 across all sources, model and
  scaffold hold-out axes), `ltf/parquet.py` (streaming compaction).
- CLI `ingest nebius|open-swe`, `splits make|check`, `ltf compact`;
  `scripts/ingest_datasets.py`. ADRs 0008, 0013.
- Privacy fix: edit/write bodies and model prose in tool arguments are now
  digests (CORRECTIONS 12); local Claude Code LTF re-ingested.

### Acceptance criteria

| Criterion | Result | Evidence |
| --- | --- | --- |
| 20,000 + 20,000 trajectories ingested under 10 min each | PASS: nebius 20,000 sessions in 83.9 s; Open-SWE 20,000 sessions in 268.1 s (budget 600 s); 0 rows failed; both files pass `ltf validate` | `uv run python scripts/ingest_datasets.py --seed 0 --extra-ltf data/ltf/claude_code.ltf.jsonl` → `data/results/day3_ingest.json` (2026-11-28T18:57:57Z UTC, macOS 27.2.1 arm64, 8 CPUs, Python 3.11.15) |
| Splits saved | PASS: `data/splits/{repo,sessions,model,scaffold}.json`, seed 0 | same script |
| Zero repo overlap test | PASS: 0 overlapping repos on the real data; property test over random repo/session sets; CI 6/6 green ([run 46180032601](https://github.com/Aggarwalmansi/lookahead/actions/runs/46180032601)) | `lookahead splits check`; `tests/unit/test_splits.py::test_zero_repo_overlap_property` |

### Numbers measured

From `data/results/day3_ingest.json` and `data/MANIFEST.json`:

| | nebius | Open-SWE |
| --- | --- | --- |
| Revision | `68195a14…` | `4fa4c2ae…` |
| Sample (seed 0) | 20,000 rows from 21 row groups of 12 files | 4,000 per scaffold, 3 files each (15 files) |
| Download | 54.4 s, 78,553,550 bytes on disk | 175.0 s, 623,349,173 bytes on disk |
| Steps / tool calls | 535,584 / 535,584 | 1,139,344 / 1,196,297 |
| Calls without a result | 20,000 | 12,000 |
| Unknown tool names | 0 | 0 |
| Repos | 493 | 2,963 |

Splits over 40,005 sessions (both datasets + 5 local Claude Code sessions):
3,353 repos → 2,347 train / 503 validation / 503 test; 107 repos occur in
more than one source and each sits in one split. Sessions per split: train
12,702 nebius + 14,208 Open-SWE + 4 Claude Code; validation 4,612 + 2,936 + 1;
test 2,686 + 2,856 + 0.

Tests: 352 passed; coverage 97.29% (`make check`).

### Deviations

- Open-SWE sample spans five scaffolds and several models, not only the
  PRD's SWE-agent + OpenHands (owner's choice; CORRECTIONS 10).
- Row-group range reads instead of `datasets` streaming (CORRECTIONS 11,
  ADR 0013); reasoning text and patches are not downloaded.
- Splits are 70/15/15 by repo count; by trajectory they are uneven (e.g.
  nebius 63.5 % / 23.1 % / 13.4 %) because repos differ in size.

### Open issues

- Calls without a result: in nebius every trajectory's last action (mostly
  `submit`) has no observation; in Open-SWE 12,000 = trailing calls in three
  scaffolds. They are `cancelled` + `result_missing`, so treat them as
  unobserved, not as failures.
- Status is unobserved (`status_source = none`) for SWE-agent and OpenCode.
- The whole-file `ltf validate` loads all sessions; peak RSS of the ingest +
  validate run was 2.8 GB. Make validation stream before larger samples.
- Local Claude Code data: only 5 sessions in the splits.
