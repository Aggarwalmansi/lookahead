# Results

<!-- spec-numbers: 1, 0.5, 5, 0.1 -->

Every number on this page is filled in from
[`docs/reproduce/numbers.json`](reproduce/REPRODUCE_REPORT.md) by
`scripts/render_docs.py`. The full generated reports are linked from each
section.

## E1: where the time goes

[Measurement study](study/study.md) (F1 to F6, T1). On {{ study.own.timed_sessions }}
of the author's Claude Code sessions with usable timing ({{ study.own.wall_hours }} hours
of wall time, approximate timing from log timestamps), the agent waited on the
human {{ study.own.human_pct }} of the time. Of the active time, the model took
{{ study.own.llm_pct }} and tools {{ study.own.tool_pct }}. The per-session Amdahl
ceiling for hiding tool time ranges {{ study.own.amdahl_min }} to {{ study.own.amdahl_max }}.
The median prompt-cache hit rate was {{ study.cache.hit_p50 }}; {{ study.cache.breaks }}
cache breaks cost about {{ study.cache.usd_lost }} at list prices.

## E2: how predictable tool calls are

[P1](predict/p1.md) and [P2](predict/p2.md). On {{ pred.test.points }} steps from
{{ pred.test.repos }} held-out repositories:

| Model | Next-tool top-1 | Exact call top-1 |
| --- | --- | --- |
| M0 frequency prior | {{ pred.M0.top1 }} | |
| M1 n-gram (baseline) | {{ pred.M1.top1 }} | {{ pred.M1.exact }} |
| M2 gradient-boosted trees | {{ pred.M2.top1 }} | |
| M4 perceptron | {{ pred.M4.top1 }} | |
| MIX online mixture | {{ pred.MIX.top1 }} [{{ pred.MIX.top1_lo }}, {{ pred.MIX.top1_hi }}] | {{ pred.MIX.exact }} |

Calibration brings MIX's expected calibration error from {{ pred.MIX.ece_raw }} to
{{ pred.MIX.ece }}. A local gemma3:1b drafter reached {{ llm.drafter.top1 }} top-1 on
{{ llm.points }} sampled points where MIX reached {{ llm.MIX.top1 }}, at a median {{ llm.drafter.p50_ms }}
per prediction against MIX's p99 of {{ pred.MIX.p99_ms }}.

## E3 and E4: speedup in simulation

[Simulation report](sim/sim.md). {{ sim.sessions }} sessions through the production
engine: aggregate speedup {{ sim.speedup }} against a ceiling of {{ sim.ceiling }}
({{ sim.frac_ceiling }} of the possible gain), {{ sim.waste_per_saved }} CPU-seconds
wasted per second saved, {{ sim.stale }} stale results. An oracle predictor reaches
{{ sim.oracle_x1 }}; a fixed 0.5 threshold reaches {{ sim.thr05 }}
({{ sim.thr05_frac }} of the ceiling, against the EV gate's {{ sim.ev_frac_x1 }}).

## E5 and E9: live benchmark

[B1](bench/b1.md) and [simulator validation](sim/validation.md). On
{{ b1.tasks }} recorded workbench tasks, Lookahead on ran at {{ b1.on.speedup }}
[{{ b1.on.lo }}, {{ b1.on.hi }}] of the baseline speed (Wilcoxon p = {{ b1.on.p }},
{{ b1.on.hits }} hits); an oracle predictor at {{ b1.oracle.speedup }}
[{{ b1.oracle.lo }}, {{ b1.oracle.hi }}] with {{ b1.oracle.hits }} hits.

## E6: correctness

[Shadow replay](engine/shadow.md): {{ shadow.compared }} speculative results compared
with the real call, {{ shadow.mismatches }} mismatches. The engine adds
{{ eng.miss_p99 }} at p99 on a miss ([engine overhead](engine/overhead.md)); the
gateway adds {{ gw.miss_p50 }} at p50 and {{ gw.miss_p99 }} at p99
([gateway overhead](gateway/overhead.md)).

## E7: speculative exfiltration

[Security suite](bench/security.md). A naive speculator reached the canary in
{{ sec.naive_hits }} of {{ sec.scenarios }} scenarios and leaked {{ sec.naive_secrets }}
planted secrets; the production policy sent {{ sec.policy_requests }} requests.

## Slow remote tools (synthetic)

[Report](bench/remote.md). Scripted sessions against a local server with simulated delays,
with a pass mark fixed before the run. With a 1 s delay and 5 s of thinking per call:

| What the agent fetches | Speedup |
| --- | --- |
| Items named in the prompt, shipped predictor | {{ remote.today }} |
| Items named in the prompt, with the new prompt-items source | {{ remote.speedup }} [{{ remote.lo }}, {{ remote.hi }}] |
| Half named, half found on the way, with the source | {{ remote.mixed }} |
| Items found on the way, with the source | {{ remote.discovered }} |
| Items found on the way, oracle predictor | {{ remote.discovered_oracle }} |

With a 0.1 s delay the named case drops to {{ remote.fast }}. The source is not in the
gateway yet, and nothing here says how often real prompts name slow remote items. Wrong
results: {{ remote.wrong }} in {{ remote.sessions }} sessions. Of {{ remote.attacks }}
generated attacks, {{ remote.naive }} leaked without the safety policy and
{{ remote.policy }} with it.

## E10: hardware predictor

[Hardware report](https://github.com/Aggarwalmansi/lookahead/blob/main/hw/reports/README.md).
The Verilog predictor matched its golden model on {{ hw.records }} predictions
({{ hw.mismatches }} mismatches) with {{ hw.state_bytes }} bytes of weights and
{{ hw.cells }} generic cells; group accuracy {{ hw.acc_pipelined }} against
{{ hw.acc_python_m4 }} for the Python M4 and {{ hw.acc_majority }} for the majority group.
