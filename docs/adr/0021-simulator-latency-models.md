# 0021. Simulator latency models

- Status: accepted
- Date: 2026-12-07

## Context

The simulator (PRD 12) needs durations it cannot read from the trace: a
speculative call with no matching later call, and every step of the
nebius and Open-SWE sessions, which have no timing at all. PRD 12.2 asks
for per-tool log-normals and per-model-family LLM step times, fitted on
exact-timing data (hooks recorder, reference agent).

No exact-timing data exists yet. The hooks recorder has not been installed,
and the reference agent arrives on day 12. The owner's 7 Claude Code
sessions have approximate timing only, and in those, permission waits sit
inside tool time (PRD 5.1).

## Options

1. **Wait for exact data** (day 12/13) before fitting anything. This blocks
   the simulator for two days.
2. **Fit on approximate data, labelled.** Use exact sessions whenever any
   exist, otherwise approximate ones, and carry the label and a content
   version on every draw. Refit when exact data arrives.
3. **Hand-set priors** (the engine's `Costs.prior_latency_s`). These are
   assumptions, not measurements (rule 2).

## Decision

Option 2 (owner's choice, day 11):

- Tools: a maximum-likelihood log-normal per canonical tool, reusing
  `profile.tools.fit_lognormal`, plus a pooled fit. Below `min_n = 5`
  samples, a tool draws from the pooled fit.
- LLM steps: the empirical distribution per model family (the name up to
  its first token with a digit), resampled, with a pooled fallback.
  Empirical rather than parametric, because the PRD asks for it.
- Exact sessions, if any, replace approximate ones entirely; mixing would
  hide the permission-wait bias inside an "exact" label.
- Interactive tools and denied or cancelled calls are left out.
- Conditioning on output size or repo size (optional in PRD 12.2) is not
  done yet.

## Consequences

- Simulated results are reproducible and traceable. Each draw records the
  model version (`lm1-<hash>`) and the source it came from.
- Until exact data exists, tool fits are biased long by permission waits,
  so simulated tool share, and with it the speedup, is likely overstated.
  Any result that uses these models must state that they were fitted on
  approximate timing.
- A single log-normal may fit some tools poorly. Each fit's KS distance
  is stored with it, and the day-13 validation (E9) is the check.
- Refit and re-version once hooks data or reference-agent runs exist.
