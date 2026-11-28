# `lookahead.profile` — where an agent's time goes

**Purpose.** PRD Section 6: per-session time decomposition, critical path,
Amdahl ceiling, tool latency profiles, repeat-call analysis and the
user-facing opportunity report. Design: ADR 0014.

## Public API

| Module | API |
| --- | --- |
| `decompose` | `decompose(session) -> Decomposition \| None`, `session_intervals(session) -> Timeline`, `sweep(intervals, t0, t1)`, `Interval`, `Kind`, `HUMAN_TOOLS`, `INVARIANT_TOL_S` |
| `critical_path` | `critical_path(session) -> CriticalPath`, `step_dag(session) -> Dag`, `longest_path(weights, edges)` |
| `amdahl` | `amdahl(f, s=inf)`, `hideable_s(session)`, `ceiling(session, decomposition) -> Ceiling`, `combine(ceilings)` |
| `tools` | `tool_profiles(sessions) -> list[ToolProfile]`, `fit_lognormal(xs)`, `ks_statistic`, `quantile`, `duration(call)` |
| `repeats` | `repeat_reads(session)`, `runs_after_edits(session)`, `invalidates(writer, read_path)` |
| `report` | `build_report(sessions, clock, source, pricing, inr_per_usd) -> ProfileReport` (pydantic, JSON round-trips), `share_text(report)`, `cache_summary(sessions, pricing)` |
| `sequences` | `entropy_profile(sequences, ks)` (plug-in + Miller-Madow), `transitions(sequences)`, `row_normalised(counts, labels)` |
| `study` | `load_parquet_source(name, dir)`, `build_study(timed, name, datasets, pricing, provenance) -> StudyResult`, `render(result, name, figures_dir) -> markdown` |

CLI: `lookahead profile [--since 7d] [--project PATH] [--ltf FILE] [--out DIR] [--json]`,
`lookahead report [--from profile.json] [--open] [--share]`. Study:
`make study` (`scripts/build_study.py`) -> `docs/study/`.

## Invariants

- Components are disjoint and sum to `wall_s` within 1 ms
  (`INVARIANT_TOL_S`), on any timeline. A property test checks the sweep
  against an independent interval-union reference.
- Priority where intervals overlap: LLM > tool > permission wait > waiting
  for a prompt > overhead. Parallel tool calls count once.
- `f <= 1`; time totals exclude subagent sessions; untimed sessions
  (`timing_quality = none`) are counted but not decomposed.
- Repeat-read invalidation is conservative: it can only under-count.
- Pure functions over `Session`; time only through the injected `Clock`
  (report timestamp).
