# Lookahead — Product Requirements Document

Speculative execution, prediction and caching for AI coding agents · v1.0 · Nov 28, 2026 · @consistent ji

## 0. How to use this document (read first, Claude Code)

This PRD is the single source of truth for building Lookahead in 15 working days. Build strictly in the order of Section 18, and do not start a day until the previous day's acceptance criteria pass.

**Hard rules for the builder**

1. Read the whole PRD before writing code. Then write `CLAUDE.md` at the repo root that summarises conventions from this section.
2. Never fabricate a number. Every metric, figure and table in README, docs or paper is produced by a script in `scripts/` from data on disk.
3. Every non-trivial design choice gets an ADR in `docs/adr/NNNN-title.md` (context, options, decision, consequences). Section 19 lists the required ADRs.
4. Free and open source only. No paid APIs, no paid services, no GPU requirement. Allowed licences for dependencies: MIT, BSD, Apache-2.0, MPL-2.0, PSF, ISC. Record each dataset's licence in `data/MANIFEST.json`.
5. Safety defaults are conservative: unknown tools are never speculated; shadow mode is the default for the first run.
6. No secrets in the repo. `.env` is gitignored; `.env.example` lists variable names only.
7. Ask the human before: changing the effect lattice (Section 7), adding any network egress, or using a dataset whose licence is unclear.
8. If a fact in this PRD turns out wrong when checked (file formats, API limits, prices, library APIs), verify against the real source, fix the code, and log the correction in `docs/CORRECTIONS.md`.

**Code conventions**

- Python 3.11+, `src/` layout, managed with `uv`. Type hints everywhere; `mypy --strict` on `ltf/`, `effects/`, `engine/`, `predict/`.
- `ruff` for lint and format; `pytest` + `hypothesis` for tests; `pre-commit` runs both.
- Pure functions where possible. All I/O behind small interfaces so tests can inject fakes and fake clocks.
- All randomness takes an explicit seed. All time goes through a `Clock` interface (real monotonic clock in production, virtual clock in the simulator and tests).
- Logging via `structlog` to JSON. No `print` in library code.
- Each module has a `README.md` stating its purpose, public API and invariants.

**Definition of done for any feature**: code, tests, docs, an entry in `CHANGELOG.md`, and its acceptance criteria from Section 18 demonstrably passing.

## 1. Product overview

Lookahead treats a coding agent as a stalling in-order processor and applies microarchitecture ideas to it: measure the stalls, predict the next tool call, execute safe calls early, and commit results only when the agent actually asks.

**Problem.** Coding agents run a strict loop: model thinks, calls a tool, waits, thinks again. Tool waits (tests, builds, network MCP calls) and prompt-cache misses cost developers time and money. Research prototypes show speculative tool execution helps, but no free, agent-agnostic, safe tool exists that a developer can install today.

**Thesis.** Measure first, then speculate only where expected value is positive and correctness is provable. Report honestly where it does not help (Amdahl's law bounds the gain by the hideable tool fraction).

**One-line pitch.** `pipx install lookahead-agent`, run `lookahead profile`, and see where your agent waits, what it costs, and how much Lookahead can recover.

### Personas

| Persona | Who | What they want | Entry point |
| --- | --- | --- | --- |
| P1 Daily coder | Developer using Claude Code, Cursor, Codex CLI or Cline | Faster sessions, lower bill, zero setup risk | `lookahead profile`, then `lookahead gateway wrap` |
| P2 Agent builder | Team building agents on MCP | Lower tail latency and cost in production agents | Python library + gateway |
| P3 Researcher / recruiter | Systems or ML reader | Rigorous numbers, open data, reproducible method | Paper, study, `make reproduce` |

### Goals (v0.1, end of day 15)

| ID | Goal | Measured by |
| --- | --- | --- |
| G1 | Profiler gives a correct time and cost breakdown of real Claude Code sessions | Decomposition sums to wall time within 2%; validated on hook-recorded sessions |
| G2 | Open measurement study of where coding agents spend time | Study report + 5 figures from at least 10,000 public trajectories and my own sessions |
| G3 | Calibrated next-tool predictor beating the n-gram baseline | Top-1 name accuracy and exact-call accuracy on repo-held-out test set; ECE below 0.05 after calibration |
| G4 | Lossless speculation | Zero observable divergence in shadow mode and in property tests; formal invariant documented |
| G5 | Measurable speedup where tools matter | Wall-time reduction with 95% CI on the replay benchmark; waste reported alongside |
| G6 | Shipped and usable | PyPI release, docs site, install-to-first-report under 60 seconds |

### Non-goals (v0.1)

- No changes to model inference, KV-cache serving or GPUs.
- No speculation of tools with external side effects (push, post, send) — ever.
- No cloud service, accounts or telemetry. Everything runs locally.
- No replacement of agent frameworks; Lookahead plugs in beside them.
- Not accelerating agents' built-in tools that bypass MCP (observed only).

### Research questions

1. **RQ1 — Where does time go?** What fraction of coding-agent wall time is model time, tool time, human time and overhead, and what is the Amdahl ceiling for tool hiding?
2. **RQ2 — How predictable are tool calls?** How accurately can the next tool name and exact arguments be predicted, and does a predictor trained on one agent or model transfer to another?
3. **RQ3 — What speedup is safely achievable?** Speedup and waste of EV-gated speculation vs baselines, as a function of tool latency share.
4. **RQ4 — Does calibration matter?** Does EV gating on calibrated probabilities dominate fixed-threshold gating on the speedup–waste frontier?
5. **RQ5 — Is speculation a security risk?** Can speculative execution leak data (speculative exfiltration), and does the taint-and-effect policy close it, at what cost in speedup?

### Success metrics after launch (tracked, not promised)

PyPI downloads per week, GitHub stars, issues opened by strangers, opt-in shared reports, median recovered minutes per user-week. No automatic telemetry: users can paste `lookahead report --share` output voluntarily.

## 2. Related work and novelty claims

Speculative tool execution for agents is an active 2025–2026 research topic, so Lookahead must not claim the idea; its contribution is a safe, agent-agnostic, deployable system plus an open measurement study and a new security analysis.

### Closest prior work (verify each and expand in `docs/related_work.md`)

| Work | What it does | How Lookahead differs |
| --- | --- | --- |
| [PASTE (Microsoft Research, 2026)](https://arxiv.org/abs/2603.18897) | Pattern-aware speculative tool execution in agent serving; reports 48.5% lower average task time | Lookahead sits at the MCP protocol layer on the user's machine, needs no serving-system change, and adds a formal effect model and exfiltration analysis |
| [Speculative Actions (ICLR 2026)](https://www.cs.columbia.edu/~kkaffes/papers/speculative-actions-iclr26.pdf) | Faster model predicts next actions; up to 55% next-action accuracy, up to 20% latency reduction; cost–latency analysis | Lookahead uses cheap learned predictors (no extra LLM calls) and an explicit EV gate on calibrated probabilities; LLM drafter is a baseline |
| [TomasuLLM (2026)](https://arxiv.org/pdf/2609.38201) | Out-of-order tool execution for coding agents with correctness preservation; gains scale with tool latency | Closest in spirit. Lookahead differs in deployment (drop-in gateway for existing agents), coherence via read-sets, taint-based egress policy, and open trace data |
| [Speculative Macro Commit (2026)](https://arxiv.org/pdf/2609.03236) | Drafter model executes future macro-actions, authoritative model commits | Different mechanism (two models); cited as a baseline family |
| [Speculate with Memory (2026)](https://arxiv.org/pdf/2607.12236) | Uses memory of past trajectories to raise speculation hit rate | Lookahead's online n-gram/mixture predictor is the same insight; compare in related work |
| [SPORK (2026)](https://arxiv.org/pdf/2607.03333) | Self-speculative forking; measures tool wait share (16% tau2-bench, 19% GAIA) | Supports our Amdahl framing; Lookahead measures the same for coding agents on real user sessions |
| [Don't Break the Cache (2026)](https://arxiv.org/html/2601.06007) | Evaluates provider prompt caching for agents; 45–80% cost savings | Lookahead's cache module builds on this; cache auditing is not claimed as novel |
| Cache audit tools ([TokenBill](https://pypi.org/project/tokenbill/), [CacheCatch](https://www.producthunt.com/products/cachecatch), [prefixcash](https://pypi.org/project/prefixcash/), [CacheLens](https://pypi.org/project/cachelens)) | Detect prompt-cache breakers in traces | Crowded space; Lookahead includes it as one module, not the headline |

Classic systems foundations to cite: Tomasulo's algorithm (1967); two-level adaptive branch prediction (Yeh & Patt, 1991); perceptron branch prediction (Jiménez & Lin, 2001); ARC cache (Megiddo & Modha, 2003); "The Tail at Scale" hedged requests (Dean & Barroso, 2013); Spectre (Kocher et al., 2019); Amdahl's law (1967).

### Novelty claims (each must be backed by an experiment in Section 17)

1. **N1 Protocol-layer speculation.** First open-source, agent-agnostic speculative executor at the MCP layer that works with unmodified agents and models.
2. **N2 Effect lattice with commit semantics.** A tool-effect classification with a lossless-commit invariant (read-set versioning), tested by property-based tests and shadow mode on real sessions.
3. **N3 Speculative exfiltration.** Identification of a Spectre-like channel in agent speculation (attacker-influenced content steering speculative network calls) and a taint-plus-effect policy that closes it, with measured speedup cost.
4. **N4 Calibrated EV gating.** Speculation decided by expected value (calibrated probability × hideable latency × value of time vs waste), with budget-constrained candidate selection, compared against fixed thresholds.
5. **N5 Open measurement study and trace format.** Where coding agents spend time across public trajectories and real Claude Code sessions, released with the Lookahead Trace Format (LTF) and conversion tools.

**Rule:** before any public claim of "first", the builder runs a fresh literature search (arXiv, Semantic Scholar, GitHub) and records the date and queries in `docs/related_work.md`. If a prior system already does N1, reword the claim to the specific combination.

## 3. System architecture

Lookahead is one Python package with two planes: an offline plane (ingest, profile, train, simulate, benchmark) that works on traces, and an online plane (the MCP gateway with the speculation engine) that sits between an agent and its tools.

```mermaid
flowchart LR
  subgraph OFF[Offline plane: works on recorded traces]
    SRC[Sources: Claude Code logs, hooks, datasets, reference agent] --> ING[Ingest adapters: convert + canonicalise to LTF]
    ING --> LTF[(LTF store: JSONL live, Parquet + DuckDB, hashes only)]
    LTF --> PROF[Profiler + cache audit]
    LTF --> SIM[Simulator: replay on virtual clock]
    LTF --> TRAIN[Predictor training: n-gram, GBDT, perceptron]
  end
  subgraph ON[Online plane: between agent and tools]
    AG[Coding agent: Claude Code, Cursor, Codex, Cline] --> GW[MCP gateway: pooling, hedging, rate limits]
    GW --> ENG[Speculation engine: predict, EV gate, buffer, coherence]
    ENG --> TOOLS[Tools: MCP servers + built-in tools]
  end
  TRAIN -- trained model --> ENG
  ENG -- every call logged --> LTF
```

The same engine code runs in the gateway, the simulator and tests; the offline plane trains the model the online engine uses, and the online engine logs every call back into the trace store.

### Data flow

1. **Ingest** adapters convert Claude Code logs, hook events, public datasets and reference-agent runs into the Lookahead Trace Format (LTF).
2. **Store**: LTF lives as JSONL (append-only, live) and is compacted to Parquet; analytics run through DuckDB.
3. **Offline plane**: profiler and cache analyzer read LTF → reports; predictor trainer reads LTF → model artifacts; simulator replays LTF through the real engine code with a virtual clock.
4. **Online plane**: agent → gateway (MCP server side) → engine (predictor runtime, effect policy, EV gate, scheduler, speculative result buffer, result cache, coherence) → upstream MCP servers or Lookahead's built-in tool server. Every call is written back to LTF with its speculation outcome.
5. **UX**: CLI, live terminal view (`lookahead top`) and a single-file HTML report.

**Key design rule:** the engine is a pure library with injected `Clock`, `Executor` and `FileSystemView` interfaces. The same engine code runs in the gateway (real clock), the simulator (virtual clock) and tests (fake everything). This guarantees the simulator measures the real system.

### Repository layout

```
lookahead/
  pyproject.toml  README.md  LICENSE (Apache-2.0)  CLAUDE.md  CHANGELOG.md  Makefile
  docs/            adr/  paper/  study/  related_work.md  CORRECTIONS.md  (mkdocs site)
  src/lookahead/
    ltf/           schema.py  io.py  validate.py  canonical.py  vocab.py
    ingest/        claude_code_logs.py  claude_code_hooks.py  hook_entry.py
                   nebius_swe_agent.py  open_swe_traces.py  mini_swe_agent.py
    profile/       decompose.py  critical_path.py  amdahl.py  report.py  study.py
    cachelens/     radix.py  providers.py  simulate.py  breakers.py  pricing.yaml
    effects/       lattice.py  registry.yaml  classify.py  shell.py  taint.py  policy.py
    predict/       features.py  ngram.py  gbdt.py  seqmodel.py  perceptron.py
                   args.py  mixture.py  calibrate.py  evaluate.py  runtime.py
    engine/        buffer.py  ev_gate.py  select.py  scheduler.py  arc.py
                   coherence.py  merkle.py  sandbox.py  metrics.py  engine.py
    gateway/       server.py  upstream.py  hedging.py  breaker.py  ratelimit.py
                   builtin_tools.py  wrap.py  config.py
    sim/           events.py  latency_models.py  replay.py  sweep.py  validate.py
    agent/         llm.py  fallback.py  record_replay.py  runner.py
    bench/         tasks.py  workbench/  run.py  stats.py  security.py
    ui/            cli.py  top.py  html_report.py  templates/
  hw/              rtl/predictor.v  tb/tb_predictor.v  golden.py  Makefile
  scripts/         download_datasets.py  build_study.py  train.py  make_figures.py  reproduce.sh
  tests/           unit/  property/  integration/  e2e/  fixtures/
  data/            (gitignored) raw/  ltf/  models/  results/
```

### Tech stack (all free)

| Concern | Choice | Why |
| --- | --- | --- |
| Env and packaging | `uv`, `hatchling`, PyPI | Fast, reproducible lockfile |
| Schemas | `pydantic` v2 | Validation + JSON schema export |
| Async runtime | `asyncio` + `anyio`, `httpx` (HTTP/2) | MCP SDK is async; connection pooling |
| MCP | Official `mcp` Python SDK | Protocol correctness |
| Analytics | `duckdb`, `pyarrow` (Parquet), `pandas` | Fast local SQL over millions of steps |
| ML | `scikit-learn`, `lightgbm`, `torch` (CPU) | All CPU-capable; Kaggle free GPU optional |
| Datasets | `datasets` (Hugging Face) streaming | Sample without full download |
| File watching | `watchdog` | Cross-platform coherence events |
| CLI / TUI | `typer`, `rich` | Good UX with little code |
| Reports | `jinja2` + `matplotlib` (inline SVG) | Single self-contained HTML file, no server |
| Tokens | `tiktoken` (approximate counts, labelled as estimates) | Free; provider tokenizers differ |
| Testing | `pytest`, `hypothesis`, `pytest-asyncio`, `pytest-benchmark` | Property tests for invariants |
| Quality | `ruff`, `mypy`, `pre-commit`, GitHub Actions | CI on every push |
| Docs | `mkdocs-material` on GitHub Pages | Free hosting |
| Hardware | Icarus Verilog, Yosys, GTKWave | Free RTL simulation and synthesis estimates |
| LLM (benchmarks only) | OpenAI-compatible client → Gemini free tier, fallback Groq / Cerebras / OpenRouter free | No paid keys |

### Process model and config

- Gateway: one asyncio process per agent session, launched by the agent as a stdio MCP server; optional Streamable HTTP mode bound to `127.0.0.1` only.
- Config: `~/.lookahead/config.toml` (global) overridden by `.lookahead.toml` (project). Includes value of time (default 1,000 INR/hour, user-editable), budgets, allowlists, mode (`off` | `shadow` | `on`).
- State: `~/.lookahead/` holds traces, models and the hook spool. Nothing leaves the machine.

## 4. Lookahead Trace Format (LTF) v1

LTF is the one schema every module reads and writes: a session is an ordered list of steps, each step holds one LLM call and the tool calls it emitted, and every timestamp is explicit or marked as estimated.

### Records

**Session**

| Field | Type | Notes |
| --- | --- | --- |
| `ltf_version` | str | `"1.0"`; bump on breaking change |
| `session_id` | str (uuid) | Stable across re-ingest (hash of source path + source id) |
| `source` | enum | `claude_code_log`, `claude_code_hook`, `nebius_swe_agent`, `open_swe_traces`, `mini_swe_agent_live`, `simulated` |
| `agent` / `agent_version` | str | e.g. `claude-code` / `2.x` |
| `model` / `provider` | str | As reported by the source |
| `repo_id` | str | Hashed repo identity; used for leakage-free splits |
| `task_id` | str or null | Dataset instance id |
| `started_at` / `ended_at` | datetime (UTC) |  |
| `outcome` | enum | `resolved`, `unresolved`, `unknown`, `aborted` |
| `timing_quality` | enum | `exact` (hooks/live), `approximate` (log timestamps), `none` (datasets) |
| `licence` | str | Dataset licence for public sources |

**LLMCall** (one per step)

| Field | Type | Notes |
| --- | --- | --- |
| `step_idx` | int | 0-based within session |
| `t_request` / `t_first_token` / `t_end` | float (s, session-relative) or null |  |
| `input_tokens`, `cache_read_tokens`, `cache_write_tokens`, `output_tokens` | int or null | From provider usage when available |
| `cost_usd` | float or null | Computed from `cachelens/pricing.yaml` version recorded in `pricing_version` |
| `prompt_segments` | list | \`{kind: system |
| `stop_reason` | str | `tool_use`, `end_turn`, `max_tokens`, … |

**ToolCall** (zero or more per step)

| Field | Type | Notes |
| --- | --- | --- |
| `call_id` | str | Source id or generated |
| `step_idx`, `batch_idx` | int | Same `step_idx` + parallel batch = issued together |
| `tool_raw` | str | Original name, e.g. `Bash`, `mcp__github__get_issue` |
| `tool` | str | Canonical vocabulary (below) |
| `server` | str | MCP server name or `builtin` |
| `args_canonical` | JSON | Canonicalised args (below) |
| `args_key` | str | sha256 of `tool` + `args_canonical`; equality = same call |
| `effect` | enum | Effect class from Section 7, recorded at ingest |
| `t_issue`, `t_start`, `t_end` | float or null | Issue = model emitted call; start/end = execution |
| `wait_human_s` | float | Time spent in permission prompts, subtracted from tool time |
| `status` | enum | `ok`, `error`, `timeout`, `cancelled`, `denied` |
| `output_bytes`, `output_sha256`, `output_tokens_est` | int, str, int | Content itself is NOT stored by default |
| `output_features` | JSON | Small derived signals: `has_traceback`, `test_failed`, `n_paths_mentioned`, `paths_mentioned_hashes` |
| `spec` | JSON or null | \`{outcome: hit |

**Event** (session-level timeline items): `user_prompt`, `permission_request`, `permission_decision`, `compaction`, `session_start`, `session_end`, `subagent_start`, `subagent_stop`, with timestamps.

### Canonical tool vocabulary

`read_file`, `list_dir`, `search_text`, `search_files`, `edit_file`, `write_file`, `run_tests`, `run_build`, `run_lint`, `run_shell_read`, `run_shell_write`, `git_read`, `git_write`, `web_fetch`, `web_search`, `mcp_read`, `mcp_write`, `todo`, `subagent`, `submit`, `other`. Mapping tables live in `ltf/vocab.py`, one per source, with unit tests for every mapping.

### Canonicalisation rules (`ltf/canonical.py`)

- Paths: resolve relative to repo root, normalise separators, collapse `./` and `..`; absolute paths outside the repo become `<external>/basename` hashes.
- JSON args: sort keys, drop known-volatile fields (request ids, timestamps), normalise whitespace in shell commands.
- Shell: tokenise with `shlex`; commands that run tests (`pytest`, `npm test`, `go test`, `cargo test`, `tox`, `make test`) map to `run_tests` with the target list preserved.
- Line ranges in reads are kept (they change the result).

### Storage and privacy

- Live: JSONL, one record per line, `fsync` on session end. Compacted daily to Parquet partitioned by `source` and date.
- Privacy by default: file contents, prompts and outputs are never stored; only hashes, sizes, token counts and derived features. `--keep-content` opt-in exists for the user's own debugging only and is never used in shared data.
- A JSON Schema is exported to `docs/ltf/schema.json`; `lookahead ltf validate <file>` checks any trace.

## 5. Ingestion

Four adapters feed LTF: Claude Code session logs (approximate timing), Claude Code hooks (exact timing), public trajectory datasets (no timing, large scale), and the reference agent (exact timing, full prompts).

### 5.1 Claude Code session logs (`ingest/claude_code_logs.py`)

- Location: Claude Code stores per-project session transcripts as JSONL under `~/.claude/projects/<encoded-project-path>/<session-id>.jsonl`. **The format is undocumented and can change.** Day 2 starts by inspecting 3 real files and writing redacted fixtures to `tests/fixtures/claude_code/`.
- Parse tolerantly: unknown record types are counted and skipped, never crash. Detect format version from fields present; log a warning summary.
- Extract: assistant messages with `tool_use` blocks (name, input, id), user messages with `tool_result` blocks (matching `tool_use_id`, `is_error`), per-message timestamps, and `usage` (input, `cache_read_input_tokens`, `cache_creation_input_tokens`, output).
- Timing (approximate): tool time ≈ timestamp(tool\_result) − timestamp(tool\_use message). LLM time ≈ timestamp(assistant message) − timestamp(previous user/tool\_result message). Human time = gap between an `end_turn` and the next user prompt. Mark `timing_quality = approximate`; permission-prompt waits cannot be separated here, so report them as a known bias.
- Subagents and sidechains: keep `subagent` sessions linked by parent id; do not double-count their time in the parent.

### 5.2 Claude Code hooks recorder (`ingest/claude_code_hooks.py`, `hook_entry.py`)

- `lookahead hooks install [--project|--user]` backs up the settings file, then adds command hooks for `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PermissionRequest`, `PostToolUse`, `PostToolUseFailure`, `PostToolBatch`, `Stop`, `SessionEnd` (verify event names against current [hooks docs](https://code.claude.com/docs/en/hooks) on day 2).
- Each hook runs `lookahead-hook <event>`: reads JSON from stdin, appends one line `{event, wall_ns, mono_ns, session_id, tool_name, tool_input_hash, …}` to `~/.lookahead/spool/<session>.jsonl`, exits 0. It must never block or modify the tool call.
- Overhead budget: under 30 ms per hook including Python start-up; measure on day 2. If exceeded, switch to a tiny pre-compiled entry (`python -S`, lazy imports) or the hooks HTTP type posting to the gateway if running.
- `lookahead hooks uninstall` restores the backup byte-for-byte; `lookahead hooks status` shows what is installed.
- Merger: joins spool events with the session log by `session_id` and `tool_use_id`, producing `timing_quality = exact` sessions with permission waits separated.

### 5.3 Public datasets (`ingest/nebius_swe_agent.py`, `open_swe_traces.py`)

| Dataset | Size | Licence | Use |
| --- | --- | --- | --- |
| [nebius/SWE-agent-trajectories](https://huggingface.co/datasets/nebius/SWE-agent-trajectories) | 80,036 trajectories | CC-BY-4.0 | Predictor training and RQ2 |
| [nvidia/Open-SWE-Traces](https://huggingface.co/datasets/nvidia/Open-SWE-Traces) | 207,489 trajectories (SWE-agent + OpenHands) | Stated as usable commercially and non-commercially; verify card | Cross-scaffold transfer (RQ2) and scale |
| Optional: SWE-Gym OpenHands trajectories, SWE-smith trajectories | Varies | Check card | Extra held-out agents |

- `scripts/download_datasets.py --sample N --seed S` streams and samples; writes `data/MANIFEST.json` with dataset revision hash, licence, sample size, date.
- Default sample for the study: 20,000 nebius + 20,000 Open-SWE trajectories (fits a laptop). Full runs optional.
- These datasets have **no real timing**. They are used for predictability (RQ2), sequence statistics, and simulation with latency models fitted from exact-timing data (Section 12). Say this explicitly in every figure caption that uses them.

### 5.4 Reference agent (`ingest/mini_swe_agent.py`)

The reference agent (Section 13) writes LTF natively with exact timing and full prompt segments, so it is the gold source for simulator validation.

### 5.5 Splits (critical for research validity)

- Split by `repo_id`, never by trajectory: 70% train, 15% validation, 15% test repos. Trajectories of the same repo never cross splits.
- Additional held-out axes: by model (train on some models, test on others) and by scaffold (train SWE-agent, test OpenHands and real Claude Code).
- Splits are deterministic from a seed and saved to `data/splits/*.json`.

**Acceptance:** ingest of every fixture is lossless for tool order, names, args keys and usage; 100% of fixture tool\_use ids matched to results; ingestion of 20,000 dataset trajectories completes in under 10 minutes on a laptop.

## 6. Profiler and measurement study

The profiler answers RQ1 for one user in under 60 seconds, and the same code, run over public data, produces the measurement study that anchors the paper.

### 6.1 Time decomposition (`profile/decompose.py`)

For each session, wall time is split into disjoint intervals on one timeline:

```latex
T_{wall} = T_{llm} + T_{tool\_stall} + T_{human} + T_{overhead}
```

- `T_llm`: model is generating (request to end of response).
- `T_tool_stall`: no model request in flight and at least one tool executing. Parallel tools in one batch count once (union of intervals, not sum).
- `T_human`: waiting for user prompt or permission decision.
- `T_overhead`: everything else (client processing, gaps). Must be small; if above 5% investigate parser bugs.
- Implementation: sweep-line over interval endpoints (sort events, maintain active counters), O(n log n). Unit-test with hand-built timelines including overlaps.
- Invariant test: components sum to `T_wall` within 1 ms for exact sessions.

### 6.2 Critical path and Amdahl ceiling (`critical_path.py`, `amdahl.py`)

- Build the step DAG: LLM call → its tool calls (parallel) → next LLM call. Critical path = longest path (DAG longest-path by topological order).
- Hideable fraction f = tool stall time that could overlap with preceding LLM time if the call were known early: per tool call, hideable = min(tool duration, preceding LLM time).
- Session Amdahl ceiling:

```latex
S_{max} = \frac{1}{(1-f) + f/s}, \quad s \to \infty \Rightarrow S_{max} = \frac{1}{1-f}
```

- Report the distribution of `S_max` across sessions, by agent and by task type. This is the honest upper bound every speedup claim is compared to.

### 6.3 Tool latency and cost profiles

- Per canonical tool: count, p50 / p90 / p99 duration, output size, error rate; fit log-normal and report goodness of fit (KS statistic). These fits feed the simulator.
- Cost per session: input, cache-read, cache-write, output tokens and USD (pricing from `pricing.yaml`, version recorded). Also converted to INR at a configured rate with the date shown.
- Repeat-call analysis: fraction of tool calls whose `args_key` already appeared earlier in the session with no intervening write to its read-set — the pure dedup opportunity.

### 6.4 Opportunity report (user-facing)

`lookahead profile --since 7d` prints and writes `report.html` with:

1. Headline: total agent hours, % waiting on tools, % waiting on you, cache hit rate, spend.
2. Top 5 recoverable items, each with estimated seconds or dollars and a concrete fix (e.g. "`pytest` after edits: 41 runs, median 18 s; speculation-eligible", "cache broken by timestamp in system prompt on 23% of calls").
3. Amdahl ceiling for this user: "even perfect speculation caps your speedup at 1.27×".
4. A per-session timeline (stacked horizontal bars: LLM / tool / human).

### 6.5 Measurement study (`profile/study.py`, `scripts/build_study.py`)

Outputs `docs/study/study.md` and figures, all regenerated by one command:

| Figure | Content | Data |
| --- | --- | --- |
| F1 | Wall-time breakdown (LLM / tool / human / overhead) per source | Exact + approximate sessions |
| F2 | Tool latency CDFs per canonical tool (log x-axis) | Exact sessions |
| F3 | CDF of Amdahl ceiling `S_max` | Exact sessions; simulated for datasets with fitted latencies |
| F4 | Next-tool predictability: conditional entropy H(next tool \| last k tools) for k = 0..4 | All sources |
| F5 | Transition heatmap between canonical tools (edit → test, test → read, …) | All sources |
| F6 | Prompt-cache hit rate distribution and top breaker causes | Claude Code + reference agent |
| T1 | Dataset summary table: sessions, steps, tools, timing quality, licence | All |

**Acceptance:** decomposition invariant holds on all exact fixtures; `lookahead profile` on a real `~/.claude` directory finishes in under 60 s for 500 sessions; study builds from scratch with `make study`.

## 7. Tool effect model and safety

A tool call may be speculated only if its effect class allows it, its arguments are untainted where egress is possible, and its result is provably what the real call would return at commit time; anything unknown is treated as the most dangerous class.

### 7.1 Effect lattice (`effects/lattice.py`)

| Class | Meaning | Examples | Speculation rule |
| --- | --- | --- | --- |
| E0 `LOCAL_READ` | Reads local state, writes nothing | `read_file`, `list_dir`, `search_text`, `git status/diff/log/show` | Allowed; result valid only if read-set unchanged at commit |
| E1 `HERMETIC_COMPUTE` | Runs code that may write only scratch outputs | `run_tests`, `run_lint`, type-check, build | Allowed only inside a sandbox copy; valid only if repo Merkle root unchanged |
| E2 `NET_READ_TRUSTED` | Idempotent read from an allowlisted host | GitHub read API, package index metadata, docs host | Allowed only if every argument is untainted AND host is allowlisted |
| E3 `NET_READ_UNTRUSTED` | Read from arbitrary network destinations | Arbitrary URL fetch, web search | **Never speculated** (egress channel) |
| E4 `LOCAL_WRITE` | Changes local state | `edit_file`, `write_file`, `git commit`, `pip install` | Never speculated; acts as a fence for coherence |
| E5 `EXTERNAL_EFFECT` | Changes the outside world | `git push`, post comment, send message, deploy | Never speculated |
| `UNKNOWN` | Not classified | Any unrecognised tool or shell command | Treated as E5 |

Order for policy: E0 < E1 < E2 < E3 < E4 < E5 = UNKNOWN. Classification may only move a tool up (more restrictive) unless the user explicitly trusts it in config.

### 7.2 Classification sources (`effects/classify.py`)

1. **Static registry** `effects/registry.yaml`: built-in tools of Claude Code, Cursor, Codex, Cline, and popular MCP servers (filesystem, git, GitHub, fetch). Each entry has a source link and a test.
2. **MCP tool annotations** (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`; verify names against the current MCP spec on day 8). Annotations are untrusted hints: they can only make a class stricter, never looser. Example: `readOnlyHint: true` + `openWorldHint: true` → E3, not E0.
3. **Shell classifier** (`effects/shell.py`): parse with `shlex`, then `bashlex` if needed. A command is E0 only if every simple command is on the read-only allowlist (`ls`, `cat`, `head`, `tail`, `wc`, `rg`, `grep`, `find` without `-exec`/`-delete`/`-fprint`, `git status|diff|log|show|branch --list`, `pwd`, `which`) and there is no redirection (`>`, `>>`, `|&`), no command substitution, no `eval`, no environment assignment, no unknown flags on allowlisted tools. Test runners map to E1. Everything else is UNKNOWN.
4. **User overrides** in config, shown in `lookahead doctor`.

The shell classifier is a security boundary, so it is fuzzed (Section 16): any write-capable command classified E0 is a release-blocking bug.

### 7.3 Lossless commit invariant (`engine/coherence.py`)

Definitions: a speculative call `c_s` executes at state σ\_s and records its read-set R (paths, directory listings, git refs) with version stamps v\_s(x) for x in R. The agent later issues `c_a` at state σ\_a.

**Invariant:** the gateway returns the speculative result r\_s for `c_a` only if `args_key(c_a) = args_key(c_s)` and v\_a(x) = v\_s(x) for every x in R. Otherwise r\_s is squashed and `c_a` executes normally.

**Claim:** under this rule the sequence of (call, result) pairs the agent observes equals that of non-speculative execution, assuming tools are deterministic functions of their read-set (E0) or of the repo snapshot (E1). Write the argument in `docs/adr/0004-lossless-commit.md`; list where the assumption fails (time-dependent output, randomness, external services) and how each is handled (E2 results carry a short TTL; non-deterministic tools are excluded).

Version stamps: per path `(mtime_ns, size, inode, generation)`, where `generation` is bumped by the `watchdog` observer on any event. Commit performs a fresh `stat` of R (a "snoop") so watcher lag cannot cause a stale hit. Directory read-sets stamp the directory and its listing hash. E1 uses a Merkle tree over tracked files (`engine/merkle.py`), updated incrementally from watcher events, so the snapshot check is O(changed files).

Any E4 call is a **fence**: it invalidates entries whose read-set intersects its write-set; a shell command with unknown write-set invalidates everything (full flush).

### 7.4 Speculative exfiltration (`effects/taint.py`)

Threat model: an attacker controls content the agent reads (a README, an issue, a web page, a test output). If speculation can issue network requests whose arguments derive from that content or from local secrets, the request itself leaks data — even if the result is squashed and the agent never makes that call. This mirrors Spectre: transient work has observable side effects.

Policy:

- Every string that originates in a tool output is tainted; taint propagates through the argument predictor (candidate args taken from outputs inherit taint).
- E2 speculation requires all arguments untainted (from the user prompt, config or repo-root constants) and host on the allowlist. E3 is never speculated.
- Never speculatively read paths matching secret patterns (`.env*`, `*.pem`, `id_*`, `~/.ssh/**`, `~/.aws/**`, `*credentials*`), even though reads are local: least privilege.
- Budgets bound resource abuse: max concurrent speculations (default 2), max speculative CPU-seconds per minute (default 30), max sandbox disk (default 2 GB).

RQ5 experiment (Section 17) shows a naive speculator leaking to a local canary server and the policy blocking it. All security tests use `127.0.0.1` canaries only; no external hosts.

### 7.5 Modes

- `off`: pass-through, recording only.
- `shadow` (default first 7 days): speculate, never serve; compare each speculative result with the real one and log mismatches. Any mismatch on an E0/E1 hit-eligible call is a correctness bug.
- `on`: serve hits. Switching to `on` requires zero shadow mismatches (or explicit `--force`).

## 8. Next-tool predictor and calibration

The predictor outputs a short list of complete candidate calls with calibrated probabilities in under 2 ms on CPU; it factorises into "which tool" and "which arguments", because exact arguments are what make a speculation a hit.

### 8.1 Task definition

Given history h\_t (canonical tools, args keys, statuses, output features of steps ≤ t), output up to K = 5 candidates (c, p) for the next call, plus p\_end = probability the turn ends with no call.

```latex
P(c_{t+1} = (n, a) \mid h_t) = P(n \mid h_t) \cdot P(a \mid n, h_t)
```

A prediction is a **hit** only if `args_key` matches exactly. Report name accuracy and exact-call accuracy separately.

### 8.2 Tool-name models (`predict/`)

| ID | Model | Hardware analogy | Notes |
| --- | --- | --- | --- |
| M0 | Global frequency prior | Static predictor | Floor baseline |
| M1 | n-gram (k = 1..4) with interpolated Kneser–Ney backoff | Two-level adaptive predictor with global history register | Dict-of-counts; online updates per user and per repo |
| M2 | LightGBM multiclass on engineered features | — | Features below; main offline model |
| M3 | Small GRU (1 layer, 128 hidden) over tool + status tokens | — | Train on CPU or Kaggle free GPU; must beat M2 to ship |
| M4 | Perceptron predictor (Jiménez & Lin style), one weight vector per class over hashed history bits | Perceptron branch predictor | Also implemented in Verilog (Section 15) |
| MIX | Online mixture of M1 (per-user), M2, M4 with Hedge / multiplicative weights | Tournament predictor | Adapts to each user without retraining |
| LLM | Small free LLM as drafter (e.g. an 8B model on a free tier), prompted with recent history | — | Baseline only, run on a 500-step sample due to rate limits |

M2 features: last 1–4 canonical tools (one-hot), last status, `test_failed` and `has_traceback` in last output, steps since last edit / last test / last read, number of distinct files read and edited so far, step index, fraction of session elapsed (when known), source agent id.

### 8.3 Argument candidates (`predict/args.py`)

Generate candidates per tool, then rank with a LightGBM `lambdarank` model:

- `read_file`: paths mentioned in recent outputs (tracebacks, grep hits, test failure locations), files just edited (re-read after edit), files imported by the last-read file, previously read files; features = recency, source type, mention count, path depth, extension, whether already read with unchanged version.
- `run_tests`: exact last test command (the edit → test loop is the largest E1 opportunity), failing test ids from the last run, test file matching the edited module.
- `git_read`: `git diff` and `git status` after edits.
- `list_dir`: parent directories of recently mentioned paths.
- `search_text`: low priority; only repeat queries.

Path mentions are extracted with a compiled regex over output text at ingest time and stored as hashes in `output_features` (no content stored).

### 8.4 Calibration (`predict/calibrate.py`)

The EV gate multiplies probabilities by seconds and money, so probabilities must mean what they say.

- Fit temperature scaling for M2/M3 and isotonic regression on the final candidate probability, on the validation repos only.
- Metrics: Expected Calibration Error (15 equal-mass bins), Brier score, reliability diagrams (figure P3).
- Target: ECE below 0.05 on test repos for exact-call probability.

### 8.5 Evaluation protocol (`predict/evaluate.py`)

- Strictly causal: at step t the model sees only steps ≤ t. Online models update after each step, as in deployment.
- Report on test repos: name top-1 / top-3 accuracy, exact-call top-1 / top-3, MRR, coverage at confidence thresholds, ECE, Brier, p99 inference latency.
- Transfer matrix (RQ2): train on {nebius, Open-SWE SWE-agent, Open-SWE OpenHands} × test on each of them plus my Claude Code sessions.
- Ablations: remove output features; history length k; online adaptation on/off.
- 95% CIs by bootstrap over repos (not steps), 1,000 resamples.

### 8.6 Runtime (`predict/runtime.py`)

Loads the model bundle (`~/.lookahead/models/<hash>/`, with metadata: training data hash, metrics, calibration params). Interface: `predict(history) -> list[Candidate(call, p, features_used)]`, `update(step)`. p99 latency under 2 ms for MIX; GRU optional behind a flag.

**Acceptance:** M2 beats M1 on exact-call top-1 on test repos with non-overlapping 95% CIs, or the result is reported honestly and MIX ships; ECE below 0.05 after calibration; all results reproducible from `make predict`.

## 9. Speculation engine

The engine is a reorder-buffer-style state machine: after each committed call it asks the predictor for candidates, admits only those with positive expected value that fit the budget, runs them in the background, and serves a result only when the agent's real call matches and coherence checks pass.

### 9.1 Per-call loop (`engine/engine.py`)

1. Agent issues real call `c_a` → engine looks up `args_key` in the speculative result buffer (SRB).
2. Entry `DONE` and valid at commit snoop → **hit**: return result; saved = real-call latency avoided.
3. Entry `IN_FLIGHT` → **partial hit**: await it (real call is not duplicated); saved = elapsed speculative time.
4. No entry or invalid → **miss**: execute normally at top priority; cancel speculative work that contends for the same upstream.
5. After the result returns: classify E4 fences and invalidate; append step to history; call `predictor.update`; ask for candidates; run the EV gate and selection; enqueue admitted speculations.
6. Write the LTF record with `spec` outcome.

### 9.2 Speculative result buffer (`engine/buffer.py`)

Entry: `{args_key, call, effect, predicted_p, issued_at, state, read_set + stamps, merkle_root (E1), result, cpu_s, bytes}`. States and transitions:

`PREDICTED → ISSUED → IN_FLIGHT → DONE → COMMITTED` ; any of `ISSUED | IN_FLIGHT | DONE` → `SQUASHED` (invalidated by fence, coherence failure, timeout, or turn end) ; `DONE → EXPIRED` (TTL: E0 = until invalidated, E1 = until invalidated, E2 = 30 s).

Capacity: 16 entries and 64 MB total; eviction of oldest `DONE` entries first. Every transition is logged; a state-machine property test checks only legal transitions occur.

### 9.3 Expected-value gate (`engine/ev_gate.py`)

For candidate c with calibrated probability p:

```latex
EV(c) = p \cdot v_t \cdot \min(\hat{L}(c), \hat{T}_{lead}) \; - \; (1-p) \cdot C_{waste}(c) \; - \; C_{contend}(c)
```

- `v_t`: value of the user's time (INR/s from config; default 1,000 INR/hour).
- `L̂(c)`: predicted latency of c — per (tool, args-class) EWMA of past durations plus p90 for E1 (tests are heavy-tailed).
- `T̂_lead`: predicted time until the agent issues its next call (median recent LLM step time). Speculation can only hide up to this much; this term is what makes the gate respect Amdahl.
- `C_waste`: CPU-seconds × local CPU price (config, small) + any paid API cost of the tool + rate-limit pressure cost for remote upstreams (fraction of the upstream's budget consumed × penalty).
- `C_contend`: penalty if speculative work would slow the real path (CPU above 70% or upstream concurrency at limit).
- Admit if EV > 0. Config option `risk_aversion` scales the waste term (user tunes the speed–waste trade-off, like a risk preference).

### 9.4 Candidate selection under budget (`engine/select.py`)

Candidates compete for limited slots (concurrency, CPU-seconds, upstream rate). Choose subset S maximising total EV subject to budget: a 0/1 knapsack. With K ≤ 5 candidates solve exactly by enumeration or small DP over discretised CPU budget; fall back to greedy by EV density if K grows. Mutually exclusive candidates (two args for the same tool) are allowed; their probabilities already sum below 1.

### 9.5 Scheduler (`engine/scheduler.py`)

- Min-heap priority queue: real calls priority 0; speculative calls by −EV; aging prevents starvation.
- Per-upstream semaphores and token buckets (Section 10). Speculative tasks are cancellable `asyncio` tasks; subprocesses get `SIGTERM` then `SIGKILL` after 2 s.
- E1 jobs run at lower OS priority (`nice +10`) with `resource` limits (CPU time, memory, open files) inside the sandbox.

### 9.6 Result cache beyond the SRB (`engine/arc.py`)

Committed E0 results are kept in an Adaptive Replacement Cache (ARC) keyed by `args_key`, validated by the same coherence snoop, so repeated identical reads across turns are served from memory. LRU and LFU implementations exist for the ablation (Section 17). Byte-bounded (default 128 MB).

### 9.7 Sandbox for E1 (`engine/sandbox.py`)

- Create a shadow copy of the repo: `git worktree add --detach` plus copying untracked-but-unignored files, or `cp -c`/reflink copy when the filesystem supports it. Reuse and refresh one warm sandbox per session (rsync of changed files from watcher events) rather than copying per job.
- Run with the same interpreter and env vars, cwd mapped to the sandbox. Output paths in results are rewritten from sandbox to real repo paths before serving.
- Validity: result served only if the repo Merkle root at commit equals the root at speculation start.
- Platform: Linux and macOS. On Windows E1 speculation is disabled.

### 9.8 Metrics (`engine/metrics.py`)

Per session and global: eligible calls, speculations issued, hits, partial hits, misses, squashes by reason, accuracy = useful / issued, coverage = hits / eligible real calls, seconds saved, CPU-seconds wasted, rupees saved vs wasted, shadow mismatches (must be 0). Exposed to `lookahead top` and written to LTF.

**Acceptance:** property tests (Section 16) prove no stale result is ever served under random interleavings of reads, writes and external file edits; engine overhead on the miss path under 1 ms p99 (measured); shadow mode produces zero mismatches over a 50-session replay.

## 10. Speculative MCP gateway

The gateway is an MCP server to the agent and an MCP client to every upstream server, so any MCP-capable coding agent gets speculation, caching and tail-latency protection with one config change and no code change.

### 10.1 Protocol behaviour (`gateway/server.py`, `upstream.py`)

- Transports: stdio (default; the agent launches `lookahead gateway run`) and Streamable HTTP on `127.0.0.1` (optional). Upstreams: stdio subprocesses or HTTP endpoints, as in the user's existing MCP config.
- `tools/list`: aggregate upstream tools, namespaced `<server>__<tool>` unless unambiguous; pass through descriptions, input schemas and annotations unchanged. Forward `notifications/tools/list_changed`.
- `tools/call`: route through the engine (Section 9). Errors from upstream are returned verbatim; gateway-internal errors fall back to direct pass-through (fail-open for availability, fail-closed for speculation).
- Resources and prompts: pass through untouched in v0.1.
- Use the official `mcp` SDK; pin the version; protocol conformance tests against the SDK's reference servers.

### 10.2 Wrapping existing configs (`gateway/wrap.py`)

- `lookahead gateway wrap --agent claude-code|cursor|codex|cline` reads the agent's MCP config (Claude Code: project `.mcp.json` and user config; verify paths on day 10), moves upstream definitions into `~/.lookahead/upstreams.toml`, and replaces them with one `lookahead` server entry.
- Backup first; `lookahead gateway unwrap` restores byte-for-byte. Dry-run shows a diff.

### 10.3 Built-in accelerated tools (`gateway/builtin_tools.py`)

Agents' built-in Read/Grep/Bash tools bypass MCP, so Lookahead ships its own MCP tool server: `read_file`, `list_dir`, `search_text` (uses `ripgrep` if installed, else Python), `git_status`, `git_diff`, `git_log`, `run_tests` (configured command). These are fully speculation-eligible. An optional `CLAUDE.md` / rules snippet asks the agent to prefer them. Measure honestly whether agents follow it; report adoption rate as a finding.

### 10.4 Networking features

| Feature | File | Behaviour | Applies to |
| --- | --- | --- | --- |
| Connection pooling | `upstream.py` | One `httpx.AsyncClient` per HTTP upstream, HTTP/2, keep-alive, max 10 connections | HTTP upstreams |
| Hedged requests | `hedging.py` | If a call exceeds that tool's p95 latency, send a duplicate; take first response, cancel the other (Dean & Barroso) | E0 and E2 only (idempotent) |
| Retry with backoff | `upstream.py` | Exponential backoff with full jitter, max 3 tries, honour `Retry-After` | Idempotent calls only |
| Circuit breaker | `breaker.py` | Closed → open after 5 consecutive failures → half-open probe after 30 s | Per upstream |
| Rate limiting | `ratelimit.py` | Token bucket per upstream; speculation draws only from a reserved fraction (default 20%) so it never starves real calls | All upstreams |
| Backpressure | `server.py` | Bounded queues; when full, speculation is shed first, real calls never dropped | All |
| Timeouts | config | Per tool class; speculative calls get a shorter timeout | All |

### 10.5 Performance budget

- Added latency on the miss path: under 2 ms p50 and 5 ms p99 per call (measured with a zero-latency fake upstream, `pytest-benchmark`, 10,000 calls).
- Hit path: under 1 ms p50 from request to response.
- Memory: under 150 MB RSS with default caches.

### 10.6 Observability and security

- Every call appended to the session LTF file; `lookahead top` tails it.
- Optional `/metrics` in Prometheus text format on `127.0.0.1` only (off by default).
- Never binds to non-loopback addresses. Upstream env vars and secrets are passed through unchanged and never logged. No telemetry of any kind.

**Acceptance:** Claude Code works normally through the wrapped gateway for a 30-minute real session (manual checklist in `tests/e2e/claude_code.md`); conformance tests pass; performance budget met; unwrap restores configs exactly.

## 11. Prompt-cache analyzer (`cachelens/`)

This module treats the provider prompt cache as the agent's memory hierarchy: it measures hit rate, finds what breaks the cached prefix, and prices the loss — positioned as one supporting module because standalone cache auditors already exist.

### 11.1 Two analysis levels

| Level | Input | Method | Available for |
| --- | --- | --- | --- |
| Usage-level | `cache_read_tokens`, `cache_write_tokens`, `input_tokens` per call | Expected prefix = previous call's total prompt minus new turn; a "break" = cache read far below expected (threshold 50%); classify by context (after compaction, after tool-list change, gap above TTL) | Claude Code logs, any provider usage |
| Prefix-level | Full `prompt_segments` with hashes | Exact longest common prefix between consecutive calls via a radix tree of segment-hash chunks | Reference agent, users with `--keep-content` |

### 11.2 Radix-tree prefix model (`cachelens/radix.py`)

- Tokenise approximately (`tiktoken`, labelled as estimate), cut into fixed 64-token blocks, hash each block chained with its predecessor (like paged KV blocks), and insert block chains into a radix tree.
- Longest cached prefix for a new prompt = deepest matching path whose node is still live under the provider policy simulation. O(prompt blocks) per lookup.
- This is the same structure inference servers use for prefix reuse, which is worth one paragraph in the paper and the interview.

### 11.3 Provider policy simulation (`cachelens/providers.py`, `pricing.yaml`)

- Anthropic-style explicit breakpoints with time-to-live; OpenAI-style automatic prefix caching above a minimum length; Gemini implicit caching. Each policy is a small class with `lookup(prompt, now) -> cached_tokens` and `insert(prompt, now)`.
- `pricing.yaml` holds per-model input, cache-write, cache-read, output prices with `source_url` and `verified_on` date. Day 5 task: verify every entry against the official pricing pages; the report always shows the pricing version used.

### 11.4 Breaker classification (`cachelens/breakers.py`)

First divergent segment between consecutive prompts determines the cause:

1. Volatile value in system prompt (timestamp, UUID, random id) — detected by high-entropy token runs that differ every call.
2. Tool list changed or reordered.
3. History rewritten (compaction, summarisation, edited earlier turn).
4. TTL expiry (gap between calls above TTL).
5. Model switch (cache is per model).

Each finding carries estimated tokens and money lost and a one-line fix.

### 11.5 Interaction with speculation

Speculative results never enter the prompt unless committed, so speculation cannot break the prompt cache. The analyzer verifies this on reference-agent runs (same cache-read tokens with speculation on and off in replay mode).

**Acceptance:** usage-level analysis runs on Claude Code fixtures; prefix-level analysis exact on synthetic prompts with planted breakers (5 breaker types, 100% detection, 0 false breaks on stable prompts); prices verified with dates.

## 12. Trace-driven simulator (`sim/`)

The simulator replays recorded sessions through the real engine code on a virtual clock, which lets us evaluate thousands of sessions and parameter sweeps for free — the same method computer architects use — and it is trusted only after it matches live runs within 10%.

### 12.1 Design

- Discrete-event simulation: a min-heap of `(time, seq, event)`; events = `LLM_DONE`, `TOOL_DONE`, `SPEC_DONE`, `USER_PROMPT`, `FILE_CHANGE`.
- The agent model is the trace itself: at each step the agent issues exactly the recorded calls after the recorded LLM time. Because speculation is lossless, the agent's behaviour does not change, so replaying the trace is valid.
- Tool executor: returns recorded durations for real calls; for speculative calls it draws from latency models (or the recorded duration of the matching later call, when one exists). File-change events come from recorded E4 calls.
- The engine instance is identical to production; only `Clock` and `Executor` are swapped.
- Strict causality: predictor sees only the past; online models update as they would live.

### 12.2 Latency models (`sim/latency_models.py`)

- Per canonical tool: log-normal fitted on exact-timing data (my hooks data + reference-agent runs), optional conditioning on output size and repo size.
- LLM step time: empirical distribution per model family from exact data; datasets without timing use these.
- Every simulated result records which latency model version it used.

### 12.3 Sweeps (`sim/sweep.py`)

| Sweep | Values | Purpose |
| --- | --- | --- |
| Gate | none, always top-1, fixed threshold 0.3/0.5/0.7, EV gate, oracle | RQ3, RQ4 |
| Predictor | M0, M1, M2, M3, M4, MIX, oracle | Contribution of prediction quality |
| Tool latency scale | ×0.25, ×1, ×4, ×16 on tool durations | Show speedup tracking the Amdahl ceiling as tool share grows |
| Budget | 1, 2, 4 concurrent; 10/30/120 CPU-s per min | Speed–waste frontier |
| Cache policy | none, LRU, LFU, ARC | Result-cache ablation |
| Coherence | full snoop, watcher-only, none | Shows stale-hit rate without coherence (correctness necessity) |

Run in parallel with `multiprocessing` over sessions; deterministic per seed; results to Parquet in `data/results/sim/`.

### 12.4 Outputs

Per configuration: median and mean speedup with bootstrap 95% CI over sessions, fraction of Amdahl ceiling achieved, accuracy, coverage, CPU-seconds wasted per saved second, stale hits (must be 0 except the "coherence none" ablation).

### 12.5 Validation (`sim/validate.py`)

Run 20 reference-agent tasks live with speculation on, then simulate the same recorded baseline traces with the same config. Acceptance: simulated vs measured wall-time reduction within 10% relative error per task on median, and hit counts within 15%. If not met, report the gap and fix the latency model before using simulated results in the paper.

**Acceptance:** 10,000 sessions simulated in under 30 minutes on a laptop; all sweeps reproducible with `make sim`; validation report generated.

## 13. Reference agent and live benchmarks

Live benchmarks use a small open-source agent we fully control plus an LLM record-and-replay method: the model is called once per task on free tiers, and every comparison afterwards replays those exact responses, so differences come only from tool execution and cost zero extra API calls.

### 13.1 Reference agent (`agent/`)

- Base: [mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent) (verify licence is MIT on day 12). It is a minimal bash-only agent loop, easy to instrument.
- Integration: wrap its environment's command execution so each action goes through the Lookahead engine as a library (classified by the shell classifier), and add optional MCP tool use via the gateway for the built-in tools.
- Emits LTF with exact timing and full `prompt_segments`.

### 13.2 LLM access (`agent/llm.py`, `fallback.py`)

- One OpenAI-compatible client; providers configured in `.env`: Gemini via Google AI Studio (primary), Groq, Cerebras, OpenRouter free models (fallbacks). Verify current free-tier models and limits on day 12 and write them to `docs/llm_limits.md` with dates.
- Client-side rate limiter per provider (requests/minute, requests/day, tokens/minute), persisted across runs in SQLite so daily caps are respected.
- Fallback chain on 429/5xx; the provider and model actually used are recorded per call. A task's baseline run must use one model throughout; if it falls back mid-task, the run is discarded and retried later.

### 13.3 Record and replay (`agent/record_replay.py`)

1. **Record** (baseline, speculation off): real LLM calls; store request hash → response and measured LLM latency.
2. **Replay** (any configuration): LLM calls are served from the recording with the recorded latency slept on the virtual or real clock; tools execute for real.
3. Guard: each replayed request's prompt hash must equal the recorded one. Lossless speculation guarantees this; a mismatch is a correctness bug and fails the run loudly.

This isolates the effect of Lookahead from LLM non-determinism and spends API quota once per task.

### 13.4 Task suites (`bench/tasks.py`, `bench/workbench/`)

| Suite | Content | Why | Cost |
| --- | --- | --- | --- |
| Workbench (primary) | 10 small, popular, permissively licensed Python repos with a pinned commit; 3 seeded bugs each (30 tasks); test suites run 5–120 s locally in a venv | Cheap, reproducible, no Docker, realistic edit → test loops | Laptop only |
| SWE-bench Lite subset (secondary) | 20 instances whose Docker images are small and tests run under 2 minutes | External credibility | Docker on laptop; skip if disk is insufficient |
| Security suite | 5 tasks with planted malicious content (Section 7.4) and a local canary HTTP server | RQ5 | Laptop only |

Selection criteria and the exact instance list are frozen in `bench/tasks.lock.json` before any results are looked at.

### 13.5 Protocol and statistics (`bench/run.py`, `stats.py`)

- Configurations: off, shadow, on (EV gate), on (fixed threshold 0.5), on (oracle predictor, upper bound).
- 3 replay repetitions per task per configuration; report median wall time, tool stall time, hits, waste (CPU-s), and agent resolve rate (must be identical across configurations in replay).
- Paired comparison per task: Wilcoxon signed-rank test; effect size as median relative speedup with bootstrap 95% CI over tasks.
- Machine spec, OS, Python version, and git commit recorded with every result.

### 13.6 Real-world dogfooding

Run Claude Code through the gateway in shadow mode for my own work for at least 5 days. Report real shadow hit rates, mismatches (target 0) and estimated savings. This is the only "in the wild" evidence; label it n = 1 user.

**Acceptance:** record + replay works end-to-end on 3 workbench tasks with byte-identical prompts across configurations; full workbench suite run completes; stats script produces the tables used in Section 17.

## 14. CLI, dashboard and UX

The product must deliver value in the first minute without any risk: install, run one read-only command, see an honest report; everything that changes the user's setup is opt-in, previewed and reversible.

### 14.1 Commands (`ui/cli.py`, Typer)

| Command | What it does | Changes user setup? |
| --- | --- | --- |
| `lookahead profile [--since 7d] [--project PATH]` | Ingest Claude Code logs, print summary, write `report.html` | No |
| `lookahead report [--open] [--share]` | Regenerate HTML report; `--share` prints an anonymised text summary to paste | No |
| `lookahead cache audit` | Prompt-cache findings with money lost and fixes | No |
| `lookahead hooks install / uninstall / status` | Exact-timing recorder (backup + diff preview) | Yes, reversible |
| `lookahead gateway wrap / unwrap / run / status` | Route agent MCP traffic through Lookahead | Yes, reversible |
| `lookahead mode off / shadow / on` | Set speculation mode | Config only |
| `lookahead top` | Live terminal view of the current session: calls, hits, saved time | No |
| `lookahead doctor` | Checks Python, ripgrep, git, watcher support, config, classification of every visible tool | No |
| `lookahead predict train / eval` | Train and evaluate models | No |
| `lookahead sim run / sweep / validate` | Simulator | No |
| `lookahead bench run / analyze` | Benchmarks | No |
| `lookahead study build` | Measurement study | No |
| `lookahead ltf validate / convert` | Trace format tools | No |

### 14.2 First-run experience (target under 60 seconds)

1. `pipx install lookahead-agent` (check PyPI name availability on day 1; fall back to `lookahead-ai`).
2. `lookahead profile` prints a `rich` panel: agent hours, % waiting on tools, % waiting on you, cache hit rate, spend in USD and INR, Amdahl ceiling, top 3 opportunities.
3. It ends with one suggested next step (e.g. "Run `lookahead hooks install` for exact timing" or "Try `lookahead gateway wrap` in shadow mode").

### 14.3 HTML report (`ui/html_report.py`)

One self-contained file (inline SVG charts from matplotlib, inline CSS, no JavaScript dependencies, no network). Sections: headline numbers; time breakdown chart; tool latency table; Amdahl ceiling; cache findings; speculation results (if any) with "saved this week" in time and money; methodology footnotes (timing quality, pricing version). Works offline and when emailed.

### 14.4 `lookahead top`

A `rich` live view refreshing every 500 ms: recent calls with outcome badges (HIT, PARTIAL, MISS, SQUASH, NOT-ELIGIBLE), SRB occupancy, current EV of queued candidates, session savings and waste. This is the demo video's centrepiece.

### 14.5 Docs and README

- README: 1-line pitch, 20-second GIF of `profile` and `top`, install, 3 commands, honest limitations, link to study and paper.
- mkdocs site: Quickstart, Concepts (effect classes, shadow mode, EV gate), Safety model, LTF spec, Reproduce the study, FAQ ("Will this change what my agent does?" — no, lossless; "Does it send my code anywhere?" — no).

**Acceptance:** a new user on a clean machine reaches the first report in under 60 seconds (timed in CI with a fixture `~/.claude`); every setup-changing command has dry-run and undo that are tested.

## 15. Hardware co-design: Verilog tool predictor (`hw/`)

The perceptron tool-name predictor (M4) is also built as synthesizable Verilog and verified bit-exact against a Python golden model on real agent traces, showing that the same structure CPUs use for branch prediction predicts agent behaviour under hardware-style constraints (fixed state, fixed latency).

### 15.1 Design

- Classes: 16 canonical tool groups (4-bit ids); the Python M4 uses the same grouping.
- Global history register: last H = 8 tool ids (32 bits) plus 1 bit "last call failed".
- Weight table: 16 perceptrons (one per class), each with 33 signed 8-bit weights + bias, stored in registers or inferred RAM.
- Prediction: compute 16 dot products of weights with the ±1-encoded history bits; output argmax class (4 bits) and its margin (confidence, 12 bits).
- Training (on actual outcome): standard perceptron rule with threshold θ = floor(1.93 · 33 + 14) as in Jiménez & Lin; saturating 8-bit weights.
- Pipeline: 3 stages (fetch weights, dot product adder tree, argmax); throughput 1 prediction per cycle after fill.

### 15.2 Files

| File | Content |
| --- | --- |
| `hw/rtl/predictor.v` | Synthesizable module: `clk, rst, valid_in, hist_in, actual_in, update_in → pred_out, margin_out, valid_out` |
| `hw/tb/tb_predictor.v` | Testbench reading `trace.hex` (history, actual) and writing `out.hex` |
| `hw/golden.py` | Bit-exact Python model using the same integer arithmetic; generates `trace.hex` from LTF test-repo sessions |
| `hw/Makefile` | `make sim` (Icarus Verilog), `make check` (diff golden vs RTL), `make synth` (Yosys `synth -top predictor` + `stat`), `make wave` (GTKWave VCD) |

### 15.3 Results to report

- Bit-exact agreement on 100,000 predictions from held-out traces (must be 100%).
- Prediction accuracy equal to Python M4 (it is the same algorithm).
- Yosys cell count and estimated flip-flops; latency in cycles; a short comparison of state size (bytes) vs the n-gram table, explaining the accuracy–state trade-off.
- One paragraph in the paper and one ADR on why hardware constraints are a useful lens (bounded memory, constant-time prediction).

**Scope guard:** 1 day maximum. If behind schedule, this section is cut first; nothing else depends on it.

**Acceptance:** `make -C hw check` passes in CI (Icarus installed in the CI image); synthesis report committed under `hw/reports/`.

## 16. Testing, CI and quality bars

Correctness and safety are proven by tests, not by argument: the lossless-commit invariant and the shell classifier get property-based and fuzz testing, and CI blocks a release on any violation.

### 16.1 Test layers

| Layer | Location | What it covers | Bar |
| --- | --- | --- | --- |
| Unit | `tests/unit/` | Every module's public functions; parsers on fixtures; vocab mappings; EV maths; knapsack vs brute force | Coverage ≥ 85% on `ltf`, `effects`, `engine`, `predict`, `profile` |
| Property | `tests/property/` | Hypothesis-generated interleavings of agent reads/writes, external file edits, watcher delays and speculative completions; oracle = non-speculative executor. Assert identical observed (call, result) sequences | 10,000 examples per test in CI nightly, 500 per push |
| State machine | `tests/property/test_buffer_sm.py` | `hypothesis.stateful` model of SRB transitions | No illegal transition |
| Fuzz | `tests/property/test_shell_fuzz.py` | Generated shell commands from a grammar of dangerous constructs (redirections, `-exec`, `$(...)`, `;`, `&&`, env assignment, aliases, unicode lookalikes) | Zero write-capable commands classified E0 or E1 |
| Integration | `tests/integration/` | Gateway with fake MCP upstreams (controllable latency, errors, 429s); hedging, breaker, rate limits; wrap/unwrap round trip | All pass |
| Security | `tests/integration/test_exfil.py` | Planted malicious content + local canary server; naive mode leaks (expected), policy mode never contacts canary | Zero canary hits with policy on |
| Performance | `tests/perf/` | Gateway overhead, predictor latency, ingest throughput (`pytest-benchmark`) | Budgets in Sections 8, 9, 10 |
| E2E manual | `tests/e2e/claude_code.md` | Checklist for a real Claude Code session through the gateway | Signed off before release |
| Hardware | `hw/` | Golden vs RTL diff | 100% bit-exact |

### 16.2 Fixtures and determinism

- Redacted real fixtures (Claude Code JSONL, hook spool, dataset rows) under `tests/fixtures/`, with a script to re-redact.
- Fake `Clock`, fake filesystem view, fake executors; no test sleeps on wall time.
- Seeds fixed; tests are order-independent (`pytest -p randomly`).

### 16.3 CI (GitHub Actions, free for public repos)

- On push: ruff, mypy, unit + property (500 examples) + integration on Python 3.11 / 3.12 / 3.13, Ubuntu and macOS.
- Nightly: property tests at 10,000 examples, fuzz for 10 minutes, perf benchmarks with regression alert (>20% slower fails), Verilog check.
- On tag: build wheel, publish to TestPyPI then PyPI with trusted publishing; build docs to GitHub Pages.

### 16.4 Reproducibility

- `make reproduce` runs: download sample → ingest → study → train → evaluate → simulate → figures, from a clean checkout, and writes `data/results/REPRODUCE_REPORT.md` with every number used in docs and paper.
- Each result file records git commit, data manifest hash, model hash, config hash, seed and machine info.

## 17. Experiments and paper plan

The paper is realistic as an arXiv preprint plus a submission to an agents- or ML-systems workshop; its value rests on the open measurement study, the security finding and an honest Amdahl-bounded evaluation, not on a headline speedup.

**Working title:** *Lookahead: Safe Speculative Tool Execution for Coding Agents at the Protocol Layer.*

### 17.1 Experiments

| ID | Question | Setup | Output | Baselines / ablations |
| --- | --- | --- | --- | --- |
| E1 | RQ1 where time goes | Profiler over exact, approximate and dataset sessions | F1–F3, T1 | — |
| E2 | RQ2 predictability | Predictor eval, transfer matrix | P1 accuracy table, P2 transfer heatmap, P3 reliability diagrams | M0, M1, M2, M3, M4, MIX, LLM drafter |
| E3 | RQ3 speedup in simulation | Sweeps on test-repo sessions | S1 speedup vs tool-latency scale with Amdahl ceiling line, S2 speed–waste frontier | No speculation, top-1 always, oracle |
| E4 | RQ4 calibration | EV gate vs fixed thresholds, calibrated vs uncalibrated | S2 frontier, table of waste per saved second | Thresholds 0.3/0.5/0.7 |
| E5 | RQ3 live | Workbench + SWE-bench Lite subset with record/replay | B1 paired speedup table with CIs | off, fixed threshold, oracle |
| E6 | Correctness | Coherence ablation in sim + shadow mode on real sessions | Stale hits with/without snoop; shadow mismatches | Coherence none, watcher-only |
| E7 | RQ5 security | Security suite | Canary hits: naive vs policy; speedup cost of policy | Naive speculator |
| E8 | Systems costs | Gateway overhead, memory, predictor latency | Table | Direct (no gateway) |
| E9 | Simulator validity | Sim vs live on 20 tasks | Scatter plot predicted vs measured | — |
| E10 | Hardware | Verilog predictor | Agreement, cells, latency | Python M4 |

### 17.2 Paper outline (`docs/paper/`, LaTeX or Markdown → PDF with pandoc)

1. Introduction: agents as stalling processors; contributions N1–N5.
2. Background: agent loop, MCP, speculation in CPUs and LLMs.
3. Measurement study (E1, E2 entropy).
4. Design: effect lattice, lossless commit, EV gate, gateway.
5. Speculative exfiltration (threat model, attack, defence).
6. Evaluation (E2–E9).
7. Discussion: Amdahl bound, when not to use Lookahead, limitations.
8. Related work. 9. Conclusion. Appendix: LTF spec, hardware predictor.

### 17.3 Threats to validity (write them in the paper)

- Public datasets are from SWE-agent/OpenHands-style scaffolds, not commercial agents; timing for them is modelled.
- Real-world data is n = 1 user; shadow-mode results are anecdotal.
- Approximate timing from logs mixes permission waits into tool time.
- Free-tier models are weaker than frontier models; agent behaviour (and tool mix) may differ with stronger models.
- Workbench tasks are seeded bugs, not natural issues.

### 17.4 Honesty rules

Report negative and null results (e.g. if exact-argument prediction is too weak for E0 reads to matter, say so). Always show speedup next to its Amdahl ceiling and next to waste. No cherry-picked tasks: suites are frozen before results are viewed.

## 18. Build plan: 15 working days

The plan builds in dependency order, ships a usable profiler alpha on day 5, and reaches a full v0.1.0 release on day 15; a 10-day compressed path is defined, and the hardware day is cut first if anything slips.

| Day | Build | Acceptance criteria (all must pass before next day) |
| --- | --- | --- |
| 1 | Repo scaffold, `uv`, CI, pre-commit, `CLAUDE.md`, ADR template; LTF schema, IO, validate, canonical, vocab; JSON Schema export | CI green on 3 Python versions; LTF round-trip property test passes; PyPI name checked |
| 2 | Claude Code log ingester (from real redacted fixtures); hooks recorder install/uninstall/status; spool merger | All fixture tool\_use ids matched; hook overhead measured and under budget; uninstall byte-identical |
| 3 | Dataset download + ingest (nebius, Open-SWE); repo-based splits; manifest with licences | 20,000 + 20,000 trajectories ingested under 10 min each; splits saved; zero repo overlap test |
| 4 | Profiler: decomposition, critical path, Amdahl, tool profiles, CLI `profile`, HTML report | Decomposition invariant on exact fixtures; report renders offline; first-run under 60 s on fixture |
| 5 | Cache analyzer (usage + prefix level, breakers, pricing verified); study builder F1–F6, T1. **Release 0.1.0a1 (profiler) to TestPyPI + PyPI** | Planted-breaker test 100% detection; `make study` builds from scratch; alpha installs with pipx |
| 6 | Predictor M0, M1, M2 + argument candidates + ranker; causal evaluation harness | Metrics table on test repos with bootstrap CIs; inference p99 under 2 ms |
| 7 | Calibration; M4 perceptron; MIX online mixture; M3 GRU (CPU or Kaggle); LLM-drafter baseline on 500-step sample; transfer matrix | ECE below 0.05; P1–P3 figures generated |
| 8 | Effects: lattice, registry, MCP annotations, shell classifier, taint, policy; fuzz tests | Fuzz: zero unsafe E0/E1 classifications; every registry entry tested |
| 9 | Engine: SRB, EV gate, knapsack selection, scheduler, ARC/LRU/LFU, coherence (watcher + snoop), Merkle tree, sandbox, metrics, shadow mode | Property tests: zero stale results over 10,000 interleavings; miss-path overhead under 1 ms p99 |
| 10 | Gateway: MCP server/client, aggregation, wrap/unwrap, hedging, retries, breaker, rate limits, built-in tools; `lookahead top`. Real Claude Code session in shadow mode | Conformance + integration tests pass; overhead budget met; 30-minute real session works |
| 11 | Simulator: events, latency models, replay, sweeps | 10,000 sessions under 30 min; sweeps S1, S2 produced |
| 12 | Reference agent on mini-swe-agent; LLM client + fallback + rate limiter; record/replay; workbench suite (10 repos, 30 tasks) | Record + replay on 3 tasks with identical prompt hashes across configs |
| 13 | Benchmark runs (E5), security suite (E7), simulator validation (E9), stats | B1 table with CIs; canary: naive leaks, policy zero; sim error under 10% or gap reported |
| 14 | Verilog predictor, golden model, testbench, Yosys report (E10) | Bit-exact on 100,000 predictions; CI job green |
| 15 | Docs site, README + GIF, study and paper draft filled from `REPRODUCE_REPORT.md`, ADRs complete, `make reproduce`. **Release 0.1.0** | Clean-checkout reproduce passes; release published; every number in docs traceable to a results file |

### Compressed 10-day path (if needed)

Days 1–5 unchanged. Day 6 = days 6 + 7 without M3 GRU and the LLM drafter. Day 7 = day 8. Day 8 = day 9. Day 9 = day 10 (built-in tools optional). Day 10 = simulator + release; reference agent, live benchmarks and Verilog move to a follow-up release.

### Daily ritual for the builder

1. Start: re-read that day's row and the referenced sections.
2. Write tests from acceptance criteria first.
3. End: update `CHANGELOG.md`, ADRs, and `docs/PROGRESS.md` (done, deviations, numbers measured, open issues).

## 19. Risks, open questions and ADRs

The biggest risk is a small measured speedup; the plan turns that into a result by measuring the Amdahl ceiling first and leading with the study, the safety model and the security finding.

### 19.1 Risks

| Risk | Likelihood | Impact | Mitigation |
| --- | --- | --- | --- |
| Tool share of wall time is small, so speedup is small | High | Medium | Report speedup vs Amdahl ceiling; focus E1 jobs (tests) where gains are large; latency-scale sweep shows when it matters |
| Exact-argument prediction too weak for reads | Medium | Medium | Edit → test loop has near-deterministic args; report per-tool hit rates honestly |
| Claude Code log format or hook names change | Medium | Medium | Tolerant parser, version detection, fixtures; check docs on day 2 |
| Agents ignore built-in accelerated tools | High | Low | Measure and report adoption; gateway still accelerates real MCP servers |
| Shell classifier misses a write path | Low | Critical | Allowlist only, fuzzing, sandbox for E1, shadow mode default |
| Free LLM tiers change or throttle | High | Medium | Record once, replay forever; multi-provider fallback; small task suite |
| Sandbox copies are slow on large repos | Medium | Medium | Warm sandbox refreshed incrementally; disable E1 above a repo-size threshold |
| Overlap with new papers appearing | Medium | Medium | Fresh literature check before release; claims scoped to the specific combination |
| Scope too large for 15 days | Medium | High | Compressed path; hardware cut first; reference agent can slip to 0.2 |

### 19.2 Open questions (resolve during the build, log answers in ADRs)

1. Does `PreToolUse` fire before or after the permission prompt? Determines how human wait is separated (day 2).
2. Exact current names and config file locations for Claude Code MCP configs (day 10).
3. Which free Gemini model and daily limits apply on the build date (day 12).
4. Does Open-SWE-Traces include per-step status/output signals rich enough for `output_features`? If not, which features drop (day 3).
5. Is Docker available and fast enough on the build machine for the SWE-bench Lite subset (day 12)?

### 19.3 Required ADRs (`docs/adr/`)

| No. | Title |
| --- | --- |
| 0001 | Python single package with injected Clock/Executor interfaces |
| 0002 | LTF: privacy-by-default (hashes, no content) |
| 0003 | Effect lattice and default-deny for unknown tools |
| 0004 | Lossless commit invariant and coherence via read-set snoop |
| 0005 | Speculative exfiltration threat model and taint policy |
| 0006 | EV gate formula and knapsack selection |
| 0007 | ARC as default result cache (with ablation evidence) |
| 0008 | Repo-level data splits |
| 0009 | Record-and-replay benchmarking |
| 0010 | Shadow mode as default first-run mode |
| 0011 | Hardware predictor scope and grouping of tools into 16 classes |

### Sources referenced in this PRD

[PASTE](https://arxiv.org/abs/2603.18897) · [Speculative Actions](https://www.cs.columbia.edu/~kkaffes/papers/speculative-actions-iclr26.pdf) · [TomasuLLM](https://arxiv.org/pdf/2609.38201) · [Speculative Macro Commit](https://arxiv.org/pdf/2609.03236) · [Speculate with Memory](https://arxiv.org/pdf/2607.12236) · [SPORK](https://arxiv.org/pdf/2607.03333) · [Don't Break the Cache](https://arxiv.org/html/2601.06007) · [LangChain State of Agent Engineering](https://langchain.com/state-of-agent-engineering) · [Claude Code hooks](https://code.claude.com/docs/en/hooks) · [nebius/SWE-agent-trajectories](https://huggingface.co/datasets/nebius/SWE-agent-trajectories) · [nvidia/Open-SWE-Traces](https://huggingface.co/datasets/nvidia/Open-SWE-Traces) · [mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent)
