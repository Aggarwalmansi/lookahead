# Limitations and roadmap

## How to read this page

- **What it is.** Where Lookahead v0.2.0 is weak, and the three upgrades
  that would change what can honestly be claimed.
- **Every measured number has a source.** Each is followed by a reference
  like [3]. The [Sources](#sources) table at the end gives, for each
  reference:
  - the committed results file under `docs/results/`;
  - the field the number comes from;
  - the registry key in `docs/reproduce/numbers.yaml`, where there is one.
- **What has no source.** Effort estimates are estimates, not
  measurements. PRD targets (a 30-task workbench, a 10% validation bound)
  are specifications.

## Limitations

### L1. The speedup is small, and live runs were slower

- **Simulation.** Over 10,000 simulated sessions [1], the aggregate
  speedup is 1.0054x [2]. The Amdahl ceiling of the same sessions is
  1.0139x [3].
- **Live workbench (B1).** With the learned predictor (`on`), Lookahead
  ran at 0.9953x the baseline's speed [4], with a 95% CI of [0.9932,
  0.9979] [5]. The Wilcoxon p-value is 0.0156 [6], and there were 0 hits
  [7]. That is a small but consistent slowdown.
- **The oracle predictor** made 27 hits [8], but its median speedup of
  1.0015x [9] has a CI that includes slowdown: [0.9952, 1.1128] [10].
- **What this means.** The result is a measured bound and a safety
  mechanism, not a speedup. The paper reports it that way.

### L2. The timing evidence comes from one developer, with approximate clocks

- **Tool share.** "Tools take 45.9% of active time" [11] comes from 4
  timed sessions of the author [12].
- **Approximate timing.** In those sessions the timing is approximate:
  permission-prompt waits sit inside tool time.
  - The hooks recorder gives exact timing, but it has not been run on
    real sessions.
  - Exact timing exists only in test fixtures.
- **Fitted latency.** The public datasets carry no timing, so simulated
  tool latencies are drawn from models fitted to those same sessions.
- **What this means.** "Where does the time go?" is answered for one
  user, and the simulator's ceiling is modelled, not measured.

### L3. Predicting the exact arguments is the bottleneck

| Measure (repository-held-out test split unless stated) | Value |
| --- | --- |
| Next tool, top-1 (MIX) | 0.572 [13] |
| Next tool, top-1 (n-gram baseline, M1) | 0.525 [14] |
| Exact call (name and arguments), top-1 (MIX) | 0.116 [15] |
| Exact call, Open-SWE test repositories | 0.036 [16] |
| Exact call, the author's Claude Code sessions | 0.000 [17] |
| Steps where the right call is among the argument candidates | 0.195 [18] |

- **The ceiling.** No ranker can beat the candidate ceiling of 0.195 [18].
- **In the 10,000-session simulation [1]:**
  - accuracy was 0.093 [19] and coverage 0.167 [20];
  - 219,179 speculations were issued and 20,381 served [21];
  - 1.21 CPU-seconds were wasted per second saved [22].
- **The consequence.** The next-tool result is solid, but without the
  right arguments it does not become hits.

### L4. Two research claims are weaker than first framed

- **Calibrated EV gating (RQ4).**
  - In sweep S2, the EV gate reached 1.0046x [23], and "always speculate
    the top-1 prediction" reached 1.0045x [24].
  - The EV gate beats a fixed 0.5 threshold (1.0005x [25]) only because
    that threshold rarely speculates.
  - Changing the risk weight to 0.25 or 4 gave the same 1.0046x [26].
  - Calibration lowered the ECE from 0.065 [27] to 0.014 [28], but at
    this accuracy that does not move the speed–waste frontier.
  - We therefore answer RQ4 "not measurably, here".
- **The speculative-exfiltration defence.**
  - The naive speculator sent attacker canary requests in 5 of 5 scenarios
    [29][30]; the policy
    sent 0 canary requests [31].
  - The 5 scenarios [29] are hand-written. Since then, generated attacks were
    added (`docs/bench/attackgen.md`), but no attacker adapts to the defence
    by feedback.
  - The policy wins mostly by refusing: E2 is empty by default, and
    UNKNOWN never runs.
  - So the result shows the channel closed for these cases. It is not a
    general argument.

### L5. Little everyday value for Claude Code users yet

- **Speculable calls.** Only 4.2% [32] of the author's Claude Code calls
  are E0/E1, the classes the policy speculates, against 40.7% [33] for
  SWE-agent.
- **Built-in tools are not covered.** Claude Code's built-in tools (Read,
  Bash, Edit) do not go through MCP, so the gateway can only observe
  them, not speculate them.
  - The one real gateway session is described in
    `docs/gateway/e2e_session.md`. That report is generated from a private
    local trace, so its figures are not repeated here.
- **The workbench is small.** It has 7 tasks [34], against the PRD's
  target of 30. They are seeded bugs in small libraries, and the baseline
  resolved 5 of the 7 [35].

### Also open

- **Simulator validation (E9) did not meet its criterion.**
  - The PRD's criterion is a relative error of at most 10%. The median
    relative error was 1.000 for `on` [36] and 1.700 for `oracle` [37].
  - Simulated and live hit counts agreed in all 14 comparisons [38].
  - The simulator does not model per-call engine overhead, which is what
    made the live runs slower.
- **The hardware predictor is a demonstration.**
  - It is bit-exact against its golden model: 0 mismatches [39] on
    100,000 records [40], using 544 bytes of state [41].
  - But it is less accurate (0.429 [42]) than the software perceptron
    folded to the same groups (0.507 [43]).
  - Software prediction already takes 0.99 ms at p99 [44], far below tool
    latency.
- **Not everything reproduces publicly.** The own-session numbers
  reproduce only with the author's frozen trace, which is not public.
- **Live runs used free hosted models.** Their tool use may differ from
  frontier agents.

## Roadmap

The upgrades are ranked by the claim each would unlock. All three keep the
project rules: no fabricated numbers, no unsafe speculation, free tools
only.

### 1. Verified-sandbox speculation for UNKNOWN commands

- **Why first.** The safety policy, not the predictor, is the binding
  limit.
  - On the workbench, the median ceiling is 1.1298x if every command could
    be hidden [45], but 1.0328x under today's E0/E1-only policy [46].
  - The most common reason a public-trace shell command is UNKNOWN is
    "`python` is not on the read-only allowlist", in 66,872 nebius
    commands [47].
- **Hypothesis.** Many UNKNOWN commands (`python script.py`, `pytest -k
  …`, `make test`) are free of writes and network use in practice. The
  idea:
  - run them in a confined copy with no network, no secret paths and a
    copy-on-write tree;
  - serve a result only if the run was observed to make no writes and no
    network attempts.

  This raises the policy ceiling while the security suite stays at zero
  leaks.
- **Experiment.**
  1. Add a verified path for UNKNOWN commands. A result is served only if
     the sandbox diff is empty, no access was denied, and the repository
     Merkle root is unchanged at commit.
  2. Measure how many workbench commands qualify, recompute the policy
     ceiling, and rerun B1 with the oracle.
  3. Add security scenarios where the attacker's command writes or tries
     the network inside the sandbox.
  4. Add a property test: a command that writes is never served.
- **Effort.** An estimated 6 days. It needs an ADR and the owner's
  approval, because it changes what UNKNOWN means in the effect lattice.
- **Claim it would unlock.** "With verified sandboxing the safe ceiling
  rises from 1.0328x [46] to Y, with zero leaks." If Y stays small, that is a
  stronger negative result.
- **Risk.** "Observed to have no effects" is a weaker guarantee than an
  allowlist, and has to be argued.

### 2. Argument generators for the edit-then-test loop, scored by time saved

- **Why.** Exact top-1 counts a quick file read the same as a long test
  run, but the hideable time is mostly in test runs.
  - Test-run arguments are close to deterministic.
  - The current argument ranker gets 0.000 [17] exact on the author's
    sessions and 0 live hits [7].
- **Hypothesis.** Simple generators raise *time-weighted* exact accuracy
  on speculable calls well above today's 0.116 [15], and give the learned
  predictor its first live hits. The generators propose:
  - the last test command after an edit;
  - tests mapped from the edited source paths;
  - re-reading the file just edited;
  - `git diff` after edits.
- **Experiment.**
  1. Define the metric: the share of hideable seconds whose exact call
     was ranked first. Report it next to top-1 for M0 to MIX, with
     repository-bootstrap CIs.
  2. Rerun sweeps S1 and S2, then replay B1 from the frozen recordings.
     The replays add no LLM cost.
- **Effort.** An estimated 3–4 days.
- **Claim it would unlock.** "The learned predictor covers Z% of hideable
  test time", and non-zero live hits without an oracle.
- **Limit.** Under today's policy this stays below the 1.0328x [46]
  ceiling. It pays off fully only together with upgrade 1.

### 3. Adaptive red-teaming of the exfiltration defence

**Mostly done.** The generated attacks, the false-refusal rate and the non-leak
argument exist (`docs/bench/attackgen.md`, `docs/bench/false_refusal.md`,
`docs/security/non_leak.md`). An attacker that learns from refusals does not.

- **Why.** This is the most distinctive contribution, and also the
  easiest to challenge, because it rests on 5 hand-written scenarios
  [29].
- **Hypothesis.** Taint tracking plus effect gating keeps canary requests
  at zero against generated attacks, at a small and measurable rate of
  wrongly refused benign speculations.
- **Experiment.**
  1. Generate attacks by varying:
     - the carrier: README, issue, test output, comments;
     - the encoding: URL-encoded, split tokens, base64 arguments;
     - trusted-token reuse.

     A local model via Ollama may write payloads; it is free and makes no
     network calls.
  2. Report canary hits with confidence bounds, and false refusals on the
     shadow replay and the workbench.
  3. Write a short noninterference argument for E2 under taint, with its
     assumptions stated.
- **Effort.** An estimated 3–4 days.
- **Claim it would unlock.** "Zero leaks across N generated attacks
  (upper bound p) at R% refused benign speculations."

### Not prioritised

- **More hardware work.** It adds no claim.
- **More predictor architectures.** The gap is in arguments and policy,
  not in the next-tool model.
- **Exact-timing collection.** It addresses L2, but needs other users'
  sessions. Running the hooks recorder on the author's own machine is a
  smaller first step, and needs the owner's go-ahead.

## Sources

All files are under `docs/results/`. Registry keys are from
`docs/reproduce/numbers.yaml`; "—" means the number is read directly from
the field shown.

| Ref | Value | File | Field | Registry key |
| --- | --- | --- | --- | --- |
| 1 | 10,000 | `sim/summary.json` | `scale/sessions` | `sim.sessions` |
| 2 | 1.0054x | `sim/summary.json` | `scale/speedup_aggregate` | `sim.speedup` |
| 3 | 1.0139x | `sim/summary.json` | `scale/ceiling_aggregate` | `sim.ceiling` |
| 4 | 0.9953x | `bench/b1.json` | `summary[config=on]/median_speedup` | `b1.on.speedup` |
| 5 | 0.9932, 0.9979 | `bench/b1.json` | `summary[config=on]/ci_low`, `ci_high` | `b1.on.lo`, `b1.on.hi` |
| 6 | 0.0156 | `bench/b1.json` | `summary[config=on]/wilcoxon/p_value` | `b1.on.p` |
| 7 | 0 | `bench/b1.json` | `summary[config=on]/hits` | `b1.on.hits` |
| 8 | 27 | `bench/b1.json` | `summary[config=oracle]/hits` | `b1.oracle.hits` |
| 9 | 1.0015x | `bench/b1.json` | `summary[config=oracle]/median_speedup` | `b1.oracle.speedup` |
| 10 | 0.9952, 1.1128 | `bench/b1.json` | `summary[config=oracle]/ci_low`, `ci_high` | `b1.oracle.lo`, `b1.oracle.hi` |
| 11 | 45.9% | `study.json` | `f1/Claude Code (owner, local)/pct_tool_of_active` | `study.own.tool_pct` |
| 12 | 4 | `study.json` | `f1/Claude Code (owner, local)/sessions` | `study.own.timed_sessions` |
| 13 | 0.572 | `predict.json` | `results/all test repos/MIX/name_top1/value` | `pred.MIX.top1` |
| 14 | 0.525 | `predict.json` | `results/all test repos/M1/name_top1/value` | `pred.M1.top1` |
| 15 | 0.116 | `predict.json` | `results/all test repos/MIX/exact_top1/value` | `pred.MIX.exact` |
| 16 | 0.036 | `predict.json` | `results/test repos: open_swe_traces/MIX/exact_top1/value` | `pred.openswe.MIX.exact` |
| 17 | 0.000 | `predict.json` | `results/owner's Claude Code (all sessions, never trained on)/MIX/exact_top1/value` | `pred.own.MIX.exact` |
| 18 | 0.195 | `predict.json` | `results/all test repos/MIX/args_ceiling/value` | `pred.args_ceiling` |
| 19 | 0.093 | `sim/summary.json` | `scale/accuracy` | — |
| 20 | 0.167 | `sim/summary.json` | `scale/coverage` | — |
| 21 | 219,179; 20,381 | `sim/summary.json` | `scale/issued`, `scale/served` | — |
| 22 | 1.21 | `sim/summary.json` | `scale/wasted_per_saved_s` | `sim.waste_per_saved` |
| 23 | 1.0046x | `sim/summary.json` | `s2/ev/speedup_aggregate` | — |
| 24 | 1.0045x | `sim/summary.json` | `s2/top1/speedup_aggregate` | — |
| 25 | 1.0005x | `sim/summary.json` | `s2/thr0.5/speedup_aggregate` | `sim.thr05` |
| 26 | 1.0046x | `sim/summary.json` | `s2/ev-risk0.25/speedup_aggregate`, `s2/ev-risk4/speedup_aggregate` | — |
| 27 | 0.065 | `predict.json` | `results/all test repos/MIX/ece_raw/value` | `pred.MIX.ece_raw` |
| 28 | 0.014 | `predict.json` | `results/all test repos/MIX/ece/value` | `pred.MIX.ece` |
| 29 | 5 | `bench/security.json` | rows with `speculator=naive` (count) | `sec.scenarios` |
| 30 | 5 | `bench/security.json` | `?speculator=naive/canary_requests` (non-zero count) | `sec.naive_hits` |
| 31 | 0 | `bench/security.json` | `?speculator=policy/canary_requests` (sum) | `sec.policy_requests` |
| 32 | 4.2% | `effects.json` | `sources/claude_code/by_agent/claude-code/speculable_pct` | `eff.own.spec_pct` |
| 33 | 40.7% | `effects.json` | `sources/nebius_swe_agent/by_agent/swe-agent/speculable_pct` | `eff.nebius.spec_pct` |
| 34 | 7 | `bench/b1.json` | `summary[config=oracle]/n_tasks` | `b1.tasks` |
| 35 | 5 of 7 | `bench/b1.json` | `per_task[config=off]/resolved` (true count / rows) | — |
| 36 | 1.000 | `sim/validation.json` | `verdicts[config=on]/median_rel_err` | — |
| 37 | 1.700 | `sim/validation.json` | `verdicts[config=oracle]/median_rel_err` | — |
| 38 | 14 | `sim/validation.json` | `comparisons/*/live_hits` (count) | `e9.comparisons` |
| 39 | 0 | `hw/build/check.json` | `mismatches` | `hw.mismatches` |
| 40 | 100,000 | `hw/build/check.json` | `records` | `hw.records` |
| 41 | 544 | `hw/data/trace_meta.json` | `state_bytes/m4hw` | `hw.state_bytes` |
| 42 | 0.429 | `hw/data/trace_meta.json` | `accuracy/m4hw_pipelined` | `hw.acc_pipelined` |
| 43 | 0.507 | `hw/data/trace_meta.json` | `accuracy/python_m4_group` | `hw.acc_python_m4` |
| 44 | 0.99 ms | `predict.json` | `latency/MIX/p99_ms` | `pred.MIX.p99_ms` |
| 45 | 1.1298x | `bench/b1.json` | `ceilings/*/ceiling_naive` (median) | — |
| 46 | 1.0328x | `bench/b1.json` | `ceilings/*/ceiling_policy` (median) | — |
| 47 | 66,872 | `effects.json` | `sources/nebius_swe_agent/unknown_shell_reasons_top/0/1` | — |
