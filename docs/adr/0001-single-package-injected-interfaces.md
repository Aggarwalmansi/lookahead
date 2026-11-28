# 0001. Python single package with injected Clock/Executor interfaces

- Status: accepted
- Date: 2026-11-28

## Context

The same speculation engine must run in three places: the live MCP gateway
(real time, real tools), the trace-driven simulator (virtual time, recorded
tools) and tests (fake everything). If these were separate code paths, the
simulator would measure a model of the system rather than the system.

## Options

1. **One package, engine as a pure library with injected `Clock`, `Executor`
   and `FileSystemView` interfaces.** One codebase; simulator results apply to
   production code by construction. Costs a little indirection.
2. Separate simulator that re-implements engine logic. Faster to hack, but
   results drift from the real engine and must be re-validated constantly.
3. Multiple packages (core, gateway, sim). Cleaner dependency boundaries, but
   more release overhead for a 15-day build and one maintainer.

## Decision

Option 1. `lookahead` is one installable package (`lookahead-agent` on PyPI)
with `src/` layout. All time goes through `lookahead.clock.Clock`
(`MonotonicClock` in production, `VirtualClock` in simulator and tests).
`Executor` and `FileSystemView` follow the same pattern when the engine is
built (day 9).

## Consequences

- Library code never calls `time.time()`/`time.monotonic()` directly; review
  for it. Tests never sleep on wall time.
- Heavy optional dependencies (ML, MCP SDK) are imported lazily inside the
  modules that need them, so `lookahead profile` stays fast to start.
