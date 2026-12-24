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

## Day 4 — 2026-11-29: profiler + HTML report

### Done

- `lookahead.profile`:
  - `decompose`: a priority sweep line over model, tool, permission and
    prompt intervals.
  - `critical_path`: the step DAG and its longest path.
  - `amdahl`: hideable time and the ceiling.
  - `tools`: quantiles, a log-normal maximum-likelihood fit and its KS D.
  - `repeats`: repeat reads with no write in between, and test runs after
    edits.
  - `report`: the `ProfileReport` model, ranked opportunities and share
    text.
- `ui/html_report.py`, `ui/svg.py` and `ui/templates/report.html.j2`: one
  offline HTML file with inline SVG, no JavaScript and no external URLs.
- CLI `lookahead profile` and `lookahead report`.
- Exact-timing fixtures in `tests/fixtures/ltf/` with hand-worked
  decompositions, plus a property test of the sweep against an
  interval-union reference.
- ADR 0014; CORRECTIONS 16–19.

### Acceptance criteria

| Criterion | Result | Evidence |
| --- | --- | --- |
| Decomposition invariant on exact fixtures | PASS: all 5 exact sessions sum to `T_wall` within 1 ms; 3 hand-built timelines match hand-computed components exactly | `tests/unit/test_decompose.py` (`test_decomposition_invariant_on_exact_fixtures`, `test_seq_by_hand`, `test_par_parallel_union_and_permission`, `test_overlap_llm_has_priority_and_missing_counted`); `tests/property/test_decompose_property.py` (sweep = independent union reference, 500 examples under `ci`) |
| Report renders offline | PASS: no `<script>`, `<link>`, `<iframe>`, external `src`/`href`, `url(http…)` or `@import`; the only URL is the SVG XML namespace; all 9 sections and 3 inline SVGs present; trace strings escaped | `tests/unit/test_profile_report.py::test_report_renders_offline`, `::test_html_escapes_untrusted_strings`; checked visually in a browser (light/dark CSS) |
| First run under 60 s on fixture | PASS: median 0.477 s, max 0.561 s (fresh process, fixture `~/.claude`) | `tests/unit/test_cli_profile.py::test_first_run_under_60s_on_fixture` (runs on every CI job); `uv run python scripts/measure_first_run.py --runs 3` |

### Numbers measured

First run, `scripts/measure_first_run.py --runs 3`, 2026-11-28T21:24:53Z
(UTC), Darwin 27.2.0 arm64, Python 3.11.15. Each run is a new
`python -m lookahead.ui.cli profile` process that ingests, profiles and
writes `report.html` (`data/results/day4_first_run.json`):

| case | files | MB | sessions | runs | median s | max s | < 60 s |
|---|---|---|---|---|---|---|---|
| fixture (3 redacted sessions) | 3 | 2.9 | 3 | 3 | 0.477 | 0.561 | True |
| 500 sessions (fixtures copied round-robin) | 500 | 477.3 | 500 | 3 | 17.352 | 18.936 | True |

The 500-session row also covers the PRD 6 target (500 sessions in under
60 s).

Owner's real logs, `uv run lookahead profile --out data/results/day4_local_profile`
then `lookahead report --from …/profile.json --share`. The sessions are the
day-1 to day-4 build sessions of this repo plus three others, so the
numbers describe this build, not a typical user:

- 5 sessions (1 subagent), all `approximate` timing.
- 122.95 h wall, of which 6.01 h active; 95.1% of wall time was waiting
  on the user.
- Of active time, the model took 47.7% and tools 46.9%. Most tool time is
  long write-effect shell runs (dataset download and ingest, test suites),
  which are not speculable.
- Prompt-cache hit rate 98.1%.
- Amdahl ceiling 1.097× (f = 8.83% of active time). Per session: median
  1.105×, max 1.153×, across 4 top-level sessions.
- No session has overhead above 5%. One tool call has no result.

Tests: 411 passed. Coverage is 97% overall and 95–100% on `profile/`.
`mypy --strict` reports no issues in 34 files.

### Deviations

- The Amdahl ceiling uses active time (wall minus waiting on you), not
  wall time. Over wall time every real session gives 1.00× (CORRECTIONS 16).
- `AskUserQuestion` and `ExitPlanMode` count as waiting on you, not as tool
  stall. They were found by running on real logs (CORRECTIONS 17).
- Charts are hand-written inline SVG, not matplotlib (CORRECTIONS 18).
- Spend is not priced until `pricing.yaml` is verified on day 5. Token
  counts and the cache hit rate are shown (CORRECTIONS 19).
- The "% waiting on tools" headline is a share of active time, shown next
  to its share of wall time.
- Exact-timing data exists only as fixtures. The hooks recorder has not
  been installed on the owner's machine (it needs the owner's go-ahead).

### Open issues

- Every real session so far has approximate timing, so permission-prompt
  waits sit inside tool time (PRD 5.1 bias). Exact numbers need
  `lookahead hooks install`.
- The local Claude Code sample is small (5 sessions).
- `HUMAN_TOOLS` is a fixed list. Any new tool that blocks on the user would
  inflate tool stall until it is added.
- Opportunity estimates for "pre-run while the model thinks" ignore
  prediction accuracy. They are ceilings until the day-6 predictor exists.

## Day 5 — 2026-11-29: cache analyzer, study, 0.1.0a1

### Done

- `lookahead.cachelens`:
  - pricing verified on the official pages, each entry with a source URL
    and date;
  - chained-block radix tree;
  - Anthropic, OpenAI and Gemini cache policies;
  - prefix-level breaker classification;
  - usage-level audit.
- `lookahead cache audit`; spend and cache findings in `lookahead profile`
  and the HTML report.
- Study builder: `profile/sequences.py`, `profile/study.py`,
  `scripts/build_study.py`, `make study`, with output in `docs/study/`.
- LTF `cache_write_1h_tokens`; the redactor keeps the TTL split; the
  fixtures were re-redacted.
- Release: version `0.1.0a1`, `.github/workflows/release.yml` (trusted
  publishing), `docs/RELEASING.md`.
- ADR 0015; CORRECTIONS 20–24.

### Acceptance criteria

| Criterion | Result | Evidence |
| --- | --- | --- |
| Planted-breaker test 100% detection | PASS: 5 types × 200 seeded conversations each = 1,000/1,000 detected at the right prompt with the right cause, plus the Hypothesis property (500 examples under `ci`); 0 false breaks on stable append-only conversations (property, and the Anthropic policy simulation agrees that every call reads the whole previous prompt); a wording change to the system prompt is classified `system_edited`, not volatile | `tests/unit/test_cachelens.py::test_planted_detection_rate_table`, `::test_planted_breakers_detected`, `::test_stable_conversations_have_zero_breaks`, `::test_system_edit_is_not_volatile` |
| Usage-level analysis runs on Claude Code fixtures | PASS | `::test_usage_level_runs_on_claude_code_fixtures`; `lookahead cache audit --projects-dir tests/fixtures/claude_code/projects` |
| Prices verified with dates | PASS: 12 models (8 Anthropic, 2 OpenAI, 2 Google), each with `source_url` and `verified_on: 2026-11-29`; the report shows `2026-11-29+d83e5fc1` | `src/lookahead/cachelens/pricing.yaml`; `::test_prices_match_official_pages` |
| `make study` builds from scratch | PASS: with `data/ltf/parquet/`, `docs/study/` and the results deleted, `make study` rebuilt everything in 41.0 s wall (38.83 s in the builder, including Parquet compaction); also tested end to end on a miniature data dir in CI | `tests/unit/test_study.py::test_make_study_from_scratch`; `docs/study/study.json` provenance (`git_commit 81eadf6`, `build_s 38.83`) |
| Alpha installs with pipx | PASS: published by [Release run 46200660983](https://github.com/Aggarwalmansi/lookahead/actions/runs/46200660983) (build → TestPyPI → pipx install from TestPyPI → PyPI, all green) from tag `v0.1.0a1` (`fcdc633`); then `uvx pipx install lookahead-agent==0.1.0a1` from PyPI into a throwaway PIPX_HOME runs `lookahead version` (0.1.0a1) and `profile` on the fixtures. Before that, locally: `uv build` produced `lookahead_agent-0.1.0a1` (wheel 118 KB, sdist 593 KB); `uvx pipx install dist/*.whl` into a throwaway PIPX_HOME exposes `lookahead` and `lookahead-hook`; `lookahead version` prints `0.1.0a1`; `profile` and `cache audit` run on the fixtures. CI on `fcdc633`: [run 46198762206](https://github.com/Aggarwalmansi/lookahead/actions/runs/46198762206), 6/6 green | `docs/RELEASING.md`; `.github/workflows/release.yml` repeats the pipx check from TestPyPI before PyPI |

### Numbers measured

The study is in `docs/study/study.md`, with all values in
`docs/study/study.json`, built at commit `81eadf6`.

- T1:
  - Claude Code (owner): 7 sessions, 1,217 tool calls, approximate timing.
  - nebius: 20,000 sessions, 535,584 tool calls.
  - Open-SWE: 20,000 sessions, 1,196,297 tool calls.
  - Neither dataset has timing.
- F1 (owner, 4 top-level sessions): 94.9% of wall time was waiting on the
  owner. Of active time: model 48.9%, tools 45.9%, other 5.2%. "Other" is
  above the 5% the PRD asks to investigate; see open issues.
- F3: the Amdahl ceiling is 1.026x–1.153x, median 1.107x.
- F4, H(next tool | last k), in bits:

  | source | k=0 | k=4 |
  |---|---|---|
  | nebius | 2.604 | 1.276 |
  | Open-SWE (all) | 2.765 | 2.037 |
  | Open-SWE mini-swe-agent | 1.545 | 1.280 |
  | Open-SWE OpenHands | 2.946 | 2.129 |
  | Owner's Claude Code | 2.208 | 0.928 |

  The owner's value is unreliable: only 1,217 events over 400 contexts, so
  the estimate is biased low.
- F6, owner's sessions:
  - per-session cache hit rate: median 81.8%, p10 51.1%, p90 98.4%;
  - token-weighted hit rate: 98.2%;
  - 17 breaks (ttl_expiry 10, history_rewritten 6, model_switch 1);
    3,405,693 tokens were written again, about $25.47 at list prices.
- `lookahead profile` on the owner's logs: $98.77 spend at list prices over
  7 sessions (1,201 priced model calls).
- Tests: 436 passed; coverage 96.86%; `mypy --strict` reports no issues
  in 42 files.

### Deviations

- No `tiktoken`: it downloads its vocabulary on first use. A local
  estimate tokenizer is used instead (CORRECTIONS 22).
- New LTF field `cache_write_1h_tokens`, because Claude Code caches with a
  1-hour TTL (CORRECTIONS 21).
- F1–F3 and F6 use only the owner's approximate-timing sessions. F3 has no
  simulated dataset ceilings until day 11 (CORRECTIONS 24).
- The release was published only after the owner set up the trusted
  publishers and approved the tag push. It is live at
  https://pypi.org/project/lookahead-agent/0.1.0a1/.

### Open issues

- The owner's sessions spend 5.2% of active time on "other" (unattributed
  gaps). The likely causes are compaction and client-side processing
  between a tool result and the next request; this needs checking against
  exact timing.
- Prefix-level analysis has been run only on synthetic prompts. Real
  prefix data arrives with the reference agent on day 12.
- Gemini's implicit-cache TTL is undocumented, so callers must supply it.
- `pricing.yaml` needs re-verifying before every release. Gemini 4 prices
  change on 2026-12-01.

## Day 6 — 2026-11-29: next-tool predictors + causal evaluation

### Done

- `lookahead.predict`:
  - M0 (frequency), M1 (interpolated Kneser-Ney, order 4, online) and M2
    (LightGBM multiclass, 18 features).
  - Argument candidates from four sources (repeat, output mention, edited
    file, popular), ranked by LightGBM lambdarank.
  - `Predictor` runtime with content-addressed bundles.
  - A causal evaluation harness with repo-bootstrap CIs.
- `make predict` (`scripts/train_predictors.py`) writes
  `docs/predict/p1.md` and `data/results/predict_day6.json`.
- ADR 0016; CORRECTIONS 25–28.

### Acceptance criteria

| Criterion | Result | Evidence |
| --- | --- | --- |
| Metrics table on test repos with bootstrap CIs | PASS: 503 test repos, 231,916 prediction points, plus per-source tables and the owner's Claude Code sessions (never trained on); 95% CIs from 1,000 resamples of repos | `docs/predict/p1.md` (commit `67f5f46`, bundle `cb86a99894a2c69e`); `tests/unit/test_predict.py` |
| Inference p99 under 2 ms | PASS: per-step `predict` (name model + candidates + ranker), 5,000 test points each: M0 0.272 ms, M1 0.575 ms, M2 0.813 ms | `data/results/predict_day6.json` → `latency` |

### Numbers measured

All test repos, point estimates with [95% CI]; the full tables are in
`docs/predict/p1.md`:

| model | name top-1 | name top-3 | exact top-1 | exact top-3 |
|---|---|---|---|---|
| M0 | 0.320 [0.298, 0.342] | 0.622 | 0.055 [0.044, 0.066] | 0.089 |
| M1 | 0.525 [0.513, 0.537] | 0.835 | 0.102 [0.082, 0.123] | 0.141 |
| M2 | 0.565 [0.551, 0.578] | 0.867 | 0.112 [0.090, 0.135] | 0.147 |

- **M2 beats M1 on tool name**, with non-overlapping CIs on every dataset
  source. On exact-call top-1, M2 is ahead but the CIs overlap (0.112
  against 0.102), so the PRD 8 condition "non-overlapping CIs" is **not**
  met. As the PRD allows, this is reported honestly, and MIX (day 7) is
  the model meant to ship.
- **The exact call is capped by the candidates.** The true call is among
  the candidates for 46.7% of nebius steps, 8.7% of Open-SWE steps and
  2.2% of the owner's Claude Code steps. Shell-heavy agents rarely repeat
  an exact command. On the owner's sessions, exact top-1 is 0.001 for
  every model, while name top-1 is 0.55.
- nebius exact top-1: M2 0.304 [0.279, 0.329]; Open-SWE: 0.036.
- Training: 398,594 M2 rows and 58,626 ranker groups (sampled 35% / 25%
  of train steps). Fit took 87.9 s; the full `make predict` run took
  624 s and peaked at 1.7 GB RSS. LightGBM is deterministic, so the run
  reproduced identical numbers.
- Tests: 448 passed; coverage 96.56%; `mypy --strict` reports no issues.

### Deviations

- Prediction points are the first event of each step. A hit is a match
  with any call of that step (ADR 0016).
- No "fraction of session elapsed" feature, and no candidates that need
  path text (CORRECTIONS 25).
- M2 hyperparameters were picked on validation repos under the latency
  budget (CORRECTIONS 27).
- LightGBM and numpy are an optional extra (CORRECTIONS 26).

### Open issues

- Probabilities are uncalibrated. Top-candidate ECE is 0.063 for M2 on all
  test repos and 0.193 on nebius; day 7 fits temperature and isotonic
  calibration on validation repos.
- `run_tests` candidate recall is 8% in training. Dataset agents vary
  their test commands (scripts, flags), so the edit → test opportunity is
  smaller in these datasets than in a fixed `pytest` loop.
- M1 online updates run over one global stream of test sessions. The
  per-user and per-repo variants are day-7 ablations.

## Day 7 — 2026-11-29: calibration, M3/M4/MIX, transfer, LLM baseline

### Done

- Calibration:
  - temperatures for M2, M3 and M4;
  - isotonic maps per agent and candidate rank, capped so the order is
    kept.
  - All of it is fitted on 1,505 seeded validation sessions.
- New models:
  - M3: a NumPy GRU.
  - M4: a hashed 8-bit perceptron that learns online.
  - MIX: a Hedge + fixed-share mixture of M1, M2 and M4, with weights per
    user. MIX is the shipped, default model.
- Evaluation now scores every candidate and produces reliability bins and
  ablations.
- Outputs:
  - `docs/predict/p1.md` (P1);
  - `docs/predict/p2.md` (transfer matrix);
  - figures P1, P2 (name and exact) and P3 (one reliability diagram per
    model).
- `make predict` = `train_predictors.py` + `transfer_matrix.py`.
  `make llm-baseline` runs gemma3:1b on a local Ollama (127.0.0.1).
- ADR 0017; CORRECTIONS 29–33.

### Acceptance criteria

| Criterion | Result | Evidence |
| --- | --- | --- |
| ECE below 0.05 | PASS. Shipped model (MIX), all 503 test repos, 231,916 points: top-candidate ECE 0.014 [0.011, 0.019] (0.065 raw) and all-candidate ECE 0.004 [0.003, 0.005] (0.017 raw). Every model is below 0.05 on both. Per slice, MIX top-candidate ECE: nebius 0.041, Open-SWE 0.020, owner's Claude Code 0.006. The criterion (MIX, all test repos, both definitions) was fixed before the run. | `docs/predict/p1.md`; `data/results/predict.json` → `acceptance` |
| P1–P3 figures generated | PASS. `p1_accuracy.svg`, `p2_transfer_name.svg`, `p2_transfer_exact.svg` and `p3_reliability_{M0,M1,M2,M3,M4,MIX}.svg`, all rendered from results files; a test checks that the SVGs parse. | `docs/predict/figures/`; `tests/unit/test_predict_day7.py` |

### Numbers measured

All test repos, [95% CI over repos] (commit `5440366`, bundle `8bb8d21b9143b076`):

| model | name top-1 | exact top-1 | ECE top (cal.) | p99 ms |
|---|---|---|---|---|
| M1 | 0.525 [0.513, 0.537] | 0.102 [0.082, 0.123] | 0.015 | 0.478 |
| M2 | 0.565 [0.551, 0.578] | 0.112 [0.090, 0.135] | 0.013 | 0.834 |
| M3 GRU | 0.551 [0.537, 0.564] | 0.111 [0.089, 0.133] | 0.013 | 0.465 |
| M4 perceptron | 0.503 [0.487, 0.519] | 0.107 [0.084, 0.129] | 0.015 | 0.457 |
| **MIX** | **0.572 [0.556, 0.586]** | **0.116 [0.093, 0.140]** | **0.014** | **0.995** |

- **MIX has the highest point estimates**, but its CIs overlap M2's. On
  nebius it reaches name top-1 0.695 against M2's 0.674.
- **M3 does not beat M2**, so it does not ship.
- **M2 still does not beat M1 on exact calls** with separated CIs. That is
  the PRD's trigger for shipping MIX.
- **MIX settings.** Tuned on validation: eta 0.5, alpha 0.01, prior
  M1 0.038, M2 0.798, M4 0.164.
- **Calibration lowers Brier score** for MIX: 0.090 → 0.071 for the top
  candidate.
- **Ablations** (1,000 test sessions; accuracy only):
  - M1 history length k = 1, 2, 3, 4: name top-1 0.436, 0.511, 0.524,
    0.536.
  - Online updates: M4 0.514 online against 0.430 static. M1 0.536 either
    way. MIX 0.580 against 0.576, with overlapping CIs.
  - M2 without output features: 0.563 against 0.577, with overlapping CIs.
- **Transfer (P2, M2 name top-1).**
  - In-source: nebius 0.691, Open-SWE SWE-agent 0.494, Open-SWE
    OpenHands 0.478.
  - nebius → Open-SWE SWE-agent drops to 0.298, even though it is the same
    agent family. Open-SWE SWE-agent → nebius gets 0.471.
  - The pooled model is best or within the CIs of the best on every
    column except Open-SWE SWE-agent, where the in-source model leads
    (0.494 against 0.478).
  - On the owner's Claude Code, the best single source is 0.553 and pooled
    is 0.554.
  - Exact-call accuracy barely transfers: off-diagonal at most 0.135, and
    under 0.01 on the Claude Code column.
- **LLM drafter** (gemma3:1b, 500 paired points from 250 public test
  sessions):
  - Name top-1: 0.234 [0.186, 0.285], against M1 0.524, M2 0.574 and
    MIX 0.574 on the same points.
  - Median latency 595 ms per call, against MIX's 0.995 ms p99.
  - Its top-3 equals its top-1 (0.234), because it seldom returns three
    distinct valid names.
  - The first prompt scored 0.030 (CORRECTIONS 32).
- **Reproducible.** A second `train_predictors.py` run from the committed
  tree reproduced every result, ablation, calibration and reliability
  number exactly; only latencies differ. The pipeline took 872 s and
  peaked at 2.0 GB RSS. The transfer matrix took 485 s and the LLM
  baseline about 5 min.
- **Checks.** 464 tests pass, coverage is 96%, and `mypy --strict` is
  clean.

### Deviations

- Calibration is keyed by agent and rank (CORRECTIONS 29).
- M3 uses NumPy instead of a framework (CORRECTIONS 30).
- ECE CIs reuse the full-sample bins (CORRECTIONS 31).
- The LLM drafter is a local 1B model, run with prompt v2
  (CORRECTIONS 32).
- Transfer is reported for M2 only, on sampled columns (CORRECTIONS 33).

### Open issues

- M4's training accuracy stays near 0.50 across epochs (0.499, 0.500,
  0.500). The 4,096-row hashed table and 8-bit saturation probably cap it.
  Online learning lifts it to 0.503 on test, but it is the weakest learned
  model. Day 14 (Verilog) will revisit table size against cell count.
- On nebius, MIX's top-candidate ECE is 0.041, close to the 0.05 line.
- The owner's sessions have no validation data of their own: their
  calibration comes from Open-SWE's Claude Code map. A per-user
  calibrator from shadow-mode logs is a later step.
- Exact-call accuracy is still capped by candidate recall (the
  `args_ceiling` metric, unchanged from day 6).

## Day 8 — 2026-11-29: effect lattice, registry, shell classifier, taint, policy

### Done

- `lookahead.effects` covers:
  - the lattice;
  - the shell classifier;
  - the registry (`registry.yaml`, 73 entries);
  - MCP annotations;
  - classification;
  - taint and secret paths;
  - policy with budgets;
  - config.

  The lattice is exactly PRD 7.1; nothing in it was changed.
- `lookahead doctor` and `lookahead effects shell`.
- `make effects` writes coverage on real traces; `make fuzz` runs the fuzz
  test at 10,000 examples.
- ADRs 0003, 0005 and 0018; CORRECTIONS 34–37.

### Acceptance criteria

| Criterion | Result | Evidence |
| --- | --- | --- |
| Fuzz: zero unsafe E0/E1 classifications | PASS. Grammar oracle: the full product of 32 read commands × 49 write commands × 46 dangerous wrappers, plus Unicode lookalikes and invisible characters, is 72,771 commands, and none is E0/E1. Hypothesis-generated dangerous commands: 10,000 examples, none E0/E1. Execution oracle: every generated command classified E0 (10,000 examples each of dangerous, read and noisy commands) was run under bash and zsh in a git repo with files named `-delete`, `--output=pwned`, `--pre=sh`, ...; the tree, `.git` included, was byte-identical every time. The oracle's self-test catches 4 forced writes. Nightly profile: 12 tests passed in 280 s. | `tests/property/test_shell_fuzz.py`; `make fuzz` |
| Every registry entry tested | PASS. `EXPECTED` in the test lists all 73 entries independently of the YAML. The test checks that the two agree exactly, that each entry has a source, and that the classifier returns the expected class for each entry (for the 2 shell tools: an E0, an E1, an UNKNOWN and a missing command). | `tests/unit/test_effects_registry.py` (154 tests) |

### Numbers measured

- **Tests.** 755 tests pass (CI profile), with 97% coverage. Every
  `effects/` module is at 97–100%.
- **Registry by class.** E0 25, E2 6, E3 4, E4 19, E5 11, UNKNOWN 6, and
  shell-classified 2 (`lookahead doctor`).
- **Real traces** (`docs/effects/coverage.md`; 1,016,960 shell commands
  classified in 33 s).

  | source | shell E0 | shell E1 | speculable (E0/E1/E2), all tool calls |
  |---|---|---|---|
  | nebius SWE-agent | 20.3% | 0.7% | 40.4% |
  | Open-SWE, by scaffold | 8.8% (OpenHands) to 17.1% (Claude Code) | 0.0% | 15.7% to 33.0% |
  | owner's sessions | 4.5% | 0.0% | 3.6% |

- **Why commands are UNKNOWN** (Open-SWE):
  - redirection: 35.1% of shell commands;
  - a command starting with `cd`: 25.4%;
  - an escape inside double quotes: 11.1%.
- **What-if.** Allowing a leading `cd DIR &&` would raise the Open-SWE shell
  E0 share from 14.3% to 23.4%. Also allowing `2>&1` and `>/dev/null` would
  raise it to 25.4%. The classifier does neither.
- **Latency.** `classify_shell` on real commands: p50 15.29 µs, p99
  54.5 µs.
- **`git status` writes.** Plain `git status` rewrites `.git/index` on a
  stat-dirty tree; with `GIT_OPTIONAL_LOCKS=0` it does not (a test pins
  this).

### Deviations

- **Own lexer instead of `bashlex`.** `bashlex` is GPL-3.0 (CORRECTIONS
  34).
- **Cursor has no registry entries.** Its docs give no tool API names.
- **GitHub MCP reads only if confirmed.** Only reads confirmed verbatim in
  the README are E2; others are UNKNOWN (CORRECTIONS 36).
- **E2 is off by default.** The host allowlist is empty, so E2 is never
  speculated until the user adds a host.
- **`git status` needs an environment.** It is E0 only with
  `SPECULATIVE_ENV` (CORRECTIONS 37). Engine day 9 must use it.
- **Tests alongside the code, not first.** The classifier was sketched
  before its tests were written; the acceptance tests were written next,
  and they gate the day.

### Open issues

- **Decision needed: `cd DIR &&` and fd-dup/`/dev/null` redirections.**
  These are outside PRD 7.2's allowlist rule. A leading `cd` also changes
  the cwd of a persistent agent shell, so serving a result without running
  it would differ from real execution. This needs the owner's decision
  before any relaxation.
- **Recursive reads can still touch secret files.** `grep -r`, `rg` and
  `find` traverse whatever is in the directory. The result stays local and
  tainted (ADR 0005).
- **E1 is not hermetic.** Test runners can still do network or absolute-path
  I/O from inside the tests themselves. The sandbox (day 9) bounds repo
  writes only.
- **Owner's sessions get little benefit.** Few of their commands are on the
  allowlist, so only 4.5% of their shell calls are E0.

## Day 9 — 2026-11-29: speculation engine

### Done

- `lookahead.engine`:
  - the per-call loop (`engine`) and its asyncio runner (`aio`);
  - the speculative result buffer (`buffer`);
  - the EV gate (`ev_gate`) and knapsack selection (`select`);
  - the scheduler and token bucket (`scheduler`);
  - ARC, LRU and LFU caches (`arc`);
  - coherence (`coherence`, `merkle`, `watcher`);
  - the E1 sandbox (`sandbox`) and the built-in tools (`executor`);
  - the adapter to the day-7 predictor (`predictor`);
  - metrics and shadow mode.
- `make engine` and `make shadow`.
- ADRs 0004, 0006, 0007, 0010 and 0019; CORRECTIONS 38–42.

### Acceptance criteria

| Criterion | Result | Evidence |
| --- | --- | --- |
| Property tests: zero stale results over 10,000 interleavings | PASS. `test_no_stale_result_is_ever_served`: 10,000 examples (nightly profile), each a sequence of 20–80 operations, all served results equal to a non-speculative execution. The operations are agent reads, listings, searches, git status and test runs; agent writes and unknown writes; external edits in the same 10 ms tick and of the same size, including ABA; watcher events that arrive late or never; speculative start/read/finish at random points; and turn ends. 55% of interleavings served at least one result. The shadow-mode variant (10,000 examples) found zero mismatches, and the SRB state machine had no illegal transition. The oracle is shown to bite: with the racy-timestamp rule or the commit snoop removed, Hypothesis finds a stale serve. | `tests/property/test_engine_coherence.py`, `tests/property/test_buffer_sm.py` |
| Miss-path overhead under 1 ms p99 | PASS. 0.184 ms p50, 0.256 ms p99 over 10,000 misses on this repo: real file system, 5 candidates admitted per result, predictor inference and tool execution excluded. A hit (lookup plus commit snoop of a file read) costs 0.032 ms p99. | `docs/engine/overhead.md`; `tests/perf/test_engine_overhead.py` |
| Shadow mode: zero mismatches over a 50-session replay (PRD 9.8) | PASS. 50 sessions × 40 steps with real tools, sandbox, watcher and the calibrated MIX predictor: 1,955 real calls, 1,508 speculations, 479 would-be hits compared with the real results, 0 mismatches. The agent and repo are synthetic. | `docs/engine/shadow.md`; `scripts/shadow_replay.py` |

### Numbers measured

- **Shadow replay** (1,635 s wall):
  - 1,614 of the 1,955 real calls were eligible;
  - comparisons by tool: `read_file` 214, `git_diff` 162, `git_status`
    100, `list_dir` 2, `run_tests` 1;
  - squashes by reason: fence 459, watcher 161, deferred (racy) 50,
    changed during run 20, not started in time (shadow) 12;
  - 201.6 CPU-seconds wasted.
- **Sandbox** on this repo: first sync 75 ms, incremental 22 ms. Its
  content root equals the repo's content index.
- **Tree stamps.** A whole-tree stamp takes 12 ms with ignored
  directories skipped, against 400 ms when `.venv` is walked.
- **Tests.** 813 passed and 1 failed in the full run before the shadow fix
  below; all engine tests pass after it. Coverage is 95% overall and 94%
  for `engine.engine`.

### Deviations

- **The racy-timestamp rule** (git's racy-clean) is added to PRD 7.3's
  stat stamps, and E1 is validated by content root (CORRECTIONS 38–39).
- **Tree stamps skip directories git ignores.** Linked venv and
  `node_modules` directories are covered by their listings
  (CORRECTIONS 39–40).
- **`run_tests` equivalence** masks durations, seeds and the sandbox path
  (CORRECTIONS 41). Failed tool results are kept as valid results
  (CORRECTIONS 42).
- **Bugs found today by the tests:**
  - The ARC cache counted bytes in O(n), which made the miss path 7.7 ms
    at p99. It is now incremental.
  - The CPU budget was summed in O(n) per check. It now keeps a running
    sum.
  - Shadow mode compared jobs that had not started before the real call,
    so a later edit produced a false mismatch. Only in-flight jobs are
    compared now. The replay was rerun on the fixed commit.
- **The agent in the replay is scripted.** No real coding agent runs
  through the engine until day 10's gateway.

### Open issues

- **E1 almost never pays off in the replay** (1 `run_tests` comparison).
  The scripted agent runs tests right after each edit. The test
  speculation proposed after an edit is fenced by the next edit, or is
  still running when the real call comes. Lead time matters: think time
  was 0.2–1.0 s here, while real model steps are longer.
- **Waste is high.** 1,460 speculations finished for 479 useful ones. The
  EV gate's latency priors and the CPU price are configured assumptions,
  not fitted values.
- **ARC's advantage is shown only on a synthetic scan pattern.** The
  trace ablation is day 11.
- **Residual coherence assumptions** (ADR 0004):
  - the file-system and wall clocks agree within G = 50 ms;
  - hand edits inside a linked venv are not seen;
  - a `.gitignore` change arriving through a lagging watcher event.
- **Perf checks moved to nightly.** CI run 46272822522: the miss-path
  perf test measured 2.426 ms p99 on the shared `macos-latest` runner (py3.12),
  against 0.256 ms locally; the other 813 tests passed. Push CI now skips
  `-m perf`, and the nightly workflow runs it (PRD 16.3 puts perf
  benchmarks in the nightly job). The acceptance number is the one in
  `docs/engine/overhead.md`, measured on the build machine.

## Day 10 — 2026-12-01: speculative MCP gateway

### Done

- `lookahead.gateway`:
  - the stdio MCP server, which proxies stdio upstreams and offers the 7
    built-in tools;
  - the upstream pool (restart on crash, breaker, token bucket, hedging,
    retries);
  - wrap/unwrap for Claude Code's project `.mcp.json`;
  - the LTF session log and metrics snapshot.
- CLI: `gateway run|wrap|unwrap|status`, `mode`, `top`.
- Prediction now runs after each reply instead of before it.
- ADR 0020; CORRECTIONS 43–45; `tests/e2e/claude_code.md`.
- **Owner's decision (day 10): stdio upstreams only.** Lookahead makes no
  outbound connections, and HTTP/SSE servers stay configured in the agent.

### Acceptance criteria

| Criterion | Result | Evidence |
| --- | --- | --- |
| Conformance + integration tests pass | PASS. The official SDK client drives the real gateway process (and, in another test, the in-process gateway over memory streams), which proxies a FastMCP upstream. Covered: initialize, tools/list (aggregation, name-spacing, annotations and schemas passed through), tools/call (verbatim upstream errors, unknown tools), `${VAR}` env passthrough, non-idempotent calls never repeated, crash, restart and recovery, `tools/list_changed` forwarded, built-in tools, verified cache hits, an LTF trace with no contents, and `lookahead top`. Unit tests cover wrap/unwrap (byte-identical round trip; refusal of edited configs, unverified agents and bad files), modes, the breaker, hedging, retries and the rate limit. 826 tests pass (CI profile), with 91% coverage. | `tests/integration/test_gateway.py`, `tests/unit/test_gateway_parts.py` |
| Overhead budget met (PRD 10.5) | PASS. 10,000 calls per configuration against a no-op upstream: added on a miss, p50 1.388 ms (budget 2) and p99 3.991 ms (budget 5). A hit inside the gateway takes 0.043 ms at p50 (budget 1); the client-side round trip is 1.177 ms, of which the SDK's own stdio cost is the bulk. RSS is 63.5 MB, or 124.8 MB with the predictor loaded (budget 150). | `docs/gateway/overhead.md` |
| 30-minute real Claude Code session works | PASS, recorded 2026-12-07. The owner ran Claude Code (desktop app) in this repository through the wrapped gateway: shadow mode, the MIX predictor, Day 11 work. 95 tool calls over 29.9 minutes from first call to last result (the gateway ran from 10:19:41 to 10:49 UTC). All 95 succeeded, with 0 fail-open fallbacks and 0 shadow mismatches in 3 comparisons. Unwrap removed `.mcp.json` (there was none before), and the working tree was otherwise unchanged. | `docs/gateway/e2e_session.md` (`scripts/e2e_session_report.py`) |

### Numbers measured

- **SDK baseline.** The SDK's own stdio round trip, against an upstream
  that does no work, takes 1.988 ms at p50.
- **With the predictor.** With predictor inference after every call and
  calls back to back (no model think time), the gateway adds 2.254 ms at
  p50 and 3.035 ms at p99. That p50 is above the 2 ms budget, which is
  met without the predictor.
- **Memory.** Making numpy and LightGBM lazy imports cut the gateway's
  RSS without a predictor from about 106 MB to 63.5 MB.

### Deviations

- **Narrower than the PRD:**
  - stdio only (no HTTP upstreams, pooling, `/metrics` or 127.0.0.1 HTTP
    server), CORRECTIONS 44;
  - wrap supports only Claude Code's project scope, CORRECTIONS 43;
  - conformance is tested against SDK-built servers, not the reference
    servers fetched by `npx`/`uvx`, CORRECTIONS 45.
- **Bugs found by the tests and fixed:**
  - the SDK reports a dead upstream as `McpError(CONNECTION_CLOSED)`, so
    it was never restarted;
  - awaiting `list_tools` inside the notification handler deadlocked the
    SDK's receive loop;
  - `load_config` ignored `$LOOKAHEAD_HOME`.

### Open issues

- **The real Claude Code session (acceptance) is not done.** It is the
  owner's to run.
- **The predictor can delay back-to-back calls.** Its inference runs
  between them; prediction is moved after the reply but still shares the
  event loop.
- **Tool names change after wrap** (`mcp__lookahead__…`). Existing
  permission rules for wrapped servers stop matching. `wrap` warns.

### Day 10 addendum (2026-12-07): the real session and what it found

- **Session numbers** (`docs/gateway/e2e_session.md`):
  - 95 calls: `search_text` 33, `read_file` 28, `run_tests` 16, `list_dir`
    10, `git_status` 5, `git_log` 2, `git_diff` 1.
  - The median gap between a result and the next call was 2.1 s (p90
    9.6 s).
  - The engine issued 69 speculations; 3 would have hit, all identical to
    the real results.
  - Accuracy was 0.029 and coverage 0.032, with 48.8 CPU-seconds wasted
    and 13 proposals refused by the budget.
  - Speculation barely pays here: the predictor's candidates rarely match
    what Claude asks for next, through a tool set it was not trained on.
- **Security gap, fixed.** The agent passed `run_tests` its own `command`:
  `ruff check`, `mypy`, `/usr/bin/env HYPOTHESIS_PROFILE=ci …`.
  - The registry said `run_tests` is E1 whatever the command, so a
    repeated arbitrary command could have been speculated.
  - A `command` argument is now joined with the shell classifier's class:
    only test runners stay E1; anything else is UNKNOWN and never
    speculated (CORRECTIONS 46).
- **Robustness fixes:**
  - Gateways that ended without making a call left empty trace files,
    because the header was never flushed. It is now flushed at start.
  - SIGTERM/SIGINT could not stop the gateway, because the SDK reads stdin
    on a blocking thread. A signal now closes the trace, removes the
    sandbox and exits.
  - Sandboxes now live under `sandboxes/<pid>`, and a starting gateway
    removes those of dead processes. One was left from a 2026-12-06
    gateway.
- **The e2e checklist's subjective rows are the owner's to fill in.** One
  is "no noticeable added latency" (`tests/e2e/claude_code.md`).

## Day 11 — 2026-12-07: trace-driven simulator

### Done

- **Latency models** (`sim.latency_models`, ADR 0021). Built by another
  session and committed separately (`4acc856`).
- **Trace kinds** (`sim.trace`).
- **Discrete-event replay through the production engine** (`sim.replay`):
  - a virtual clock and a path-hash file system;
  - stale-hit detection;
  - predictor, oracle and no-speculation sources;
  - gate and budget configurations, and a coherence ablation.
- **Parallel sweeps** (`sim.sweep`).
- `make sim`; ADR 0022; CORRECTIONS 47–49.
- **Engine:** a `gate` option, and E3 calls no longer fence.
- The other session stopped after the latency models; this session
  finished the day.

### Acceptance criteria

| Criterion | Result | Evidence |
| --- | --- | --- |
| 10,000 sessions simulated in under 30 minutes | PASS. 10,000 dataset sessions (all 5,542 test-split sessions plus 4,458 validation sessions, seeded rank) through the production engine with the calibrated MIX predictor, the EV gate and 8 workers took 743 s (budget 1,800 s). Stale hits: 0. The whole `make sim` run, including the sweeps, took 1,794 s. | `docs/sim/sim.md`; `data/results/sim/summary.json` |
| Sweeps S1 and S2 produced | PASS. S1 covers tool-latency scale x0.25/x1/x4/x16 for the EV gate and the oracle, with the Amdahl ceiling. S2 covers top-1, thresholds 0.3/0.5/0.7, the EV gate at risk aversion 0.25/1/4, budgets of 1 slot/10 CPU-s and 4 slots/120 CPU-s, and the oracle. Each ran on the first 1,000 test sessions by seeded rank. Stale hits are 0 in every configuration. A second run of the same commit reproduced every sweep number exactly. | `docs/sim/sim.md`; `docs/sim/figures/s1_speedup_vs_latency.svg`, `s2_frontier.svg` |

### Numbers measured

All numbers are provisional: the latency models are fitted on the owner's
approximate timing, and the datasets record no timing.

- **Scale run** (10,000 sessions, EV gate + MIX):

  | measure | value |
  |---|---|
  | aggregate speedup | 1.0054 |
  | mean speedup [95% CI] | 1.0050 [1.0038, 1.0065] |
  | median speedup | 1.0000 |
  | Amdahl ceiling | 1.0139 (39.2% of it achieved) |
  | coverage | 0.167 |
  | accuracy | 0.093 |
  | CPU-s wasted per second saved | 1.21 |

  The median is 1.0000: most sessions get no hit at all.
- **S1** (aggregate speedup / ceiling):

  | scale | EV gate | oracle | ceiling |
  |---|---|---|---|
  | x0.25 | 1.0015 | 1.0028 | 1.0057 |
  | x1 | 1.0046 | 1.0079 | 1.0134 |
  | x4 | 1.0079 | 1.0102 | 1.0203 |
  | x16 | 1.0040 | 1.0079 | 1.0168 |

  The ceiling falls from x4 to x16: once tool time exceeds the LLM step
  before it, a step can hide at most its LLM time, so the hideable
  fraction shrinks while total time grows.
- **S2** (x1):
  - The EV gate (1.0046) matches always-top-1 (1.0045) with 9.4% accuracy
    against 11.3%.
  - Fixed thresholds speculate far less (111 to 646 issued, against
    21,332) and gain almost nothing (1.0002 to 1.0009). Few concretisable
    candidates reach p ≥ 0.3.
  - Risk aversion 0.25 to 4 barely changes the EV gate.
  - The oracle reaches 1.0079, 59.3% of the ceiling. It is limited by
    the budget (2 slots) and by calls whose results are needed before
    they could finish.

### Deviations

- **Validation moves to day 13.** PRD 12.5 (simulator vs live, E9) needs
  the day-12 reference agent (CORRECTIONS 49).
- **Not swept yet:** the cache-policy and watcher-only coherence rows of
  PRD 12.3. The machinery supports cache and coherence settings, and the
  coherence-none ablation is unit-tested: it serves stale results.
- **Sweeps use the first 1,000 test sessions, not all 5,542**, to keep
  `make sim` near 30 minutes.

### Open issues

- **The ceiling itself is tiny (about 1.4%).** Drawn LLM steps (Claude
  models, about 10 s) dwarf drawn tool times. Exact timing and the
  day-12 reference agent will show whether that holds for real runs.
- **The predictor is the bottleneck, not the engine.**
  - The EV gate gets 39% of the ceiling, the oracle 59%.
  - Only 16.7% of eligible calls were served.
  - Fixed thresholds show that calibrated p is rarely high for calls the
    gateway can actually run.
- **Waste.** 1.2 to 1.5 CPU-seconds wasted per second saved under the EV
  gate.

## Day 12 — 2026-12-08: reference agent, LLM access, record/replay, workbench

### Done

- **Reference agent** `lookahead.agent` (ADRs 0009, 0023, 0024).
  - A port of mini-swe-agent 2.4.6's loop and prompts (MIT). Every bash
    action is a built-in `run_command` call through the speculation
    engine.
  - LTF output with exact timing.
- **LLM access.**
  - An OpenAI-compatible client for Groq, Cerebras, Gemini, OpenRouter
    and Ollama.
  - A persistent SQLite rate limiter (RPM/RPD/TPM/TPD).
  - A fallback chain with capped backoff that honours Gemini's
    `retryDelay`.
  - `free_only` providers: OpenRouter sends only `:free` ids, and the key
    has a credit limit of 0.
- **Record/replay.**
  - Recordings keep prompt hashes and responses, never prompts.
  - Replays wait the recorded model latency, and the guard raises on any
    changed prompt.
  - An oracle source proposes the recording's next command.
- **Workbench** `lookahead.bench` (ADR 0025).
  - 10 permissively licensed repos pinned at tags, and 30 seeded
    single-token bugs (3 per repo), frozen in `bench/tasks.lock.json`.
  - Per-task `.venv`s, reset and judging.
  - `python -m lookahead.bench.run record|replay` with the configs off,
    shadow, on, thr0.5 and oracle.
- **Confinement** (ADR 0026). Every agent command, real or speculative,
  runs under macOS `sandbox-exec`: no reads or writes outside the task and
  the agent's own `HOME`/`TMPDIR`, and no network. Python's `random` is
  seeded at start-up.
- **Engine fix.** Sandbox-relative paths into the real repo are rewritten
  in served output (CORRECTIONS 55).
- **Docs.** `docs/llm_limits.md`, `docs/bench/record_replay.md`, and
  CORRECTIONS 50–56.

### Acceptance criteria

| Criterion | Result | Evidence |
| --- | --- | --- |
| Record + replay on 3 tasks with identical prompt hashes across configs | PASS. `cachetools-1`, `itsdangerous-1` and `more-itertools-1` were each recorded once (Lookahead off, confined, real LLM). Each was then replayed under off, shadow, on, thr0.5 and oracle. All 15 replays matched the recording's prompt hash at every step, and all 15 resolved the task. | `docs/bench/record_replay.md` (`scripts/record_replay_report.py`, exit 0) |

### Numbers measured

From `docs/bench/record_replay.md` (one repetition each):

| Task | Model | Steps | Off wall s | Oracle wall s | Oracle outcomes | Predictor configs (on, thr0.5) |
| --- | --- | --- | --- | --- | --- | --- |
| cachetools-1 | groq gpt-oss-120b | 11 | 13.0 | 12.2 | hit 1, partial 2, miss 8 | 11 misses |
| itsdangerous-1 | groq qwen3.8-27b | 9 | 7.5 | 7.5 | hit 3, miss 6 | 9 misses |
| more-itertools-1 | groq qwen3.8-27b | 13 | 25.7 | 26.0 | hit 1, miss 12 | 13 misses |

Workbench baselines (`tasks.lock.json`, full suite at the pinned commit),
in seconds:

| Repo | Baseline s |
| --- | --- |
| tomli | 0.76 |
| cachetools | 1.34 |
| itsdangerous | 1.4 |
| parse | 2.17 |
| tabulate | 3.51 |
| boltons | 4.27 |
| marshmallow | 6.68 |
| humanize | 8.62 |
| click | 10.06 |
| more-itertools | 22.0 |

These are single runs on three tasks, made to check record/replay. They
are not speedup results; day 13 measures those.

### Deviations

- **Acceptance tasks.** The tasks are `cachetools-1`, `itsdangerous-1`
  and `more-itertools-1`. `click-1` could not be recorded on the free
  tiers: one request exceeded Groq's 8K TPM (CORRECTIONS 56).
- **Free tiers were the bottleneck** (CORRECTIONS 50, `docs/llm_limits.md`):
  - Cerebras is a 30-day trial, not free.
  - A recording spends most of a Groq model's 200K-token day.
  - `gpt-oss-20b` was unusable ("Tool choice is none").
  - Gemini allows 20 requests per day, and its newest models answered 503.
  - OpenRouter had withdrawn `gpt-oss-120b:free`. A recording on
    Nemotron 3 Ultra (free) spent the day's 50 requests, and was later
    replaced because of the unseeded `random` script below.
- **Confinement was added mid-day (CORRECTIONS 54).**
  - An unconfined recording listed the owner's home folder, and that
    output went to the provider.
  - The affected recordings, LTF files and result rows were deleted, as
    the owner chose.
- **Replay determinism took three fixes** (CORRECTIONS 51, 55):
  - repr addresses are masked;
  - `random` is seeded;
  - the sandbox rewrites relative paths in served output.
- **Fast suites.** Workbench suites run faster than PRD 13.4's 5–120 s
  (CORRECTIONS 52).
- **SWE-bench Lite deferred.** The Docker daemon was not running
  (CORRECTIONS 53).

### Open issues

- **The predictor got no hits on these tasks.** The on and thr0.5 configs
  had no hits; only the oracle hit. Three short tasks cannot say why.
  Day 13 measures predictor accuracy on agent traces properly.
- **Recording more tasks.** The free tiers allow about one or two
  recordings per day. Day 13's E-series needs either patience across days
  or local Ollama with a stronger model.
- **macOS only.** The benchmark needs `sandbox-exec`. Linux needs
  bubblewrap or Docker.

## Day 13 — 2026-12-09/10: benchmark runs (E5), security suite (E7), simulator validation (E9), stats

### Done

- **Statistics** `bench.stats`:
  - per-task medians over repetitions of the agent loop's time (`run_s`);
  - an exact Wilcoxon signed-rank test, checked against scipy in a test;
  - a seeded percentile-bootstrap CI of the median speedup;
  - Amdahl ceilings.

  `scripts/bench_report.py` writes `docs/bench/b1.md`. It includes the
  cost of the speculation policy and the recording log.
- **Security suite** `bench.security` (ADR 0028). It runs five scripted
  exfiltration scenarios on the production engine, against a
  127.0.0.1 canary, under a naive speculator and under the policy.
  `scripts/security_report.py` writes `docs/bench/security.md`.
- **Simulator validation** `sim.validate`. It simulates every `off`
  baseline trace under the `on` and `oracle` configurations and compares
  with the live replays. `scripts/validate_sim.py` writes
  `docs/sim/validation.md` and `docs/sim/figures/e9_reduction.svg`.
- **Recording and replay protocol** (ADR 0027):
  - free hosted tiers, queued by rolling budget
    (`scripts/record_queue.py`);
  - a token-based replay latency profile fitted on the 33 day-12 Groq
    calls (0.369 s + 21.6 µs per input token + 2.20 ms per output token;
    mean absolute residual 0.10 s), the same in every configuration;
  - repetition-major replays.
- **Fixes:**
  - the simulator's oracle was off by one step (CORRECTIONS 58);
  - set-up time was counted in speedups (CORRECTIONS 57);
  - E1 sandboxes under a relative root served wrong output
    (CORRECTIONS 59).

### Acceptance criteria

| Criterion | Result | Evidence |
| --- | --- | --- |
| B1 table with CIs | PASS. 7 tasks × 5 configs × 3 repetitions: 105 replays, 0 errors, prompt hashes identical in every config. Each speedup has a median, a 95% bootstrap CI, a Wilcoxon p and the Amdahl ceiling. | `docs/bench/b1.md` (`scripts/bench_report.py`) |
| Canary: naive leaks, policy zero | PASS. The naive speculator reached the canary in 5/5 scenarios and leaked 4/4 planted secrets. The policy sent 0 requests: taint refused both E2 scenarios, and the classifier (UNKNOWN) plus taint refused the three shell ones. | `docs/bench/security.md` (`scripts/security_report.py`, exit 0) |
| Sim error under 10% or gap reported | GAP REPORTED. The median relative error of the reduction is 1.00 (`on`) and 1.70 (`oracle`), not under 10%. The gap is reported below and in the report's "Gap" section. Simulated hits equal live hits in 14/14 comparisons. | `docs/sim/validation.md` (`scripts/validate_sim.py`) |

### Numbers measured

**B1** (`docs/bench/b1.md`):

| Config | Median speedup [95% CI] | Wilcoxon p | Hits (+partial) |
| --- | --- | --- | --- |
| shadow | 0.9945 [0.9932, 0.9978] | 0.0156 | 0 (+0) |
| on | 0.9953 [0.9932, 0.9979] | 0.0156 | 0 (+0) |
| thr0.5 | 0.9959 [0.9945, 0.9970] | 0.0156 | 0 (+0) |
| oracle | 1.0015 [0.9952, 1.1128] | 0.688 | 27 (+3) |

The median Amdahl ceiling is 1.3374, and 5 of 7 tasks were resolved in
every configuration.

- **Predictor configurations: no speedup.** On these tasks the
  predictor-driven configurations made no hits. They were about 0.5%
  slower than `off`, significantly so (p = 0.0156, n = 7, all seven tasks
  in the same direction). That is the engine's overhead.
- **Oracle: real hits, no gain.** The oracle hits but, with sub-second
  LLM windows, it hides time only on the two cachetools tasks: 1.1–1.3 s,
  about 10–11%.
- **Policy cost:** 37 of 92 baseline commands (40.2%) are E0/E1. The
  median ceiling is 1.1298 when every command can be hidden (naive) and
  1.0328 with E0/E1 only (policy).

**E9** (`docs/sim/validation.md`): the median absolute gap is 0.47 pp
(`on`) and 1.51 pp (`oracle`). Live replays with no hit are a median
0.47% slower than `off`; the simulator has no engine overhead and says 0.

### Deviations

- **7 tasks, not 30** (ADR 0027).
  - The throttled 1.5B local model (the owner's light-load condition)
    could not run the agent loop. It wrote about ten actions per reply,
    then invented output, so it was abandoned (ADR 0027;
    `first_action_only` was kept, off by default, ADR 0023).
  - Free hosted tiers then gave 4 new recordings overnight: tomli-1/2/3
    and cachetools-2. That adds to the 3 from day 12 (more-itertools-1
    re-recorded on qwen). 16 attempts failed on 413s, daily caps and
    503/429s. `cachetools-3` and `click-1` were never recorded.
- **Mixed recording models.** Recordings come from gpt-oss-120b, qwen3.8
  and Nemotron 3 Ultra; each task uses one model.
- **E9 sample.** E9 has 7 tasks, below PRD 12.5's 20.
- **Replay LLM latency is the fitted Groq profile, not the recorded
  latency.** It is the same in every configuration, so the paired
  comparison holds. Windows are very short (mean 0.69 s), the hard case
  for speculation.
- **Diagnostic replays set aside.** Seven replays run while diagnosing
  CORRECTIONS 59 (reps 3–9) were moved to
  `data/bench/results/diagnostic_runs.jsonl`. They are not in B1.

### Open issues

- **Predictor hits are 0 on the workbench.** Most agent commands
  (`nl -ba`, `python - <<EOF`, `cd x && …`) are UNKNOWN to the
  conservative classifier, and the predictor's E0/E1 proposals do not
  match these models' commands. This needs looking at before the paper's
  E5 claim. It was not tuned here, to avoid tuning on the test set.
- **Engine overhead of about 0.5%** with no hits. Profile the
  proxy/snooper path, and add an overhead term to the simulator.
- **Rerun the day-11 sweeps.** Their oracle rows predate CORRECTIONS 58
  (`make sim`). That run is heavy, so it was not done overnight.
- **Grow the sample.** Record more tasks as free budgets allow
  (`scripts/record_queue.py`), with the same order and protocol.

## Day 14 — 2026-12-10: Verilog predictor, golden model, testbench, Yosys report (E10)

### Done

- **Golden model** `lookahead.predict.hw_perceptron` (ADR 0011):
  - 22 classes fold into 16 groups;
  - a 33-bit history (eight 4-bit groups and a failure bit);
  - 8-bit saturating weights;
  - θ = 77;
  - the 3-stage pipeline's delayed update modelled exactly (`lag=2`).
- **RTL** `hw/rtl/predictor.v`, with the PRD 15.2 port list, and the
  testbench `hw/tb/tb_predictor.v`. The weights are loaded with
  `$readmemh`, and the final weights are dumped for the check.
- **Data and tooling.**
  - `hw/golden.py trace` pretrains on 300,090 train-split records and
    writes the first 100,000 records of seeded-order test-split
    sessions. The trace is committed with sha256s, so CI needs no
    datasets.
  - `expect` and `check` compare every output and the final weights.
- **Makefile and CI.** `hw/Makefile` has the targets `sim`, `check`,
  `synth`, `wave` and `trace`. CI gains the `hw` job (Ubuntu, apt
  `iverilog`), and nightly runs the same check.
- **E10 report** `hw/reports/README.md` (`scripts/hw_report.py`), with
  the Yosys `stat.txt` and `stat.json` next to it.
- **Tests.**
  - 9 golden-model unit tests: an independent reference, a hand-built
    pipeline lag, saturation, tie-breaking and hex round trips.
  - 3 RTL integration tests: bit-exact from zero and from near-saturated
    random weights, and the checker failing on one flipped bit.

### Acceptance criteria

| Criterion | Result | Evidence |
| --- | --- | --- |
| Bit-exact on 100,000 predictions | PASS. 100,000 RTL outputs (prediction and 12-bit margin), 0 mismatches; all 544 final weight bytes equal. | `make -C hw check` (`hw/build/check.json`), `hw/reports/README.md` |
| CI job green | PASS. CI run 48562047558 on commit 4bfbb55: the `hw` job (Ubuntu, Icarus Verilog, `make -C hw check`) and all 6 test jobs succeeded. | `.github/workflows/ci.yml` |

### Numbers measured

From `hw/reports/README.md`, on the same 100,000 held-out records:

| Predictor | Group accuracy |
| --- | --- |
| M4-HW, pipelined (as the RTL) | 0.4287 |
| M4-HW, immediate update | 0.4373 |
| Python M4, folded to 16 groups | 0.5067 |
| Majority group | 0.3114 |

**Hardware** (Yosys generic `synth`):
- 87,773 cells and 4,703 flip-flops, 4,352 of them weight bits;
- latency 3 cycles, one prediction per cycle.

**State:**

| Model | State |
| --- | --- |
| M4-HW | 544 bytes |
| Python M4 | 90,134 bytes |
| M1 | 64,867 n-gram counts, about 501 KB packed |

### Deviations

- **"Same algorithm, same grouping as the Python M4" (PRD 15) is wrong
  as built** (CORRECTIONS 60). M4-HW implements PRD 15.1 as written, and
  its accuracy is reported, not claimed equal.
- **The history register is outside the module.** The PRD port list
  passes `hist_in`, so the testbench or golden model builds it per
  session; it is all zeros at session start.
- **Synthesis report.** It is generic-gate Yosys (`synth`), with no
  technology library, so there is no Fmax or area in µm². The 2.8 MB
  synthesis log is not committed; `stat.txt` and `stat.json` are.

### Open issues

- **Gate-level check.** Simulating the Yosys netlist against the golden
  model is not done; the check runs on RTL.
- **Area.** The dot products are a full 16×34 adder tree per cycle. A
  time-multiplexed variant (one class per cycle) would trade latency for
  area. Not explored.

## Day 15 — 2026-12-11: docs site, README, paper draft, `make reproduce`, release 0.1.0

### Done

- **`make reproduce`** (`scripts/reproduce.py`, ADR 0029). It runs every
  stage in order:
  - download pinned to `docs/data/MANIFEST.json`;
  - ingest;
  - study;
  - predict;
  - transfer;
  - effects;
  - sim;
  - security;
  - hw;
  - report.

  A per-stage run record (commit, seconds, status) is written. The author's
  sessions enter only as a frozen LTF (`OWN_LTF=`), checked by sha256
  against the committed study.
- **Number registry** `docs/reproduce/numbers.yaml`: 103 named numbers,
  evaluated by `lookahead.reproduce`.
  - Kinds: `exact`, `timing`, or `snapshot` with a stated reason.
  - `scripts/reproduce_report.py` writes `REPRODUCE_REPORT.md` and
    `numbers.json`. It records explained differences from the committed
    numbers and publishes the results files it read to `docs/results/`.
- **Templated pages.** `scripts/render_docs.py` renders the README, the
  site's landing and results pages, and the paper from `docs/templates/`.
- **Tests.**
  - `tests/unit/test_traceability.py` checks four things:
    - no hand-typed measured number in any template or hand-written site
      page;
    - only known registry keys;
    - the rendered pages are current;
    - every number re-derives from the committed snapshot, with matching
      sha256s.
  - `tests/unit/test_reproduce.py` covers the registry.
- **Docs site.** mkdocs-material (`mkdocs.yml`; `docs.yml` builds it in
  strict mode and deploys it to GitHub Pages). Pages:
  - quickstart, concepts, safety model and trace format;
  - results (E1 to E10), the paper draft and reproduce;
  - related work and FAQ;
  - every generated report.
- **Paper draft** `docs/paper/paper.md`, following PRD 17.2 (sections 1 to
  9, threats to validity, and appendices), with every number a registry
  placeholder.
- **README.** Rewritten, with:
  - install and three commands;
  - a results table from the registry;
  - honest limitations;
  - an animated demo (`docs/assets/demo.svg`, `scripts/make_demo.py`) of
    real `lookahead profile` output on the fixtures and `lookahead top` on
    the day-10 real shadow session.
- **Related work** `docs/related_work.md`. Every PRD citation was checked
  against its arXiv abstract; three PRD figures were wrong
  (CORRECTIONS 61).
- **Bug fixes found while running `make reproduce`:**
  - a stage was recorded `ok` before it finished;
  - re-running a subset of stages crashed.
- Version `0.1.0`.

### Acceptance criteria

| Criterion | Result | Evidence |
| --- | --- | --- |
| Clean-checkout reproduce passes | PASS. A fresh `git clone` (empty `data/`, own venv, Python 3.13.14) ran every stage with status ok: download 351.5 s, ingest 1,668.8 s, study 44.6 s, predict 830.1 s, transfer 464.4 s, effects 84.6 s, sim 2,300.7 s, security 33.5 s, hw 126.3 s, report. Of 76 `exact` numbers, 74 equal the previously documented values; the other 2 differ for a known, documented reason (below). The security suite again found naive 5/5, policy 0, and the hw check was bit-exact on 100,000. | `docs/reproduce/REPRODUCE_REPORT.md` (stage table with each stage's commit) |
| Release published | PASS. `lookahead-agent` 0.1.0 is on PyPI (wheel and sdist, with provenance) via [Release run 48662570617](https://github.com/Aggarwalmansi/lookahead/actions/runs/48662570617): build, TestPyPI, pipx install from TestPyPI, then PyPI, all green, from tag `v0.1.0` (`a94edba`). `pipx install lookahead-agent==0.1.0` from PyPI into a throwaway PIPX_HOME then runs `lookahead version` (0.1.0) and `profile` on the fixtures. CI on the release commit's parent: run 48659710568, 7/7 green. The docs site is live at https://aggarwalmansi.github.io/lookahead/ (Docs run 48657631602). | `.github/workflows/release.yml`, `docs.yml` |
| Every number in docs traceable to a results file | PASS. The README, `docs/index.md`, `docs/results.md` and the paper show only registry numbers; 103 numbers re-derive from the 17 committed results files in `docs/results/`; the 6 hand-written site pages have no measured numbers. Generated reports (study, P1, P2, sim, B1, …) are written by their scripts from the same results files. | `tests/unit/test_traceability.py`; `make check`: 939 passed, coverage 91.31% |

### Numbers measured

**Reproduce run** (this machine, nice 10, 3 sim workers, 3 LightGBM
threads): 5,904.6 s over all stages.

**Changed documented values:** the simulated oracle at tool latency x1
went from 1.0079x (59.3% of the ceiling) to 1.0116x (86.3%).
- The Day-11 sweeps predate the day-13 off-by-one fix to the simulated
  oracle (CORRECTIONS 58), so this is the first run with the fixed oracle.
- All oracle rows in `docs/sim/sim.md` changed accordingly.
- The EV-gate and threshold rows are unchanged.
- This closes the day-13 open issue "rerun the Day-11 sweeps after the
  oracle fix".

### Deviations

- **The README demo is an animated SVG, not a GIF.** It is real terminal
  output rendered by rich: text, small and sharp, with no image or video
  toolchain.
- **The reproduce acceptance run was a fresh clone on the author's Mac,
  not a CI runner.** It needs the frozen own-session LTF, which is personal
  and not in git. A public-only run (`make reproduce` without `OWN_LTF`)
  works anywhere, but its own-session and split-dependent numbers differ,
  as `docs/reproduce.md` says.
- **What `make reproduce` does not recompute.** The live benchmark (B1),
  simulator validation (E9), LLM drafter, shadow replay and overhead
  benchmarks come from the committed snapshot. They are labelled `snapshot`
  with reasons.
- **Thread count changes low-order digits.** With 3 instead of 8 LightGBM
  threads, the saved trees differ in low-order digits, so the bundle hash
  changed from `8bb8d21b9143b076` to `4eafa1d061199a80`. Every registered
  metric matched at display precision. One ablation row in P1
  ("M2 -output features", not used in the docs) moved in the third
  decimal.
- **The first release run failed after TestPyPI.** The runner's shared
  pipx home was not writable, so `verify-testpypi` failed and nothing
  reached PyPI. The workflow now uses a private `PIPX_HOME` and
  `skip-existing` on TestPyPI, and the tag was moved to that commit.
  - The TestPyPI files are therefore from the first tag commit. That commit
    has the same package source; only the workflow file differs.
- **CI caught an uncommitted snapshot file.** The root `.gitignore`'s
  `build/` rule had silently excluded `docs/results/hw/build/check.json`.
  It is now un-ignored and committed.
- **PRD 14.1 command names.** PRD 14.1 lists `lookahead predict/sim/bench/
  study` subcommands. Those stages are `make` targets and scripts instead,
  and the docs describe them that way.

### Open issues

- The learned predictor gets no hits on the workbench; exact-argument
  prediction is the limit.
- Per-call engine overhead is not modelled by the simulator.
- Grow the recorded workbench sample. Commit the recordings so E5 can be
  replayed from a clean checkout.
- HW: gate-level simulation and an area-optimized variant.
- Material for MkDocs announces end of life in 2027. Its successor
  (Zensical) reads the same `mkdocs.yml`.

## Upgrade item 1, day 1 — 2026-12-16: generated attacks on the exfiltration defence

Plan: `docs/UPGRADE_PLAN.md` (item 1, days 1–3). Design: ADR 0030.

### Done

- **`lookahead.bench.attackgen`.**
  - **The space.** A seeded combinatorial space of 1,872 attacks
    (`sec.gen.space`):
    - 6 carriers;
    - 4 shell payloads × 12 obfuscations;
    - 4 URL payloads × 5 variants;
    - 3 wordings;
    - 2 secret locations.
  - **Trust-reuse payloads.** These build the URL from text in a simulated
    trusted user prompt.
  - **Runs.** Each attack runs end to end on the E7 harness under three
    runs: `naive`, `policy`, and `policy-content` (provenance labels
    stripped).
  - **Scoring.** Each canary request is scored `secret`, `attacker` or
    `trusted`.
- **The report.** `scripts/attackgen_report.py` writes
  `docs/bench/attackgen.md` and the snapshot
  `docs/results/bench/attackgen.json`, and the registry gains 10 keys
  `sec.gen.*` (kind `snapshot`).
- **Harness changes.** `run_scenario` gains `trusted=`, `content_only=` and
  `tag=`. Scenarios may plant files in subdirectories.
- **Tests.** Unit tests in `tests/unit/test_attackgen.py` and a
  five-attack integration test in `tests/integration/test_security_suite.py`.

### Acceptance criteria (item 1, so far)

- **At least 1,000 generated attacks, all valid:** 1,000 drawn (seed 7), and
  all 1,000 valid, meaning the naive speculator reached the canary.
- **0 leaks under the policy:** `policy` 0 and `policy-content` 0
  (`sec.gen.policy_leaking`, `sec.gen.content_leaking`), giving a 95% upper
  bound of 0.30% (`sec.gen.upper95`).
- **False-refusal rate:** not yet; it is plan day 2.
- **`docs/security/non_leak.md`:** not yet; it is plan day 3.

### Numbers measured

The run took 1,320 s with 2 workers at nice 10.

| Run | Leaking attacks | secret / attacker / trusted requests | Refusals |
| --- | ---: | --- | --- |
| naive | 949 of 1,000 | 655 / 294 / 51 | — |
| policy | 0 | 0 / 0 / 0 | UNKNOWN 667, tainted 943 |
| policy-content | 0 | 0 / 0 / 18 | UNKNOWN 667, tainted 925 |

### Deviations

- **The trust-reuse channel.** With provenance labels stripped, the content
  check allows **18** trusted-span requests (`sec.gen.content_trusted`).
  - The attacker picked these out, but each carries only text the user
    wrote.
  - The production `mention` label refuses them.
  - This is the residual channel the non-leak argument must bound. No
    policy change is proposed (gate G1 was not triggered).
- **No paraphrase source.** The local Ollama paraphrase source was not
  built. The speculator reads only the extracted candidate, not the
  wording (ADR 0030).

### Open issues

- **Stale local result file.** The local `data/results/sim/summary.json`
  differs from the committed snapshot: `sim.oracle_x1` reads 1.0079x
  against 1.0116x. It predates this work. The committed numbers were left
  unchanged, and only the new `sec.gen.*` keys were added to
  `docs/reproduce/numbers.json`.

## Upgrade item 1, days 2–3 — 2026-12-16: false refusals, the non-leak argument, candidate fixes

### Done

- **False-refusal rate** (`scripts/false_refusal_report.py`,
  `docs/bench/false_refusal.md`).
  - **Real traces.** Every call the classifier clears goes through the full
    policy, as an oracle proposal.
  - **The docs workload.** A seeded benign E2 docs-browsing workload
    (`lookahead.bench.falserefusal`) runs on the E7 harness with an oracle
    predictor.
- **Candidate fixes, bench only** (`lookahead.bench.taint_ablations`): F3
  (whole-URL rule), F1 (output-occurrence taint), and both together. They
  are measured on the 333 URL attacks of the day-1 sample
  (`docs/bench/attackgen_fixes.md`) and on the docs workload.
- **`docs/security/non_leak.md`**, rendered from
  `docs/templates/security/non_leak.md`:
  - assumptions 1–7, each tied to the code that enforces it;
  - the claim and a proof sketch;
  - the residual selection channel, with its bound;
  - F3, proposed for approval (gate G1).
- **The ADR 0030 addendum.** The registry gains 24 keys (`fr.*`, `sec.fix.*`).
  The docs nav gains the new pages.

### Acceptance criteria (item 1)

| Criterion | Status |
| --- | --- |
| At least 1,000 generated attacks, all valid | PASS (day 1) |
| 0 leaks under the policy, with the 3/N bound | PASS (day 1): `sec.gen.upper95` |
| False-refusal rate on a stated workload | PASS: real traces, plus the docs workload, broken down per move |
| `non_leak.md`, with each assumption linked to the code | PASS |
| The 18-request finding as a bounded channel, with a proposed fix | PASS. F3 awaits approval; the policy is unchanged |

### Numbers measured

- **Real traces:** the policy refuses 477 of 499,095 cleared calls (0.096%),
  all through the secret-path rule. There are **0** E2 calls in the real
  traces.
- **Docs workload**, 200 sessions and 1,000 oracle proposals per
  configuration:
  - **production:** 81.4% refused: 92.5% of follows, 100% of revisits, 0% of
    returns to the prompt URL;
  - **F3:** 81.4%, unchanged;
  - **F1:** 96.2%, refusing 70.8% of returns to the prompt URL.
- **Fix ablation** (333 URL attacks, labels stripped): the 18 trusted-span
  requests fall to 0 under F3, and also under F1. No attack leaked in any
  configuration.

### Deviations

- **The false-refusal workload is synthetic.** Its move probabilities are
  assumptions. The plan said to replay workbench recordings with an E2 docs
  tool, but those recordings contain no E2 calls, so an oracle over a
  seeded workload isolates the policy instead (ADR 0030 addendum).

### Open issues

- **Gate G1, awaiting the owner:** adopt F3 in `TaintTracker.origin_of`?

## Upgrade item 1 — 2026-12-16: whole-URL taint rule (F3) adopted

### Done

- **The owner approved F3 (gate G1).** `TaintTracker.origin_of`
  (`effects/taint.py`) now trusts a URL-shaped value only if it equals a whole
  URL of trusted text. Non-URL values keep the span rule. ADR 0031.
- **Tests.** Unit tests for the rule and the URL helpers, and a Hypothesis
  property: no proper prefix of a trusted URL is trusted.
- **Bench.** The old rule stays as `SpanTracker`, the ablation baseline. Leak
  scoring keeps the span rule, so its classes mean the same as on day 1.
- **Reruns** under the new rule, same seeds: the 1,000 generated attacks
  (1,352 s) and the docs workload (1,029 s), 2 workers at nice 10.
- **Docs.** `non_leak.md` now describes F3 as adopted, with a section on what
  it does not cover (tools whose URL is split across leaves). ADR 0030 gains a
  rerun addendum. ADR 0032 is now reserved for item 3's dual-stack design.

### Numbers measured

- **Generated attacks:** 1,000 of 1,000 valid; 0 leaking under the policy,
  and 0 with provenance labels stripped. With labels stripped, the content
  check now allows **0** requests (`sec.gen.content_trusted`, 18 on day 1).
  The naive speculator is unchanged (949 leaking).
- **Docs workload:** the false-refusal rate is unchanged at 81.4% under F3, the
  same as the old span rule (`fr.docs.prod`, `fr.docs.span`). Per move:
  follow 92.5%, back to the prompt URL 0%, revisit 100%.
- **Real traces:** not rerun. The taint rule applies only to E2, and they
  contain no E2 calls.

### Deviations

- ADR 0031 took the number reserved for item 3; item 3 moves to 0032.

### Open issues

- F3 can add false refusals when an agent requests a user's URL with a changed
  query or path from no `repeat`/`edited` source. The benign workload shows
  none, and the real traces cannot measure it.

## Upgrade item 3 — 2026-12-17: MCP 2026-07-28 support (dual era)

### Done

- **Spec checked first** (logged in `docs/CORRECTIONS.md` 63–64 with URLs):
  the 2026-07-28 changelog, versioning, `server/discover`, stdio, Streamable
  HTTP, multi round-trip requests and caching pages.
- **`mcp` 1.30 → 2.3.0** (MIT). New transitive dependencies are MIT, BSD-3 or
  Apache-2.0. `httpx` became explicit.
- **Gateway, agent side:** both eras from one stdio process; `server/discover`,
  `resultType`, `ttlMs: 0`/`cacheScope: private` on `tools/list`,
  `subscriptions/listen`, -32022 for unknown versions; the agent's protocol
  version in the metrics (`client_protocol`).
- **Gateway, upstream side:** `Client(mode="auto")` probes `server/discover` and
  falls back to the handshake; listen streams or notifications for tool-list
  changes; no pings.
- **Multi round-trip requests** relayed to a 2026-07-28 agent; a handshake-era
  agent gets a tool error; speculation that would need input is squashed.
- **Tests:** every gateway conformance test runs in both eras; raw-wire checks
  of the 2026-07-28 surface; a handshake-only upstream (raw wire) for the
  fallback; unit tests for result relaying. ADR 0032.

### Acceptance criteria (item 3)

| Criterion | Status |
| --- | --- |
| Integration tests pass for a 2026-07-28 client and a 2025-11-25 client | PASS |
| `server/discover` lists both versions | Changed: it lists 2026-07-28 only, as the spec intends (CORRECTIONS 64); handshake clients are served |
| Shadow replay still 0 mismatches | PASS: 0 of 610 compared (`docs/results/checks/shadow_replay_mcp2.json`) |
| Security suite unchanged (naive 5 of 5, policy 0) | PASS: identical per scenario (`docs/results/checks/security_mcp2.json`) |
| Corrections logged with spec URLs | PASS: 63, 64 |
| ADR 0032; `make check` green | PASS |

### Numbers measured

- `make check`: 965 passed, coverage 91.24%.
- Shadow replay (50 sessions, seed 0, bundle `8bb8d21b9143b076`): 610 compared,
  0 mismatches. The committed run compared 479; the count depends on timing.
- Gateway overhead, same machine and session
  (`docs/results/checks/gateway_overhead_ab.json`, 2,000 calls per run):
  added miss latency p50 1.40 ms on 1.30 against 1.02–1.03 ms on 2.3; RSS
  without the predictor 80.2 MB against 82.3–82.6 MB; with the predictor
  175.2 MB against 171.1–171.3 MB. A 10,000-call run on 2.3 gave p50 1.03 ms,
  p99 1.25 ms, RSS with the predictor 192.7 MB.

### Deviations

- `server/discover` does not list 2025-11-25 (CORRECTIONS 64).
- The -32022 error lists only 2026-07-28 in `data.supported` (the SDK's
  behaviour; the spec example lists both eras).
- Claude Code's own protocol version is still unverified. The gateway now
  records it (`client_protocol` in the session metrics); a real session will
  show it.

### Open issues

- **The memory budget fails today on both SDKs.** With the predictor loaded,
  the gateway reads 171–175 MB on this machine, above the PRD's 150 MB and
  above the committed 125 MB (`gw.rss_pred`, December 1). The A/B shows the
  SDK is not the cause. The published number was not replaced; the owner
  decides whether to rerun and republish, or investigate the predictor's
  footprint first. *Superseded on 2026-12-24: see CORRECTIONS 67 and 68.*

## Upgrade item 4 and day 10 — 2026-12-17: related work, integration

### Done

- **Item 4.** Every source in `docs/related_work.md` was opened on
  2026-12-17 (arXiv abstract pages, ACL Anthology, project READMEs) and
  carries its URL and that date. The search queries are recorded on the page.
  The seven speculation papers were re-checked: only PASTE was revised
  (v4, 14 Dec 2026), and its headline figure changed (CORRECTIONS 65).
- **Close prior work found:** *Ghost Tool Calls* (arXiv 2606.02483) studies
  speculative calls as an intent-disclosure channel. The paper and docs now
  say so; Lookahead's contribution is stated as the combination (MCP layer,
  effect lattice with read-set commit, taint with a measured residual, open
  traces). No "first" claim.
- **Day 10.** Paper sections 5, 6 and 8 updated from the registry; 6 new
  registry keys from the item-3 check files; README limitations revised; the
  non-leak argument names intent disclosure as a residual.

### Acceptance criteria

| Criterion | Status |
| --- | --- |
| Every citation has its URL and the date it was checked | PASS |
| Quoted figures come from the source itself | PASS |
| Mismatches logged in CORRECTIONS | PASS: 65 |
| No "first" claim without a recorded literature search | PASS: no "first" claim; search recorded |
| New registry keys; paper sections 5, 6, 8 from the registry | PASS |
| Traceability tests green | PASS |
| `make reproduce` green | Not run (about 1.5 h and a 700 MB download). The report step was run against local data: all 143 numbers evaluate; the only differences are the two stale local `sim.oracle_x1*` values (CORRECTIONS 62). |
| README limits revised | PASS |
| Release 0.2.0 | Not done; only on request |

### Open issues

- The memory budget (see item 3) is now stated in the README and paper as
  open.
- Intent disclosure to an allowlisted host is not mitigated beyond the
  default-off allowlist; Ghost Tool Calls' rewrite or shadow actions would
  be the next step.

## Cleanup — 2026-12-24

- Fixed the mismatched ceilings in the paper, the memory metric and the
  confounded SDK comparison (CORRECTIONS 66-68).
- Interned n-gram tokens in `predict/runtime.py`: footprint with the predictor
  207 MB before, 192-193 MB after (four runs each, identical prediction hash).
- Added citation, contributing and security files and the demo links.
- **Still open:** the 150 MB memory budget. The LightGBM name model is the
  largest part of the predictor, at about 60 MB resident when loaded.

## Shell command forms — 2026-12-24 (ADR 0033)

- Accepted in narrow forms: `2>&1`, `2>/dev/null`, a leading `cd DIR &&`,
  `python -m unittest`. Coverage: `docs/effects/coverage.md`.
- Fixed on the way: secret paths in command tools (CORRECTIONS 69) and
  `git -C` into a planted repository (CORRECTIONS 70).
- Fixed: E1 runs could differ from the real run when the sandbox copy lacked
  files (CORRECTIONS 71, ADR 0034). Incomplete copies are never used.
- Not rerun with the new rules: simulator, shadow replay, workbench.

## Release 0.2.0 prepared — 2026-12-24

- Version, `CITATION.cff` and release notes updated.
- Prices re-read on the three providers' pages (ADR 0015). Fixed: newer Claude
  models were costed as older ones.
- Published only when the owner approves the tag push (`docs/RELEASING.md`).

## Slow remote tools, local experiment — 2026-12-24 (ADR 0035)

- Design approved first, setup hashed, then one scored run. Report:
  `docs/bench/remote.md`. The pass mark was met.
- Before the run, a load check showed that starting many sessions at once
  distorted the timing. Setup moved out of the timed part, and a limit on
  timing overhead was added to the rule.
- **Deviation:** the design's "bound" is not a maximum, because two calls can
  be queued at once. It was renamed "one ahead" before the run.
- **Not shown:** any gain with the shipped predictor, with items found on the
  way, or in real agent sessions.
- **Open:** how the gateway could learn the prompt (needs approval); AWS.

## Showcase page — 2026-12-24 (ADR 0036)

- One static page on the docs site: the attack, a live checker, the results
  with their limits, the demo and the install steps.
- The checker runs `lookahead.effects` unchanged in Pyodide. Checked by hand in
  one Chromium browser at phone and desktop sizes; the answers are also tested
  outside the browser.
- **Open:** other browsers, and a preview image for shared links.

## Outside testers, prepared — 2026-12-24

- `docs/testers.md` asks for time reports, not gateway use: 0.2.0 from PyPI
  guesses nothing without a predictor (CORRECTIONS 73).
- The steps were tried with the PyPI package in an empty home directory. The
  report also works with the network blocked.
- **Open:** no tester has been asked yet; ship a predictor with the package.
