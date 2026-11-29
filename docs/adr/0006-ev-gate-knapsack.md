# ADR 0006: EV gate formula and knapsack selection

- Status: accepted
- Date: 2026-11-29
- PRD: Sections 9.3, 9.4; novelty claim N4

## Context

Speculation costs CPU, rate limits and contention. It pays only for the
latency it hides, and it can hide at most the time until the agent's next
call. A fixed probability threshold ignores both, so the PRD asks for an
expected-value gate and a budget-constrained selection.

## Options

1. A fixed threshold on `p`.
2. EV per candidate, then greedy selection.
3. EV per candidate, then an exact 0/1 knapsack over the budget.

## Decision

**The formula.** Option 3, with exactly PRD 9.3's formula
(`engine.ev_gate`):

    EV = p * v_t * min(L, T_lead) - risk * (1 - p) * C_waste - C_contend

| term | meaning | default |
|---|---|---|
| `v_t` | value of the user's time | 1,000 INR/hour |
| `L` | predicted latency of the call | EWMA per (tool, args class); for E1 the larger of the EWMA and the p90 of the last 50 runs |
| `T_lead` | time until the agent's next call | median of the last 20 result-to-next-call gaps |
| `C_waste` | cost of a wasted run | CPU-seconds × 1e-4 INR/CPU-s, plus API cost, plus rate-limit fraction × 0.05 INR |
| `C_contend` | contention penalty | 1 INR when the CPU is above 70% busy or the upstream is full |
| `risk` | weight on waste | 1.0 |

- `T_lead` is 0 until one gap has been seen, so a cold engine speculates
  nothing. This is how the gate respects Amdahl.
- The CPU price derivation: a 15 W core for 1 s is about 4e-6 kWh, which
  at about 10 INR/kWh is about 4e-5 INR. It is rounded up.
- The latency priors before a tool is first observed are 0.05 s (E0) and
  5 s (E1). They are configuration assumptions, not measurements, and are
  replaced by observations after one call.

**Selection** (`engine.select`):
- The constraints are: free concurrency slots (max 2 minus running minus
  queued), CPU-seconds left in the minute's budget, and per-upstream
  speculative tokens.
- Up to 12 candidates are solved exactly by enumeration. A Hypothesis
  test checks this against brute force.
- Beyond 12, selection is greedy by EV per unit of the scarcest resource.
- Mutually exclusive candidates (two argument sets for the same tool) may
  both be selected; their probabilities already sum below 1.

## Consequences

- The gate admits nothing when `T_lead` is unknown, or when the tool's
  observed latency is 0. Both are correct ("nothing to hide") but make cold
  starts slow to begin speculating.
- Every constant is a config field, so the EV-versus-threshold comparison
  (N4, Section 17) can sweep them.
