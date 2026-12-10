# `lookahead.sim`: the trace-driven simulator

**Purpose.** PRD Section 12. The simulator replays recorded sessions
through the real engine on a virtual clock, so whole datasets and
parameter sweeps can be evaluated offline. Design: ADRs 0021 (latency
models) and 0022 (replay).

## Public API

| Module | API |
| --- | --- |
| `latency_models` | `fit_latency_models(sessions, min_n=5) -> LatencyModels`; `LatencyModels` with `tool_draw(tool, rng)`, `llm_draw(model, rng)`, `to_json`, `from_json`, `version`, `timing_quality`; `Draw(seconds, source, version)`; `model_family`; `MIN_N`, `POOLED` |
| `trace` | `stream_sessions(path, keep)`, `session_from_records(header, steps) -> SimSession` (`seq`, `steps` of `SimCall`s); `kind_of(tool, path, command)`; `engine_call(kind, sig, path)` |
| `replay` | `simulate(session, SimConfig, latency, predictor_factory) -> SessionResult` (`speedup`, `ceiling`, `stale_hits`, ...); `SimConfig(predictor, gate, latency_scale, max_concurrent, cpu_per_min, cache, coherence, risk_aversion, seed)`; `PredictorSource`, `OracleSource` |
| `sweep` | `run(sessions, configs, latency, bundle_path, workers)` (multiprocessing), `summarise(rows)`, `bootstrap`; `S1_SCALES`, `S1_POLICIES`, `S2_CONFIGS`, `s1_configs` |
| `validate` | `compare(rows, baselines, latency, predictor_factory)` -> `Comparison`s (live vs simulated reduction and hits, E9); `verdicts(comparisons)`; `baseline_session(ltf)`; `SIM_CONFIGS` |

Script: `make sim` (`scripts/simulate.py`) writes `docs/sim/sim.md`, its
figures, and `data/results/sim/*.parquet`.

## Invariants

- **Seeded.** Draws use only the `random.Random` the caller passes in, so
  the same seed and the same models give the same draws.
- **Versioned.** `version` is a hash of the fitted parameters. Every `Draw`
  carries it, and `from_json` rejects a file whose contents do not match
  its version.
- **Labelled.** `timing_quality` says what the models were fitted on:
  `exact` if any exact-timing session was given (then only those are used),
  else `approximate`, else `none` (and every draw raises `LookupError`).
- **Fallback.** A tool or model family with fewer than `min_n` samples
  draws from the pooled model; `Draw.source` says which one was used.
- **Executed calls only.** Interactive tools (`HUMAN_TOOLS`) and denied or
  cancelled calls are not fitted.
- **Production engine.** The replay runs the production `Engine`; only
  the clock, the file system and the executor are simulated. With no
  speculation, it reproduces the analytic baseline exactly.
- **Causal.** The predictor sees only completed calls. Only the oracle
  looks ahead.
- **Stale hits are counted** by comparing each served result with the
  result at the moment of the call. They are 0 unless `coherence="none"`,
  which turns off the snoop and the fences.
- **Worker-independent results.** For a seed, results do not depend on the
  number of workers: draws depend only on (seed, session id), and
  predictors run with online learning off.
