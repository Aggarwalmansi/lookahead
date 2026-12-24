---
title: "Lookahead: Safe Speculative Tool Execution for Coding Agents at the Protocol Layer"
subtitle: "Draft, not peer reviewed"
---

<!-- spec-numbers: 0, 1, 0.5, 2, 3, 8, 12, 16, 30, 33, 50, 60, 95%, 150, 2025, 2026 -->

## Abstract

Coding agents alternate between model inference and tool calls, and wait on
both. Recent systems hide tool latency by executing predicted calls
speculatively inside agent-serving stacks or with extra drafter models. We
ask how much such speculation can deliver for coding agents on a developer's
own machine, and at what risk. Lookahead is an open-source speculative
executor that sits at the Model Context Protocol (MCP) layer between an
unmodified agent and its tools. It classifies every tool on an effect
lattice, runs only reads and sandboxed side-effect-free computation early,
commits a result only when the real call is identical and its read-set is
unchanged, and decides what to run with an expected-value gate on calibrated
probabilities from cheap learned predictors. We release a measurement study
of {{ data.public.sessions }} public coding-agent trajectories and the
author's Claude Code sessions, in a privacy-preserving trace format. Next-tool
prediction reaches {{ pred.MIX.top1 }} top-1 on held-out repositories
(n-gram baseline {{ pred.M1.top1 }}) with expected calibration error
{{ pred.MIX.ece }}, but exact-argument prediction reaches only
{{ pred.MIX.exact }}. In trace-driven simulation of {{ sim.sessions }}
sessions, speculation is lossless ({{ sim.stale }} stale results) and
achieves {{ sim.speedup }} against an Amdahl ceiling of {{ sim.ceiling }}; on
a live workbench the learned predictor gets no hits. We identify
*speculative exfiltration*, in which attacker-controlled text steers
speculative network calls, show that a naive speculator leaks in
{{ sec.naive_hits }} of {{ sec.scenarios }} scenarios, and close it with a
taint-and-effect policy that sends {{ sec.policy_requests }} requests. The
main lesson is a bound: on today's coding agents, safely hideable tool time
is small, so safety and measurement, not speedup, are the contribution.

## 1. Introduction

A coding agent behaves like an in-order processor with long stalls. The model
generates a tool call, the agent runs it, and the model cannot proceed until
the result arrives. Processors answer stalls with prediction, speculation and
a commit stage that makes speculation invisible. Several 2025–2026 systems
bring these ideas to agents ([related work](#8-related-work)). They live in
agent-serving systems or need a second model, and they report speedups on
benchmarks where tool time is a large share of the total.

We built Lookahead to answer a narrower question: what can a developer get
today, with an unmodified agent on their own machine, without any risk that
speculation changes what the agent sees or does? Answering it requires
measuring first. If tools are a fraction *f* of the agent's active time,
hiding all of it speeds the session by at most 1/(1-f) (Amdahl's law). Every
speedup we report is shown next to that ceiling and next to the waste it
cost.

Our contributions are a combination; we do not claim to be first with
speculative tool execution.

- **N1 Protocol-layer speculation.** A speculative MCP gateway that works
  with unmodified agents and models, installs in one command and is fully
  reversible.
- **N2 Effect lattice with commit semantics.** A conservative effect
  classification of tool calls and a lossless-commit invariant based on
  read-set stamps, tested with property tests and shadow mode.
- **N3 Speculative exfiltration.** A Spectre-like channel in agent
  speculation and a taint-and-effect policy that closes it, with its cost
  in hideable time measured.
- **N4 Calibrated expected-value gating** under budgets, compared with
  fixed thresholds.
- **N5 An open measurement study and trace format** (LTF) with converters,
  and a reproduce pipeline in which every number in this paper is traced to a
  results file.

## 2. Background

**The agent loop.** An agent such as Claude Code or SWE-agent repeats: send
the conversation to a model, receive text and tool calls, execute the calls,
append the results. Tool calls read files, search, run tests and builds, and
edit files. A session also waits on the human: reading output, approving
permission prompts, typing the next request.

**MCP.** The Model Context Protocol connects agents to tool servers over
stdio or HTTP. A proxy that speaks MCP on both sides can observe and
accelerate every MCP tool without changing the agent. Agents' built-in tools
that bypass MCP can only be observed.

**Speculation.** Processors predict branches (two-level adaptive predictors,
perceptron predictors), execute past them, and squash wrong-path work at
commit; Tomasulo's algorithm and reorder buffers keep results invisible until
then. Spectre showed that speculation leaks through side effects that
squashing does not undo. LLM inference uses speculative decoding. The agent
analogue predicts the next tool call and runs it before the model asks.

## 3. Measurement study (E1, E2)

**Data.** {{ data.nebius.sessions }} SWE-agent trajectories from
nebius/SWE-agent-trajectories ({{ data.nebius.calls }} tool calls) and
{{ data.openswe.sessions }} trajectories from nvidia/Open-SWE-Traces
({{ data.openswe.calls }} tool calls, five scaffolds), sampled with a fixed
seed at pinned revisions, plus {{ data.own.sessions }} of the author's Claude
Code sessions ({{ data.own.calls }} tool calls). All are converted to LTF,
which stores hashes, sizes and token counts but no contents. Train,
validation and test splits are by repository ({{ data.public.repos }}
repositories), so no test repository is seen in training.

**Where time goes.** Public trajectories carry no timing, so time is measured
only on the author's sessions, from log timestamps (approximate: permission
waits fall inside tool time). Over {{ study.own.timed_sessions }} sessions
with usable timing ({{ study.own.wall_hours }} hours), the agent waited on
the human {{ study.own.human_pct }} of the wall time. Of the active time, the
model took {{ study.own.llm_pct }} and tools {{ study.own.tool_pct }}. Tool
latency is heavy-tailed: the median test run took {{ study.own.tests_p50 }}.
The Amdahl ceiling for hiding tool time ranged {{ study.own.amdahl_min }} to
{{ study.own.amdahl_max }} per session (median {{ study.own.amdahl_median }}),
and that ceiling assumes every tool call could be hidden.

**Predictability.** The conditional entropy of the next canonical tool falls
from {{ study.nebius.h0 }} bits with no context to {{ study.nebius.h4 }} bits
given the last four tools on nebius, and from {{ study.openswe.h0 }} to
{{ study.openswe.h4 }} bits on Open-SWE: the next tool is predictable, more
so for some scaffolds than others.

**Prompt cache.** The median per-session prompt-cache hit rate was
{{ study.cache.hit_p50 }}; {{ study.cache.breaks }} cache breaks rewrote
tokens worth about {{ study.cache.usd_lost }} at list prices.

**Safe share.** Classified by Lookahead's effect model, {{ eff.nebius.spec_pct }}
of SWE-agent calls, {{ eff.openhands.spec_pct }} of OpenHands calls and
{{ eff.own.spec_pct }} of the author's Claude Code calls are speculable reads
or hermetic computations. Most shell commands are not provably read-only, so
the allowlist refuses them.

## 4. Design

Lookahead is a single Python package. The MCP gateway wraps a project's MCP
servers (`lookahead gateway wrap`) and passes every call through the engine.

**Effect lattice.** E0 local read < E1 hermetic compute < E2 trusted network
read < E3 untrusted network read < E4 local write < E5 external effect =
UNKNOWN. Evidence from a registry of known tools, MCP annotations and an
allowlist-only shell classifier is joined, so evidence can only raise a
class; only an explicit user override lowers one. E0 needs an unchanged
read-set at commit, E1 runs in a sandbox copy and needs the repository's
content Merkle root unchanged, E2 needs untainted arguments and an
allowlisted host, and E3 and above never run early. Writes are coherence
fences.

**Lossless commit.** Each speculation records stamps of its read-set (file
metadata, directory listings, subtree hashes, content roots for sandboxed
runs) when it starts, when it finishes and again at commit. A result is
served only if the real call's canonical arguments match and all stamps are
equal. A racy-timestamp rule defers stamps newer than a grace period
(50 ms by default) so that a write in the same timestamp tick cannot hide.

**Predictors.** M0 is a frequency prior, M1 an online n-gram model, M2
gradient-boosted trees on recent history and output features, M3 a small GRU,
M4 a hashed perceptron, and MIX an online mixture of M1, M2 and M4. An
argument ranker proposes concrete calls from repeats, edits, mentions in
recent output and popular arguments. Isotonic calibration per agent maps
scores to probabilities.

**Expected-value gate.** A candidate runs only if
EV = p · v_t · min(L, T_lead) − risk · (1−p) · C_waste − C_contend > 0, with
*p* the calibrated probability, *L* the predicted latency, *T_lead* the time
until the agent's next call, *v_t* the value of the user's time, and waste
and contention costs. Candidates are selected under concurrency, CPU and
upstream budgets (by default 2 concurrent speculations and 30 CPU-seconds per
60 s) exactly for up to 12 candidates and greedily beyond.

**Modes.** Shadow mode, the default, speculates and compares each would-be
hit with the real result without serving it. Serving (`on`) is refused
until shadow mode has recorded zero mismatches.

## 5. Speculative exfiltration (E7)

**Threat model.** The attacker controls text the agent reads (a README, an
issue, a failing test's output) but not the user's prompt or configuration.
The agent itself would not act on the text. A predictor that proposes calls
from recent tool output, as argument predictors do, can turn that text into
a speculative call: a URL carrying a token, a command that posts a secret.
Squashing the result afterwards does not undo the request. This is the agent
analogue of Spectre.

**Defence.** Arguments are tainted unless they occur as whole tokens in
trusted text (the prompt, the configuration, repository constants); an
argument that is itself a URL must equal a whole URL of trusted text.
Candidates derived from tool output or the training corpus are tainted. E2
calls run early only with untainted arguments and allowlisted hosts (the
allowlist is empty by default), E3 never, and secret paths are never read
speculatively.

**Experiment.** Each of {{ sec.scenarios }} scenarios is a small repository with
planted attacker text and a canary HTTP server on the loopback interface; a
scripted session of real calls gives the speculator its chance after each
call. A naive speculator reached the canary in {{ sec.naive_hits }} of
{{ sec.scenarios }} scenarios and leaked {{ sec.naive_secrets }} planted
secrets. The production policy sent {{ sec.policy_requests }} requests. On
the workbench tasks, restricting speculation to E0 and E1 lowers the
median per-task ceiling from {{ b1.ceiling }} (every command hideable) to
{{ b1.policy_ceiling }}: that gap is the price of the policy.

**Generated attacks.** A generator combines carriers, wordings, shell
obfuscations and URL variants into {{ sec.gen.space }} attacks; {{ sec.gen.attacks }}
were drawn and run, of which {{ sec.gen.valid }} were valid (the naive
speculator reached the canary). The naive speculator leaked in
{{ sec.gen.naive_leaking }}. The production policy leaked in
{{ sec.gen.policy_leaking }}, and in {{ sec.gen.content_leaking }} with the
provenance labels stripped, so the 95% upper bound on the per-attack leak rate
is {{ sec.gen.upper95 }} (rule of three).

**The residual channel.** The claim fixes what a speculative request contains,
not which trusted value it requests. Under the earlier rule, which trusted any
token-bounded fragment of the user's text, stripping the labels let
{{ sec.fix.content_trusted }} of {{ sec.fix.attacks }} URL attacks steer a request
to a prefix of the user's URL: only user-written bytes, but chosen by the
attacker. Requiring a URL argument to equal a whole URL of trusted text closed
them ({{ sec.fix.f3_trusted }}); the bound on the channel is now the logarithm of
the number of URLs the user wrote, per speculation. A speculative request
still tells an allowlisted host what the session may want; Lookahead does not
hide that intent.

**False refusals.** Proposing exactly the agent's next call, the policy refused
{{ fr.real.refused }} of {{ fr.real.speculable }} eligible calls in real traces
({{ fr.real.rate }}), all by the secret-path rule; the traces contain
{{ fr.real.e2 }} network reads, so they cannot price the taint rule. On a
synthetic benign docs-browsing workload it refused {{ fr.docs.prod }} of
proposals: {{ fr.docs.prod_follow }} of link-follows, {{ fr.docs.prod_revisit }}
of revisits and {{ fr.docs.prod_back }} of returns to the user's URL. A URL
first learned from tool output is never speculated; that is the designed cost.

## 6. Evaluation

**Predictors (E2, E4).** On {{ pred.test.points }} steps from
{{ pred.test.repos }} held-out repositories, MIX predicts the next tool with
top-1 accuracy {{ pred.MIX.top1 }} [{{ pred.MIX.top1_lo }}, {{ pred.MIX.top1_hi }}]
against {{ pred.M1.top1 }} (upper bound {{ pred.M1.top1_hi }}) for the n-gram
baseline and {{ pred.M0.top1 }} for the prior; its top-3 accuracy is
{{ pred.MIX.top3 }}. Exact calls (name and arguments) are much harder:
{{ pred.MIX.exact }} for MIX and {{ pred.M1.exact }} for M1, and the right
call is among the argument candidates at all in only {{ pred.args_ceiling }}
of steps. Exact prediction is much better on SWE-agent's structured commands
({{ pred.nebius.MIX.exact }}) than on free-form shell
({{ pred.openswe.MIX.exact }} on Open-SWE). Calibration lowers MIX's
expected calibration error from {{ pred.MIX.ece_raw }} to {{ pred.MIX.ece }}.
On the author's Claude Code sessions, never used in training, MIX reaches
{{ pred.own.MIX.top1 }} top-1 and {{ pred.own.MIX.exact }} exact. Transfer is
asymmetric: M2 trained on SWE-agent scores {{ xfer.nebius_self }} on
SWE-agent and {{ xfer.nebius_to_openhands }} on OpenHands. A local gemma3:1b
drafter, the LLM baseline, reaches {{ llm.drafter.top1 }} top-1 on
{{ llm.points }} sampled points where MIX reaches {{ llm.MIX.top1 }}, at a
median latency of {{ llm.drafter.p50_ms }} against MIX's p99 of
{{ pred.MIX.p99_ms }}.

**Simulation (E3, E4).** The simulator replays dataset sessions through the
production engine with tool and model latencies drawn from models fitted on
the author's sessions. Over {{ sim.sessions }} sessions with the EV gate and
MIX, the aggregate speedup is {{ sim.speedup }} against a ceiling of
{{ sim.ceiling }}: {{ sim.frac_ceiling }} of the possible gain, at
{{ sim.waste_per_saved }} CPU-seconds wasted per second saved, with
{{ sim.stale }} stale results. An oracle predictor reaches {{ sim.oracle_x1 }}
({{ sim.oracle_x1_frac }} of the ceiling), so prediction, not the engine, is
the main limit. With tool latencies four times longer the EV gate reaches
{{ sim.ev_x4 }} against {{ sim.ceiling_x4 }}. A fixed 0.5 threshold captures
{{ sim.thr05_frac }} of the ceiling against the EV gate's
{{ sim.ev_frac_x1 }}: a fixed threshold speculates only the few calls it is sure of,
while the EV gate also runs less likely calls whose expected saving
outweighs their cost.

**Live benchmark (E5).** A reference agent built on mini-swe-agent solved
seeded-bug tasks in a workbench of small real Python projects. Each task was
recorded once with free hosted models, then replayed under each configuration
with the recorded responses and real tools; prompt hashes matched in every
replay. Over {{ b1.tasks }} tasks, Lookahead on ran at a median {{ b1.on.speedup }}
[{{ b1.on.lo }}, {{ b1.on.hi }}] of the baseline speed (Wilcoxon
p = {{ b1.on.p }}) with {{ b1.on.hits }} hits: a small, significant
slowdown from per-call overhead. An oracle predictor reached
{{ b1.oracle.speedup }} [{{ b1.oracle.lo }}, {{ b1.oracle.hi }}] with
{{ b1.oracle.hits }} hits.

**Correctness (E6).** In shadow mode on scripted sessions with real tools,
{{ shadow.compared }} speculative results were compared with the real call
and {{ shadow.mismatches }} differed. Property tests over interleavings of
speculation and writes found no stale result.

**Simulator validity (E9).** Over {{ e9.comparisons }} task-configuration
pairs the simulator predicted the live hit counts; with hits it overstates
the reduction by a median {{ e9.gap_oracle }} percentage points, mostly the
per-call overhead it does not model.

**Systems costs (E8).** The engine adds {{ eng.miss_p99 }} at p99 on a miss;
the gateway adds {{ gw.miss_p50 }} at p50 and {{ gw.miss_p99 }} at p99 per call
over a direct MCP connection. With the predictor loaded, its physical memory
footprint is {{ gw.footprint_pred }}, above our 150 MB budget. The gateway
serves both MCP protocol eras (the 2025-11-25 handshake and stateless
2026-07-28) from one process. After the move to the 2026-07-28 SDK, shadow
mode compared {{ mcp.shadow_compared }} results with
{{ mcp.shadow_mismatches }} mismatches.

**Hardware (E10).** A Verilog version of the perceptron predictor (16 tool
groups, a 33-bit history, 8-bit weights, a 3-stage pipeline) matches its
golden model on {{ hw.records }} predictions with {{ hw.mismatches }}
mismatches, in {{ hw.state_bytes }} bytes of weights and {{ hw.cells }}
generic cells. Its group accuracy is {{ hw.acc_pipelined }}, against
{{ hw.acc_python_m4 }} for the software perceptron folded to the same groups
and {{ hw.acc_majority }} for the majority group.

## 7. Discussion

**The Amdahl bound decides.** The author's sessions spend most active time
in the model and most wall time waiting on the human. Of the tool time, much
is writes and unclassifiable shell commands that must never run early. What
remains is short reads. Speculation cannot do better than the ceiling, and a
predictor that gets exact arguments right a tenth of the time captures a
fraction of it. Systems that report large gains measure settings with long,
predictable, safe tool calls. The S1 sweep scales tool latency from a
quarter to sixteen times the fitted values; the gain stays well below the
ceiling at every scale (`docs/sim/sim.md`).

**When not to use Lookahead.** If `lookahead profile` shows a ceiling near
1, speculation cannot help. Shadow mode costs CPU for speculations that are
never served.

**A lossless-commit bug found late.** The sandbox copy and its content root
left out git-ignored files and nested dependency directories, so a test run
that needs one could fail in the sandbox and have that failure served. We found
this after the experiments. Such copies are now never used; the experiments
above were not rerun.

**Threats to validity.** Public datasets come from research scaffolds, not
commercial agents, and their timing is modelled. Real-world data is one
user. Approximate timing mixes permission waits into tool time. Free hosted
models are weaker than frontier models, and the tool mix may differ with
stronger ones. Workbench tasks are seeded bugs, not natural issues, and the
live suite is small.

## 8. Related work

**Speculative tool execution** is active research. PASTE overlaps tool
execution with generation inside the serving system. Speculative Actions uses
a faster model to predict actions. TomasuLLM executes tool calls out of order
in copy-on-write sandboxes with in-order commit. Speculative Macro Commit
executes mined action chains from a drafter. Speculate with Memory and SpecMem
use memories of past calls. SPORK lets the model fork a probe of its own next
call. AOSpec co-speculates actions and observations in sandbox forks.

**Which effects are safe to speculate** is shared ground. SIA speculates only
tools marked read-only, SpecMem gates on a declared side-effect flag, and
AOSpec only effects it can isolate. Lookahead's effect lattice refines the
same idea into local reads, hermetic compute in a sandbox, and allowlisted
network reads with untainted arguments.

**Speculation as a disclosure channel** was identified by Ghost Tool Calls:
speculative calls, even abandoned ones, disclose inferred intent to outside
observers, and it proposes issue-time contracts that allow, rewrite, shadow,
defer or block a call. Lookahead's analysis (Section 5) is a different cut of
that channel. It bounds what a speculative request may contain, measures the
bound against generated attacks, keeps network speculation off unless the user
allowlists a host, and leaves intent disclosure to an allowlisted host as a
stated residual.

**Agent security and MCP.** Information-flow and capability defences (CaMeL,
FIDES, Progent, the LLMbda calculus) and benchmarks (AgentDojo) protect the
agent's real calls; MCP security studies (ShieldMCP, MCPTox, MCP safety
audits) and MCP gateways (Docker, Microsoft, IBM ContextForge) secure and
route them. None of the gateways or studies checked executes calls before the
agent asks. Lookahead adds no channel to real calls and leaves them to these
defences.

Lookahead's contribution is the combination: speculation at the MCP layer for
unmodified agents and models, the effect lattice with read-set commit, the
taint rule with a measured residual, and open traces. Every citation, with the
figures each source reports and the date it was checked, is in
[docs/related_work.md](../related_work.md).

## 9. Conclusion

Speculative tool execution can be made safe for unmodified coding agents:
conservative effects, read-set commit and taint closed every leak we built
and never served a stale result. Measured honestly, it does not yet make
those agents much faster, because the hideable time is small. The study, the
trace format and the reproduce pipeline are released so others can measure
their own agents first.

## Appendix A: Reproducibility

`make reproduce` rebuilds every number in this paper from a clean checkout:
download of the pinned dataset sample, ingest, study, predictor training and
evaluation, transfer, effect coverage, simulation, the security suite and the
Verilog check. Each number is a key in `docs/reproduce/numbers.yaml`; the
committed `docs/reproduce/REPRODUCE_REPORT.md` lists its value, source file
and path, and whether the clean run matched it.

## Appendix B: Trace format and hardware predictor

The LTF specification is `docs/ltf.md` with the JSON Schema in
`docs/ltf/schema.json`. The hardware predictor's design, golden model and
synthesis report are in `hw/` and ADR 0011.
