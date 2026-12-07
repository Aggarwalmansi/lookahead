# `lookahead.sim`: the trace-driven simulator

**Purpose.** PRD Section 12. Replays recorded sessions through the real
engine on a virtual clock, so whole datasets and parameter sweeps can be
evaluated offline. Day 11 is being built in slices; this README lists only
what exists.

## Public API

| Module | API |
| --- | --- |
| `latency_models` | `fit_latency_models(sessions, min_n=5) -> LatencyModels`; `LatencyModels` with `tool_draw(tool, rng)`, `llm_draw(model, rng)`, `to_json`, `from_json`, `version`, `timing_quality`; `Draw(seconds, source, version)`; `model_family`; `MIN_N`, `POOLED` |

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
