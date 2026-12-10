# 0011. Hardware predictor: scope, 16 tool groups, pipelined perceptron

- Status: accepted
- Date: 2026-12-10

## Context

PRD 15 asks for the perceptron tool predictor as synthesizable Verilog,
verified bit-exact against a Python golden model on real agent traces
(E10). It is the hardware lens on the problem: a predictor with fixed
state and a fixed latency, as CPUs use for branch prediction.

The shipped Python M4 (ADR 0016) is not a hardware design:
- 22 classes;
- hashed path-history features into a 4,096-row table (about 88 KB of
  weights);
- updates applied immediately.

PRD 15.1 specifies a smaller design: 16 groups, a 33-bit global history,
one 8-bit weight per bit plus a bias, and a 3-stage pipeline.

## Options

1. **Port the Python M4 to RTL.** This needs hashed feature lookups into a
   4,096-row SRAM per class: 90 KB of state and 12 random reads per class
   per prediction. It is far from a small fixed-latency block, and not
   what PRD 15.1 describes.
2. **PRD 15.1 as written, with a golden model that ignores the
   pipeline.** The golden model would then differ from the RTL whenever
   two records are in flight, so "bit-exact" would hold only with stalls.
3. **PRD 15.1 as written, with a golden model of the pipeline.** The
   golden model reproduces the RTL's delayed update exactly.

## Decision

Option 3.
- **Groups.** The 22 classes fold into 16 groups (`GROUP_OF`):
  - search_text + search_files;
  - edit_file + write_file;
  - run_build + run_lint;
  - web_fetch + web_search;
  - mcp_read + mcp_write;
  - submit + `<end>`.

  Every other class keeps its own group.
- **History.** History bits `[4j+3:4j]` hold the group of the
  (j+1)-th most recent call, and bit 32 is "the last call failed". It is
  all zeros at session start. The history register is outside the module,
  which takes it as `hist_in`, as in PRD 15.2's port list.
- **Arithmetic.**
  - `score = bias + Σ w·x` with `x = ±1`, using saturating 8-bit weights.
  - argmax, lowest index on ties.
  - margin = top − second, saturated to 12 bits.
  - Training follows the multi-class rule of the Python M4 (actual vs best
    rival), with θ = 77 = ⌊1.93·33 + 14⌋.
- **Pipeline.**
  1. S1 registers the inputs.
  2. S2 computes the 16 dot products.
  3. S3 takes the argmax, the margin and the training decision, and writes
     the weights.

  Back to back, the scores of record k see updates up to record k−2 (a
  delayed update, as in hardware branch predictors).
  `hw_perceptron.run(lag=2)` is the golden model of exactly this; `lag=0`
  is the software variant.
- **Reset.** `rst` clears the pipeline only. The weights are learned
  state, loaded from `INIT_FILE` in simulation.
- **Evidence.**
  - Weights are pretrained on train-split sessions.
  - The trace is 100,000 test-split records (`hw/data`, committed with
    sha256s), so CI checks without the datasets.
  - `make -C hw check` compares every output and the final weights.

## Consequences

- **Measured result.** E10 reports bit-exactness, accuracy against the
  Python M4 on the same records, Yosys cells and flip-flops, latency in
  cycles, and the state-size trade-off. Results are in
  `hw/reports/README.md`.
- **Accuracy is not equal to the Python M4's.** It is lower, because the
  feature set is smaller. That correction to PRD 15.3 is logged as
  CORRECTIONS 60.
- **Why hardware constraints are a useful lens.**
  - Bounded memory and constant-time prediction are exactly what an agent
    runtime needs from a predictor on the critical path. A 544-byte table
    and a 3-cycle answer cannot grow with history or stall on a lookup.
  - The gap to the larger models measures what unbounded state buys. Here
    it is 7.8 pp of group accuracy for 166× the state.
- **Nothing depends on `hw/`.** It can be cut without touching the engine
  (PRD scope guard).
