# ADR 0010: Shadow mode as the default first-run mode

- Status: accepted
- Date: 2026-11-29
- PRD: Sections 0 (hard rule 5), 7.5, 9.8

## Context

A wrong speculative result is worse than no speculation. Until speculation
has been shown to produce identical results on the user's own machine and
repos, it must not be served.

## Decision

`effects.config.Mode.SHADOW` is the default.

**What the engine does in shadow mode.**
- It speculates exactly as in `on`, but `on_call` never returns a hit.
- **Would-be hits.** A DONE entry, or a cached result, that passes the
  commit snoop is held. Its equivalence digest is compared with the real
  result's when that arrives.
- **Would-be partial hits.** An entry still in flight is compared when it
  finishes, if it is still valid then. That is exactly when `on` mode
  would have served it.
- **Counting.** Mismatches are counted per tool (`Metrics.shadow_mismatches`).
  Any mismatch on an E0/E1 call is a correctness bug.

**Switching to `on`** requires zero shadow mismatches, or `--force`. That
is enforced by `lookahead mode on` (day 10).

`off` records only.

## Consequences

- **Cost.** The first sessions pay the speculation cost with no benefit.
  `docs/engine/shadow.md` shows what the user would have saved.
- **Evidence.** The day-9 50-session replay
  (`scripts/shadow_replay.py`) exercises shadow mode with real tools and
  must report zero mismatches.
