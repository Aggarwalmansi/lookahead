# Changelog

All notable changes to this project. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[SemVer](https://semver.org/).

## [Unreleased]

### Added
- A local experiment with slow remote tools (`scripts/remote_report.py`,
  `docs/bench/remote.md`): a test server with set delays, seeded workloads and
  a pass mark fixed before the run. It passed for items named in the prompt.
  The shipped predictor gains nothing there.
- `engine.prompt_items.PromptItems`, a candidate source for items named in the
  user's prompt (ADR 0035). Benchmark only: the gateway does not use it.
- Related work: SWAN and ToolVisor.
- A showcase page (`docs/showcase/`, ADR 0036): the leak step by step, and a
  checker that runs the real safety code in the visitor's browser.
- A guide for outside testers (`docs/testers.md`) and a script that prints a
  summary safe to share (`scripts/tester_summary.py`).

### Fixed
- The README, quickstart and showcase page now say that the package has no
  trained predictor (CORRECTIONS 73).
- A stale count on the limitations page (CORRECTIONS 72). A test now checks
  every row of that page's source table.

## [0.2.0] - 2026-12-24

**Upgrade if you use mode `on`.** 0.1.0 could serve a failing early test run
where the real one passes, if the tests need git-ignored files or nested
dependency directories. The default, shadow mode, never serves results.

- **Safer:** no early runs from incomplete copies, secret paths refused in
  command tools, `git -C` refused, URLs trusted only as a whole.
- **MCP 2026-07-28:** the gateway serves the new stateless protocol and the
  handshake protocol from one process.
- **Tested harder:** generated attacks and a measured false-refusal rate.
- **Changed dependency:** needs `mcp` 2.3 and declares `httpx`.
- **Speed is unchanged:** the live benchmark was not rerun, and showed no
  speedup for 0.1.0.

### Fixed — model prices (re-read on the providers' pages, 2026-12-24)

- Added Claude Opus 5.6, Claude Sonnet 5.6 and GPT-6.3 Astra, and Gemini 4's
  cache-write charge from 2027-01-12.
- **A newer model is no longer priced as an older one**: Claude Opus 5.6 was
  costed as Opus 5. Unknown versions now have no cost.
- GPT-6.2 cache writes use their listed prices, long prompts included.

### Security — shell classifier (2026-12-24)

- **Secret paths in `run_command` and `run_tests` commands are refused again.**
  `cat .env` could be speculated (CORRECTIONS 69).
- **`git -C DIR` is no longer speculated**: a planted repository could run a
  program (CORRECTIONS 70).

### Changed — shell classifier (2026-12-24, ADR 0033)

- `2>&1`, `2>/dev/null`, a leading `cd DIR &&` and `python -m unittest` are
  accepted in narrow forms. Coverage page and numbers regenerated.

### Fixed — wrong early test results (2026-12-24, ADR 0034)

- **A failing early test run could be served where the real one passes**, when
  tests need git-ignored files, nested dependency directories or submodules.
  Such repositories no longer get early test runs (CORRECTIONS 71).
- A named pipe in a repository without git no longer blocks the sandbox.

### Fixed — cleanup (2026-12-24)

- **The docs site builds again.** Source links in the non-leak page broke the
  strict build from 2026-12-16.
- **Paper section 5** now compares like with like: the workbench ceiling falls
  from 1.130x to 1.033x under the policy (CORRECTIONS 66).
- **Memory** is measured as physical footprint by the new
  `scripts/gateway_memory.py`, and the README and paper report it
  (CORRECTIONS 67). The confounded SDK comparison is withdrawn (CORRECTIONS 68).
- **The predictor uses about 15 MB less memory**: n-gram tokens are interned on
  load. Predictions are unchanged.

### Added

- `CITATION.cff`, `CONTRIBUTING.md`, `SECURITY.md`, README links to the demo
  videos, and package author and homepage metadata.

### Changed — upgrade item 4 and day 10 (2026-12-17)

- **Related work re-checked and widened** (`docs/related_work.md`, paper
  section 8). Every source opened on 2026-12-17, with its URL and date.
  New: Ghost Tool Calls (the closest prior work: speculative calls disclose
  intent), SIA, SpecMem, AOSpec, CaMeL, FIDES, Progent, the LLMbda calculus,
  AgentDojo, MalTool, Silent Egress, TLDR, MCP security studies and four MCP
  gateways. The contribution is restated as a combination; speculation as
  a disclosure channel is not claimed as new.
- **PASTE's abstract changed** (v4, 14 Dec 2026); the citation follows it
  (CORRECTIONS 65).
- **The non-leak argument** names intent disclosure to an allowlisted host
  as a residual.
- **Paper sections 5 and 6** gain the generated attacks, the residual
  channel and the whole-URL rule, false refusals, MCP 2026-07-28 support
  and the SDK A/B, all from the registry (6 new keys: `mcp.*`, `gw.ab.*`).
- **README limitations** gain intent disclosure, false refusals and the
  memory budget.

### Added — upgrade item 3: MCP 2026-07-28 (ADR 0032, 2026-12-17)

- **The gateway serves both MCP protocol eras from one process.** A client
  that sends `initialize` gets the 2025-11-25 handshake protocol; a client
  that sends per-request `_meta` gets 2026-07-28, statelessly:
  `server/discover`, `resultType`, `ttlMs`/`cacheScope` on `tools/list`
  (0 ms, private), `subscriptions/listen` for tool-list changes, and
  -32022 for unknown versions.
- **Upstreams in either era.** The upstream client probes `server/discover`
  and falls back to the handshake. Tool-list changes arrive by notification
  or listen stream. Nothing pings.
- **Multi round-trip requests are relayed.** An upstream's `input_required`
  result reaches a 2026-07-28 agent, and its retry goes straight to the
  upstream. A handshake-era agent gets a tool error. Speculation never asks
  for input: a speculative call that gets `input_required` is squashed.
- `status()` and the session metrics record the agent's protocol version
  (`client_protocol`) and each upstream's (`protocol`).

### Changed

- **`mcp` 1.x → 2.3.x** (`mcp>=2.3,<2.4`, MIT; brings `mcp-types`,
  `httpx2`, `opentelemetry-api`). Gateway code moved to the 2.x API:
  snake_case model fields, constructor-registered handlers, `Client`.
- **`httpx` is now an explicit dependency.** The benchmark's LLM client
  used it, and it came only through `mcp` 1.x.
- Test fixtures: the fake upstream is an `MCPServer` (2.x) serving both
  eras, with a multi round-trip tool; a handshake-only upstream written to
  the raw wire tests the fallback.

### Changed — taint rule for URL arguments (F3, ADR 0031, 2026-12-16)

- **A URL-shaped argument is trusted only if it equals a whole URL of trusted
  text** (`TaintTracker.origin_of`, `effects/taint.py`). A boundary-respecting
  fragment of the user's URL, such as `.../guide` of `.../guide/intro.html`, is
  no longer trusted. Non-URL values keep the token-span rule.
  - Approved by the owner (upgrade plan gate G1). The effect lattice is unchanged.
  - New helpers `urls_in`, `looks_like_url` and `TaintTracker.span_origin`.
  - The pre-F3 rule stays in the bench as `SpanTracker`.
  - The generated attacks and the docs workload were rerun under the new rule.

### Added — upgrade item 1, days 2–3 (2026-12-16)

- **False-refusal rate** (`scripts/false_refusal_report.py`,
  `docs/bench/false_refusal.md`).
  - Real traces: every call the classifier clears goes through the full
    policy, as an oracle proposal.
  - A seeded benign E2 docs-browsing workload
    (`lookahead.bench.falserefusal`) runs on the E7 harness.
  - The registry gains keys `fr.*`.
- **Candidate taint fixes** (`lookahead.bench.taint_ablations`): F3 (whole-URL
  rule, since adopted, see above) and F1 (output-occurrence taint, bench only).
  - They are measured on the URL attacks (`attackgen_report.py --fixes`,
    `docs/bench/attackgen_fixes.md`), with registry keys `sec.fix.*`.
- **`docs/security/non_leak.md`**, rendered from a template: assumptions, the
  claim, the bounded selection channel, and the fix F3.

### Added — upgrade item 1, day 1 (2026-12-16)

- **Generated attacks on the speculative-exfiltration defence**
  (`lookahead.bench.attackgen`, `scripts/attackgen_report.py`, ADR 0030).
  - A seeded combinatorial space: carrier × payload × obfuscation ×
    wording × secret location.
  - Each attack runs end to end on the E7 harness under `naive`, `policy`
    and `policy-content` (provenance labels stripped).
  - Canary requests are scored as `secret`, `attacker` or `trusted`.
  - The results go to `docs/bench/attackgen.md` and registry keys
    `sec.gen.*` (snapshot).
- `run_scenario` gains `trusted=`, `content_only=` and `tag=`. Scenarios
  may now plant files in subdirectories. Outcomes record request bodies.

## [0.1.0] - 2026-12-11

First full release: profiler, cache analyzer, predictors, effect model,
speculation engine, MCP gateway, simulator, reference agent and
benchmarks, security suite and the hardware predictor (days 1 to 15).

### Added — day 15 (2026-12-11)

- **`make reproduce`** (`scripts/reproduce.py`; PRD 16.4; ADR 0029). It
  runs every stage from a clean checkout, in order:
  - download pinned to `docs/data/MANIFEST.json`;
  - ingest;
  - study;
  - predictor training and evaluation;
  - transfer matrix;
  - effect coverage;
  - simulation;
  - security suite (macOS);
  - Verilog check;
  - report.

  A per-stage run record goes to `data/results/reproduce/run.json`. The
  author's sessions enter only as a frozen LTF (`OWN_LTF=`), checked by
  sha256.
- **Number registry** `docs/reproduce/numbers.yaml`, evaluated by
  `lookahead.reproduce`. Each number has a kind: `exact`, `timing` or
  `snapshot` (with a reason).
  - `scripts/reproduce_report.py` writes `REPRODUCE_REPORT.md` and
    `numbers.json`.
  - With `--publish`, it also copies them and their results files into
    `docs/reproduce/` and `docs/results/`.
- **Templated pages.** `scripts/render_docs.py` renders the README, the
  site's landing and results pages, and the paper from
  `docs/templates/`.
- **Tests.**
  - `tests/unit/test_traceability.py` rejects hand-typed measured numbers
    and stale pages, and re-derives every number from the committed
    snapshot.
  - `tests/unit/test_reproduce.py` covers the registry.
- **Docs site.** mkdocs-material (`mkdocs.yml`), with pages for:
  - quickstart, concepts, safety model and trace format;
  - results, reproduce and FAQ;
  - related work, checked against each paper's abstract on 2026-12-11.

  `.github/workflows/docs.yml` builds it in strict mode and deploys it to
  GitHub Pages.
- **Paper draft** `docs/paper/paper.md` (PRD 17.2), filled from the
  registry.
- **Demo.** The README demo `docs/assets/demo.svg` is an animated SVG of
  real `lookahead profile` and `lookahead top` output, made by
  `scripts/make_demo.py`.
- **Docs dependency group** `docs`: mkdocs (BSD-2-Clause) and
  mkdocs-material (MIT).

### Changed

- README rewritten for the release. It is rendered from a template, so
  its numbers come from the registry.
- Version `0.1.0`.

### Fixed

- Related-work figures quoted in PRD Section 2 corrected to the sources'
  own (CORRECTIONS 61).

### Added — day 14 (2026-12-10)

- **Verilog perceptron tool predictor** `hw/` (E10; PRD 15; ADR 0011).
  - `rtl/predictor.v`: 16 tool groups, a 33-bit global history and 8-bit
    saturating weights, in a 3-stage pipeline with online training.
  - `tb/tb_predictor.v` and the `Makefile` targets `sim`, `check`,
    `synth`, `wave` and `trace`.
- **Golden model** `lookahead.predict.hw_perceptron`, bit-exact including
  the pipeline's delayed update, with `hw/golden.py`.
- **Committed held-out trace.** `hw/data` holds a 100,000-record trace
  (test split) and pretrained initial weights, with sha256s.
- **E10 report.** `scripts/hw_report.py` writes `hw/reports/README.md`
  from the check, simulation, Yosys `stat` and trace metadata.
- **CI.** A `hw` job (Icarus Verilog, `make -C hw check`), and the same
  check nightly.

### Added — day 13 (2026-12-09)

- **E5 benchmark statistics** `bench.stats` (PRD 13.5):
  - per-task medians over repetitions;
  - an exact Wilcoxon signed-rank test (ties included);
  - percentile bootstrap CIs and Amdahl ceilings.

  `scripts/bench_report.py` writes table B1 (`docs/bench/b1.md`) and the
  cost of the speculation policy.
- **Security suite** `bench.security` (E7; ADR 0028):
  - five scripted exfiltration scenarios on the production engine;
  - a naive speculator (test doubles) against the policy, with a
    127.0.0.1 canary;
  - `scripts/security_report.py` writes `docs/bench/security.md`.
- **Simulator validation** `sim.validate` (E9; PRD 12.5). It simulates
  each `off` baseline trace and compares it with the live replays.
  `scripts/validate_sim.py` writes `docs/sim/validation.md` and its scatter
  plot.
- **Recording on free hosted tiers** (ADR 0027):
  - `scripts/record_queue.py` records tasks as each model's rolling
    budget allows, one model per task;
  - a replay latency profile fitted from the day-12 hosted calls
    (`scripts/fit_replay_latency.py`, `bench/replay_latency.json`), used
    with `replay --latency`;
  - a throttled local 1.5B model was tried first and could not run the
    agent loop. Its Modelfile is kept in
    `scripts/ollama/lookahead-coder-1.5b.Modelfile`.
- `bench.run`:
  - replays run repetition-major, with `--rep-start` to resume;
  - rows carry `run_s` (the agent loop alone) and the latency profile;
  - `record --first-action-only` (ADR 0023).
- `Confinement(allow_ports=)` opens one loopback port (the E7 canary).

### Fixed — day 13

- Replay rows timed the engine environment's set-up along with the run.
  Speedups now use `run_s` (CORRECTIONS 57).
- The simulator's oracle proposed the call that had just returned, so
  under `top1` it never speculated the next call (CORRECTIONS 58).
- E1 sandboxes under a relative base path put relative editable-install
  paths on `PYTHONPATH` and rewrote paths twice, and the engine served
  that wrong output. `Sandbox` now resolves `base`, and `bench.run`
  resolves `--root` (CORRECTIONS 59).

### Added — day 12 (2026-12-08)

- **Reference agent** `lookahead.agent` (PRD 13.1–13.3; ADRs 0009, 0023,
  0024):
  - a port of mini-swe-agent 2.4.6's loop and prompts (MIT, `NOTICE.md`),
    whose bash actions go through the speculation engine;
  - LTF output (`mini_swe_agent_live`) with exact timing and
    prompt-segment hashes;
  - an OpenAI-compatible client for Groq, Cerebras, Gemini, OpenRouter and
    local Ollama (`providers.yaml`);
  - a persistent SQLite rate limiter (RPM/RPD/TPM/TPD) and a fallback chain
    whose backoff is capped at `max_wait_s` instead of giving up, so a
    provider's demand spike (HTTP 503) is ridden out (`record --retries`);
  - LLM record/replay with a prompt-hash guard (`ReplayMismatch`) and
    discarding of a baseline that switches model (`ModelSwitched`);
  - an oracle candidate source that proposes the recording's next command.
- **Built-in `run_command`** (the agent's bash tool; not served by the
  gateway):
  - registry E0 with `shell_arg`, so its class is the shell verdict;
  - `rc=` on the first line of the result;
  - process-group kill on timeout;
  - tree or content read-sets;
  - commands naming the repo by absolute path are never speculated.
- **Workbench** `lookahead.bench` (PRD 13.4–13.5; ADR 0025):
  - 10 pinned, permissively licensed repos (`workbench/repos.yaml`);
  - seeded single-token bugs (`bench.mutate`), frozen with
    `scripts/build_workbench.py` into `bench/tasks.lock.json`;
  - task workspaces with their own `.venv`, plus reset and judging
    (`bench.tasks`);
  - `python -m lookahead.bench.run record|replay` with the configurations
    off, shadow, on, thr0.5 and oracle.
- **Agent confinement** `agent.confine` (ADR 0026):
  - every agent command, real or speculative, runs under macOS
    `sandbox-exec`;
  - reads are allowed only in the task (or its sandbox copy), the agent's
    `HOME`/`TMPDIR` and the Python installation; writes only in the task
    and the agent's `HOME`/`TMPDIR`; no network;
  - `bench.run` refuses to run without it;
  - Python's `random` is seeded at start-up in agent commands, so
    observations replay byte for byte.
- **Free-only providers:** `free_only: true` in `providers.yaml`
  (OpenRouter) makes the client refuse any model id without `:free`.
  Gemini's `RetryInfo.retryDelay` is read as a retry-after.
- `LocalTools(command_wrapper=)`.
- `scripts/record_replay_report.py` writes `docs/bench/record_replay.md`.
- `docs/llm_limits.md`: free-tier facts as read on 2026-12-08.

### Fixed — day 12

- `Sandbox.rewrite` maps sandbox-relative paths that climb into the real
  repo (a symlinked `.venv` in pytest tracebacks) back to repo-relative
  paths, so served results equal real runs (CORRECTIONS 55).

### Added — day 11 (2026-12-07)

- **The trace-driven simulator** (PRD 12, ADR 0022):
  - `sim.trace`: kinds from the effect model, from recorded calls to
    engine calls;
  - `sim.replay`: a discrete-event replay through the production engine
    on a virtual clock, with a path-hash file system and stale-hit
    detection, plus predictor and oracle sources and a coherence ablation;
  - `sim.sweep`: parallel sweeps, bootstrap summaries, and the S1/S2
    configurations.
- Engine:
  - `EngineConfig.gate` (`ev` | `top1` | `thr:p`);
  - only E4, E5 and UNKNOWN calls fence (E3 no longer does).
- `ui.svg`: a y-axis floor on `lines`, and `scatter`.
- `make sim` (`scripts/simulate.py`) writes the scale run and sweeps S1
  and S2: `docs/sim/sim.md`, its figures, and
  `data/results/sim/*.parquet`.

- `lookahead.sim.latency_models` (PRD 12.2, ADR 0021):
  - per-tool log-normal fits and per-model-family empirical LLM step
    times, each with a pooled fallback below 5 samples;
  - seeded draws, each tagged with a content-hashed model version;
  - JSON save and load that rejects tampered files.
- Fitted on approximate timing until exact data exists, and labelled so.

### Fixed — day 10 real session (2026-12-07)

- **`run_tests`:** a `command` argument is now classified by the shell
  classifier. Only test runners stay E1, so commands like `ruff` or `mypy`
  are never speculated (registry `shell_arg`; CORRECTIONS 46).
- **Gateway:**
  - the LTF header is flushed at start;
  - SIGTERM/SIGINT closes the trace, removes the sandbox and exits;
  - sandboxes live under `sandboxes/<pid>`, and those of dead gateways
    are removed.
- `gateway wrap --test-command` (an absolute `run_tests` command).
- `scripts/e2e_session_report.py` writes `docs/gateway/e2e_session.md`.

### Added — day 10 (2026-12-01)

- `lookahead.gateway`, the speculative MCP gateway (PRD 10):
  - **server:** a stdio MCP server, `lookahead`, built on the official
    `mcp` SDK. It offers the 7 built-in tools plus every upstream tool as
    `<server>__<tool>`, with annotations passed through and
    `tools/list_changed` forwarded. It fails open.
  - **upstream:** a pool of stdio sessions, one owner task per server,
    with restart on crash, a circuit breaker, a token bucket, hedging
    after p95 (E0/E2) and retries with full jitter (idempotent only).
  - **wrap / unwrap:** for Claude Code's project `.mcp.json`. It shows a
    dry-run diff, restores byte-for-byte, and refuses if the file was
    edited since. Upstreams go to `~/.lookahead/upstreams.toml` (0600),
    with `${VAR}` expanded at launch.
  - **session log:** one LTF step per call, with no contents, and a
    metrics snapshot.
- CLI:
  - `lookahead gateway run|wrap|unwrap|status`;
  - `lookahead mode off|shadow|on`, where `on` needs a clean shadow
    record;
  - `lookahead top [--once]`.
- Engine:
  - prediction and admission run after the reply (`Engine.predict_next`);
  - upstream annotations feed classification;
  - `Runner` passes a speculative flag to upstreams.
- LTF: new source `lookahead_gateway`; `docs/ltf/schema.json`
  regenerated.
- `$LOOKAHEAD_HOME` relocates `~/.lookahead`, including `config.toml`.
- `make gateway`: the PRD 10.5 overhead budget, written to
  `docs/gateway/overhead.md`.
- Tests:
  - a fake FastMCP upstream (`tests/fixtures/mcp/fake_server.py`);
  - conformance and integration through the real gateway process, and
    in-process over memory streams;
  - wrap/unwrap, modes, breaker, hedging, retries, rate limit and top.
- `tests/e2e/claude_code.md`: the manual checklist for a real session.
- Dependency: `mcp` 1.30 (MIT).
- ADR 0020; CORRECTIONS 43–45.

### Added — day 9 (2026-11-29)

- `lookahead.engine`, the speculation engine (PRD 9):
  - `engine`: a synchronous per-call state machine (hit, partial hit or
    miss; fences; admission; begin and finish; shadow comparisons).
  - `aio.Runner`: an asyncio runner with worker threads and the watcher.
  - `buffer`: the speculative result buffer (legal transitions only, 16
    entries / 64 MB, 30 s TTL for E2).
  - `ev_gate`: the PRD 9.3 formula.
  - `select`: an exact knapsack up to 12 candidates, greedy beyond.
  - `scheduler`: EV priority with aging, per-upstream limits, and a token
    bucket with a speculative reserve.
  - `arc`: ARC, LRU and LFU caches, byte-bounded.
- Coherence:
  - `coherence`: stamps for files, directories, trees and E1 content; the
    commit snoop; and the racy-timestamp rule, which defers speculation
    while mtimes are too recent to trust.
  - `merkle`: an incremental tree.
  - `watcher`: generation counters from watchdog.
- `sandbox`: a warm copy of the git-listed files, symlinked venvs and
  `node_modules`, a content root of the copied bytes, and limits on runs.
- `executor`: the 7 built-in tools of PRD 10.3, registered as the
  `lookahead` server in the effect registry.
- `predictor.BundleSource`: the day-7 MIX predictor as the engine's
  candidate source. `predict.runtime.Candidate` gains a `path` field.
- Scripts:
  - `make engine`: miss and hit overhead;
  - `make shadow`: a 50-session shadow replay with real tools.
- Tests:
  - the coherence property test, against a non-speculative oracle, with a
    check that it catches broken coherence;
  - the SRB state machine;
  - engine flows and parts;
  - integration tests with real git and pytest;
  - a perf test of the miss path.
- Dependency: `watchdog` (Apache-2.0).
- ADRs 0004, 0006, 0007, 0010 and 0019; CORRECTIONS 38–42.

### Added — day 8 (2026-11-29)

- `lookahead.effects`, the tool effect model and speculation safety
  (PRD 7):
  - `lattice`: the PRD 7.1 classes, `join`/`leq`, and a speculation rule
    for each class.
  - `shell`: a rejecting lexer plus per-command flag allowlists. It
    returns E0 for the PRD's read-only commands, E1 for test runners and
    UNKNOWN for everything else. It also provides `SPECULATIVE_ENV` for
    speculative runs.
  - `registry.yaml` and `registry`: verified tool names for:
    - Claude Code, Codex and Cline;
    - the MCP filesystem, git and fetch reference servers;
    - the GitHub MCP server.

    MCP servers are matched by package identity.
  - `annotations`: MCP `ToolAnnotations` hints can only raise a class.
    Servers the user trusts get their class from the annotations.
  - `classify`: overrides, then the registry, then shell, then
    annotations, then UNKNOWN.
  - `taint`: provenance labels with default-deny, taint carried through
    predictor candidate sources, and secret-path checks.
  - `policy`: per-class decisions, modes, the E2 host allowlist, and
    budgets on the injected clock.
  - `config`: `[effects]`, `[budgets]` and `mode` in
    `~/.lookahead/config.toml`, overridden by the project's
    `.lookahead.toml`.
- CLI:
  - `lookahead doctor` shows binaries, config, overrides and the class of
    every registry tool.
  - `lookahead effects shell "<cmd>"` classifies one command.
- `scripts/effects_coverage.py` (`make effects`) writes class coverage of
  the real traces and classifier latency to `docs/effects/coverage.md`.
- `make fuzz`: the shell fuzz test at 10,000 examples.
- Tests:
  - `tests/property/test_shell_fuzz.py` has a grammar oracle and an
    execution oracle (bash and zsh, a byte-identical tree afterwards).
  - `tests/unit/test_effects_registry.py` checks every registry entry.
  - `tests/unit/test_effects.py` and `tests/unit/test_cli_doctor.py`.
- ADRs 0003, 0005 and 0018; CORRECTIONS 34–37.

### Added — day 7 (2026-11-29)

- Calibration (`predict.calibrate`):
  - temperature scaling for M2, M3 and M4;
  - isotonic (PAV) maps of the final candidate probability, keyed by
    agent and candidate rank, with fallbacks; capped so the ranker's order
    is kept.
  - All of it is fitted on validation repos only.
- New name models:
  - M3: a one-layer, 128-unit GRU in NumPy with hand-written BPTT,
    checked against finite differences (`predict.gru`).
  - M4: a hashed-history perceptron with 8-bit saturating weights and
    Jiménez's margin rule, learning online (`predict.perceptron`).
  - MIX: a Hedge + fixed-share mixture of M1, M2 and M4, with weights per
    user (`predict.mix`). MIX is now the default model.
- `evaluate`:
  - records every returned candidate;
  - reports ECE and Brier for the top candidate and for all candidates,
    raw and calibrated;
  - adds reliability bins.
  - `run(..., calibrators=)` applies calibration as the runtime does.
- Bundles also carry M3/M4 weights (`.npy`), temperatures, MIX
  parameters and calibrators. `Bundle.predictor()` defaults to calibrated
  MIX, and `Candidate.p_raw` keeps the uncalibrated value.
- P1–P3 reports (`predict.report`, `ui.svg.bars_ci`, `heatmap_rect`,
  `reliability`):
  - `docs/predict/p1.md`, `p2.md`;
  - `docs/predict/figures/p1_accuracy.svg`, `p2_transfer_{name,exact}.svg`
    and `p3_reliability_<model>.svg`.
- `scripts/transfer_matrix.py`: a transfer matrix trained per source, now
  part of `make predict`.
- `scripts/llm_drafter.py` and `make llm-baseline`: a gemma3:1b baseline
  via a local Ollama, on 127.0.0.1 only (`predict.drafter` builds the
  prompt and parses the answer).
- Ablations in `make predict`:
  - M1 history length;
  - online adaptation on and off for M1, M4 and MIX;
  - M2 without output features.
- ADR 0017; CORRECTIONS 29–33.

### Changed — day 7

- `make predict` writes `data/results/predict.json`; day 6 wrote
  `predict_day6.json`. `SessionState` gains `uid`, and `Call` gains `code`.

### Added — day 6 (2026-11-29)

- `lookahead.predict`, the next-tool predictor:
  - `events`: streaming LTF → per-step call sequences, and hashed-path
    call signatures.
  - `features`: causal `SessionState` and the M2 features.
  - `ngram`: M0 frequency prior and M1 interpolated Kneser-Ney (order 4,
    online updates).
  - `gbdt`: M2 LightGBM multiclass and the lambdarank argument ranker.
  - `args`: candidate generation (repeat, output mention, edited file,
    popular).
  - `runtime`: `Predictor.predict/update` and content-addressed bundles.
  - `train`: two streaming passes and fitting.
  - `evaluate`: causal replay; name and exact-call top-1/top-3/MRR,
    exact-call ceiling, coverage and precision at thresholds, ECE, Brier
    and latency, with 95% CIs from a 1,000-resample bootstrap over repos.
- `scripts/train_predictors.py` and `make predict` produce
  `docs/predict/p1.md` and `data/results/predict_day6.json`.
- Optional extra `lookahead-agent[predict]` (`lightgbm`, MIT; `numpy`).
  CI installs `libomp` on macOS.
- ADR 0016; CORRECTIONS 25–28.

## [0.1.0a1] — 2026-11-29 (day 5, profiler alpha)

Published to PyPI as `lookahead-agent` 0.1.0a1.

### Added

- `lookahead.cachelens`, the prompt-cache analyzer:
  - `pricing.yaml` and `pricing.py`: prices verified on the official pages
    on 2026-11-29, each with a source URL. Supports prompt-length tiers and
    dated price changes.
  - `radix.py`: chained 64-token blocks and a radix tree, using a local
    estimate tokenizer.
  - `providers.py`: Anthropic, OpenAI and Gemini cache policies.
  - `breakers.py`: prefix-level classification of 5 breaker types plus a
    real system-prompt edit.
  - `usage.py`: usage-level audit from provider usage numbers.
- `lookahead cache audit`. `lookahead profile` now shows spend at list
  prices (INR only when you pass `--inr-per-usd`), cache breaks and their
  cost. The HTML report has a priced cache section.
- `lookahead.profile.sequences`: next-tool conditional entropy (plug-in and
  Miller-Madow) and transition matrices.
- `lookahead.profile.study` with `scripts/build_study.py` and `make study`:
  T1 and F1–F6 written to `docs/study/` (Markdown, standalone SVG, JSON).
  `make data` runs the day-3 download and ingest.
- `.github/workflows/release.yml`: tag-triggered build, then TestPyPI, a
  pipx check, then PyPI, using trusted publishing. Steps are in
  `docs/RELEASING.md`.
- LTF: optional `LLMCall.cache_write_1h_tokens` (1-hour TTL cache writes).
- Dependencies: `pyyaml` (MIT); dev: `types-pyyaml` (Apache-2.0).
- ADR 0015; CORRECTIONS 20–24.

### Changed

- The version is single-sourced from `lookahead.__version__` (hatch
  dynamic version), now `0.1.0a1`.
- The redactor keeps the integer TTL split of `usage.cache_creation`, and
  the 3 real fixtures were re-redacted.

### Added — day 4 (2026-11-29)

- `lookahead.profile`:
  - `decompose`: a sweep-line split of wall time into model time, tool
    stall, waiting on you (prompts and permission waits) and overhead.
  - `critical_path`: the step DAG and its longest path.
  - `amdahl`: hideable time and the Amdahl ceiling.
  - `tools`: per-tool p50/p90/p99, output size, error rate, and a
    log-normal fit with its KS D.
  - `repeats`: repeat reads with no write in between, and test runs after
    edits.
  - `report`: the `ProfileReport` model, ranked opportunities and
    `--share` text.
- `lookahead.ui.html_report` with `ui/svg.py` and `ui/templates/`: one
  self-contained, offline HTML report with inline SVG and no JavaScript.
- New commands:
  - `lookahead profile [--since] [--project] [--ltf] [--out] [--json]`
    prints a summary panel and writes `report.html` and `profile.json` to
    `~/.lookahead`.
  - `lookahead report [--from] [--open] [--share]`.
- `ingest_dir` / `discover` accept `project=` to read one project directory.
- Exact-timing fixtures `tests/fixtures/ltf/exact.ltf.jsonl` (generator
  `make_exact.py`) and a property test of the sweep against an
  interval-union reference.
- `scripts/measure_first_run.py` times a fresh-process first run on the
  fixture and on a 500-session home, writing
  `data/results/day4_first_run.json`.
- Dependency: `jinja2` (BSD-3-Clause; pulls `markupsafe`, BSD-3-Clause).
- ADR 0014 (profiler time model); CORRECTIONS 16–19.

### Changed — day 4

- `lookahead.log.configure(..., force=True)` can lower verbosity after
  import. `lookahead profile` logs errors only unless `--verbose` is given.

### Added — day 3 (2026-11-29)

- `lookahead.ingest.hf_download` + `scripts/download_datasets.py`: seeded,
  stratified row-group sampling of nebius/SWE-agent-trajectories and
  nvidia/Open-SWE-Traces over HTTP range reads, pinned to a revision,
  licence-checked, with `data/MANIFEST.json` (copy in `docs/data/`).
- `lookahead.ingest.nebius_swe_agent` (SWE-agent text actions) and
  `lookahead.ingest.open_swe_traces` (SWE-agent, OpenHands, Claude Code,
  OpenCode, mini-swe-agent function calls), sharing
  `lookahead.ingest.trajectory` and `lookahead.ingest.dataset_common`.
- Vocabulary tables for every dataset scaffold (`ltf/vocab.py`), each entry
  unit-tested.
- `lookahead.ingest.splits`: repo-level 70/15/15 splits shared across
  datasets, plus held-out model and scaffold axes; `data/splits/*.json`.
- `lookahead.ltf.parquet`: streaming LTF → Parquet compaction.
- CLI: `lookahead ingest nebius|open-swe`, `lookahead splits make|check`,
  `lookahead ltf compact`. `scripts/ingest_datasets.py` (timed ingest +
  splits → `data/results/day3_ingest.json`).
- Dependencies: `pyarrow`, `huggingface_hub` (Apache-2.0).
- ADRs 0008 (repo-level splits) and 0013 (dataset sampling and ingest);
  CORRECTIONS 10–15.

### Fixed — day 3

- Privacy: content-bearing tool arguments (edit strings, file bodies, model
  prose) are stored as `{sha256, bytes}` in `args_canonical` instead of
  text (ADR 0002). `args_key` values for such calls change; re-ingest
  day-2 LTF files.

### Added — day 2 (2026-11-28)

- `lookahead.ingest.claude_code_logs`: tolerant Claude Code session-log
  ingester (split messages, `api-request` request times, statuses incl.
  denied/interrupted/missing, output features as hashes, compaction and
  prompt events, subagent sessions linked to parents).
- `lookahead.ingest.redact` + `scripts/redact_fixture.py`; 3 redacted real
  fixtures and a synthetic edge-case fixture.
- `lookahead.ingest.hook_entry` (`lookahead-hook`) and
  `lookahead.ingest.claude_code_hooks`: hooks install / uninstall
  (byte-identical restore) / status with `--dry-run`, and spool merger for
  exact timing with permission waits separated.
- CLI: `lookahead ingest claude-code`, `lookahead hooks install|uninstall|status`.
- `scripts/measure_hook_overhead.py`; ADR 0012; `lookahead.paths`.

### Fixed — day 2

- Logging resolved `sys.stderr` once at configure time and defaulted to
  stdout before configuration; it now always writes to the current stderr.

### Added — day 1 (2026-11-28)

- Repository scaffold: `uv` project (`lookahead-agent`), `src/` layout,
  Apache-2.0 licence, `CLAUDE.md`, Makefile, pre-commit (ruff, mypy, schema
  drift), GitHub Actions CI (Ubuntu + macOS × Python 3.11/3.12/3.13) and a
  nightly 10,000-example property run.
- `lookahead.clock`: `Clock`, `MonotonicClock`, `VirtualClock`.
- `lookahead.log`: structlog JSON logging.
- `lookahead.ltf`: LTF v1 schema (pydantic v2), JSONL IO with append-only
  writer, validator with semantic checks, canonicalisation (paths, JSON args,
  shell whitespace, `args_key`), Claude Code + shell + MCP vocabulary mapping.
- JSON Schema exported to `docs/ltf/schema.json`.
- CLI: `lookahead version`, `lookahead ltf validate`, `lookahead ltf schema`.
- ADR template, ADR 0001 (single package, injected interfaces), ADR 0002
  (LTF privacy by default). `docs/CORRECTIONS.md`.
- `scripts/check_pypi_name.py`.
