# ADR 0017: Calibration, M3/M4, MIX and the LLM-drafter baseline

- Status: accepted
- Date: 2026-11-29
- PRD: Sections 8.2, 8.4, 8.5, 8.6, 17.1 (E2)

## Context

Day 7 makes the predictor's probabilities usable by the EV gate. That gate
multiplies P(call) by seconds and money, so "0.3" has to mean that the call
happens 30% of the time. Day 7 also adds the remaining name models: a GRU
(M3), a perceptron (M4) that will be built in Verilog on day 14, and an
online mixture (MIX). Day 6 showed that M2 does not beat M1 on exact calls
with separated CIs, so by the PRD's rule MIX is the shipped model. The
remaining questions were how to calibrate, how to build M3 without a heavy
framework, what M4 should look like so that it maps to hardware, and how
to run the LLM baseline without adding network egress.

## Options

**Calibration.**
1. Temperature scaling only.
2. Temperature scaling, then one isotonic map of the final candidate
   probability (the PRD's wording).
3. Temperature scaling, then isotonic maps keyed by (agent, candidate
   rank).
4. A learned hit model (LightGBM over p, rank, tool and sources), then
   isotonic.

**M3.** PyTorch on CPU (BSD-3, but a dependency of several hundred MB),
or a hand-written NumPy GRU.

**M4.** A linear model over one-hot history (a logistic-regression
look-alike), or a Jiménez-style perceptron with hashed history and
saturating integer weights.

**MIX.** Stacking (a learned combiner, which needs retraining), Bayesian
model averaging (Hedge with η = 1 on log loss, which locks onto one
expert), or Hedge with fixed share.

**LLM drafter.** A free hosted API (network egress, an account, a key) or
a local model.

## Decision

- **Calibration = option 3.** Temperatures for M2, M3 and M4 are fitted on
  validation repos by golden-section search on log loss. Each model then
  gets isotonic maps (PAV with linear interpolation) keyed by
  `agent|rank`, rank in {1, 2, 3+}. A key with fewer than 2,000
  validation candidates falls back to `*|rank`, then to `*`. Each
  calibrated probability is capped at the one ranked above it, so the
  ranker's order (and so top-k accuracy) never changes.
  - Rank matters: at the same raw p the top candidate is right far more
    often than the fourth, so one map over all candidates calibrated the
    whole list but not its top. This showed on the synthetic corpus, where
    top-1 ECE stayed at 0.22.
  - Agent matters: nebius SWE-agent's raw top-candidate ECE is near 0.2,
    Open-SWE's near 0.02.
  - A probe on held-out validation repos (day-6 M2, 915 sessions, fit on
    half the repos, scored on the other half) gave top-candidate ECE
    0.143 → 0.029 and all-candidate ECE 0.030 → 0.006.
  - Option 4 stays in reserve, in case isotonic ever misses the target.
- **ECE confidence intervals** reuse the repo bootstrap. Each item keeps
  the equal-mass bin it has in the full sample, and a resample is a
  weighted sum of per-repo bin totals. The point estimate is exact, and
  1,000 resamples over about a million candidates take milliseconds, not
  minutes. Re-binning every resample would widen the CI slightly; the
  difference is noted here.
- **M3 = NumPy GRU.**
  - Shape: one layer, 128 hidden units. The input is an event-code
    embedding (32) plus an agent embedding (8).
  - Training: truncated BPTT in 64-step chunks, Adam, gradient clipping,
    and early stopping on validation log loss.
  - The backward pass is checked against finite differences in the tests.
  - Inference advances one hidden state per session lazily, at one
    matrix-vector product per event.
  - No new dependency.
  - It ships only if it beats M2 on name top-1 with separated CIs (the
    PRD's "must beat M2", made concrete before the results were read).
- **M4 = hashed perceptron.**
  - Inputs:
    - the last 8 event codes, each `2 · tool + error bit`;
    - the path pair and triple;
    - the agent, and the agent with the last event.
  - These 12 inputs are hashed into a 4,096-row table holding one 8-bit
    saturating weight per class.
  - Training uses Jiménez's margin rule, θ = ⌊1.93 · 12 + 14⌋ = 37,
    updating the true class and the strongest rival. It keeps learning
    online.
  - Every operation is a table lookup, an add or a compare, so day 14 can
    implement the same function in Verilog and check it bit-exactly.
- **MIX = Hedge with fixed share over M1 (online), M2 and M4.**
  - Weights are kept per user key (the agent code), so each user's mixture
    adapts without retraining.
  - `eta`, `alpha` and the starting prior are chosen on validation repos
    from a 5 × 4 grid. Expert distributions are computed once, then the
    grid replays them in NumPy.
  - In offline evaluation MIX shares expert objects with the stand-alone
    models. A per-point memo on each adapter, keyed by `(state.uid,
    len(calls))`, computes each expert once per point. A test checks that
    a shared MIX equals a stand-alone one.
- **LLM drafter = the local `gemma3:1b` via Ollama on 127.0.0.1.** The
  owner chose this on day 7.
  - Data: 500 seeded points from public test repos.
  - Prompt: tool names and statuses only.
  - The script refuses any other host, so no data leaves the machine.
  - Gemma's terms are not an OSI licence. The model is a baseline only,
    never a dependency, and is not shipped.

## Consequences

- The bundle now carries:
  - M3 and M4 weights as `.npy` files (deterministic bytes, so bundles
    stay content-addressed);
  - temperatures;
  - the MIX parameters;
  - every model's calibrator, in `meta.json`.
- `Bundle.predictor()` defaults to calibrated MIX.
- `Candidate.p` is calibrated and `p_raw` keeps the uncalibrated value.
  Calibration changes probabilities, never the order.
- `make predict` now takes much longer than day 6's 10 minutes: it trains
  five models, replays validation, runs ablations and builds the transfer
  matrix. `make llm-baseline` is separate because it needs a local Ollama.
- If isotonic calibration misses ECE < 0.05 on some slice (the owner's
  sessions have no validation data of their own), the report says so; the
  fallback is option 4 or per-user calibration from shadow-mode logs.
