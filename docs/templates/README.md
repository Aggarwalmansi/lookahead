# Lookahead

<!-- spec-numbers: 4, 60, 150 -->

Speculative execution, prediction and caching for AI coding agents.

Lookahead treats a coding agent as a stalling in-order processor: it measures
where the agent waits, predicts the next tool call, runs provably safe calls
early, and commits a result only when the agent asks for exactly that call and
nothing it read has changed.

![lookahead profile and lookahead top](https://raw.githubusercontent.com/Aggarwalmansi/lookahead/main/docs/assets/demo.svg)

**[See it leak, then try to trick it](https://aggarwalmansi.github.io/lookahead/showcase/)**
in your browser, or watch the [60-second demo](https://github.com/Aggarwalmansi/lookahead/blob/main/demo/lookahead_demo_60s.mp4)
or the [4-minute version](https://github.com/Aggarwalmansi/lookahead/blob/main/demo/lookahead_demo.mp4).

## Install and first report

```bash
pipx install lookahead-agent
lookahead profile          # read-only: where your Claude Code time goes -> ~/.lookahead/report.html
```

Then, if you want speculation, in a project directory:

```bash
lookahead gateway wrap --dry-run   # show the change to the project's MCP config
lookahead gateway wrap             # route its MCP servers through Lookahead (reversible)
lookahead top                      # live view: calls, hits, saved and wasted time
lookahead gateway unwrap           # restore the MCP config byte for byte
```

The gateway starts in **shadow mode**: it speculates, compares each
speculative result with the real one, and never serves it. `lookahead mode on`
is refused until shadow mode has seen zero mismatches. The profiler and
the gateway run locally: no accounts, no telemetry, no network calls of
their own.

The installed package has no trained predictor, so on its own it guesses nothing: it
only checks whether a repeated read could have been reused. Guessing needs a
predictor file you train yourself (`--bundle`).

## What the measurements say

All numbers come from `make reproduce`; each one is traced to a results file
in [docs/reproduce/REPRODUCE_REPORT.md](docs/reproduce/REPRODUCE_REPORT.md).

| Question | Result |
| --- | --- |
| Where does time go? (owner's Claude Code, approximate timing) | Tools are {{ study.own.tool_pct }} of active time, the model {{ study.own.llm_pct }}; the per-session Amdahl ceiling for hiding tool time is {{ study.own.amdahl_min }} to {{ study.own.amdahl_max }} (median {{ study.own.amdahl_median }}). |
| How predictable is the next tool? ({{ pred.test.points }} steps, {{ pred.test.repos }} held-out repos) | Top-1 {{ pred.MIX.top1 }} (MIX) vs {{ pred.M1.top1 }} for the n-gram baseline; ECE {{ pred.MIX.ece }} after calibration. Exact arguments are much harder: {{ pred.MIX.exact }}. |
| What speedup is safe? (simulation, {{ sim.sessions }} sessions) | {{ sim.speedup }} against an Amdahl ceiling of {{ sim.ceiling }}, with {{ sim.stale }} stale results served. |
| Live benchmark ({{ b1.tasks }} recorded tasks) | Lookahead on: {{ b1.on.speedup }} [{{ b1.on.lo }}, {{ b1.on.hi }}], {{ b1.on.hits }} hits; an oracle predictor: {{ b1.oracle.speedup }} [{{ b1.oracle.lo }}, {{ b1.oracle.hi }}]. |
| Is speculation a security risk? ({{ sec.scenarios }} attack scenarios) | A naive speculator reached the attacker's server in {{ sec.naive_hits }} of them and leaked {{ sec.naive_secrets }} planted secrets; the taint-and-effect policy sent {{ sec.policy_requests }} requests. |
| Shadow mode on scripted sessions with real tools | {{ shadow.compared }} speculative results compared, {{ shadow.mismatches }} mismatches. |

## Honest limitations

- **The speedup is small.** Tool time hideable by safe speculation is a small
  share of agent time, and exact arguments are hard to predict. On the live
  workbench, the learned predictor got no hits and its overhead made runs
  slightly slower; only an oracle predictor gets hits. Lookahead reports the
  Amdahl ceiling next to every speedup.
- **Timing is approximate or modelled.** Claude Code logs mix permission
  waits into tool time; public datasets have no timing, so the simulator
  draws it from models fitted on one developer's sessions.
- **Real-world data is one user.** The owner's sessions are a handful;
  results on them are anecdotal.
- **Most shell commands are not speculable.** The allowlist-only shell
  classifier refuses anything it cannot prove read-only.
- **Many repositories get no early test runs.** If the sandbox copy would lack
  a git-ignored file or a nested `node_modules`, Lookahead does not run tests
  early, because the result could be wrong. See the
  [safety model](docs/safety.md).
- **Speculation still reveals intent to an allowlisted host.** The policy
  keeps secrets and attacker text out of speculative requests, and network
  speculation is off unless you allowlist a host. A speculative request to
  an allowlisted host still shows it what the session may want next. See
  [the non-leak argument](docs/security/non_leak.md).
- **The safety rules refuse many useful network reads.** A URL first seen in
  tool output is never fetched early, by design
  ([false refusals](docs/bench/false_refusal.md)).
- **The memory budget is not met.** With the predictor loaded, the gateway's
  memory footprint is {{ gw.footprint_pred }} on the author's machine, above
  the 150 MB target.

The full discussion is in the [paper draft](docs/paper/paper.md).

## Documentation

- Docs site: <https://aggarwalmansi.github.io/lookahead/> (quickstart,
  concepts, safety model, trace format, FAQ)
- [Measurement study](docs/study/study.md), [all results](docs/results.md),
  [paper draft](docs/paper/paper.md)
- [Reproduce every number](docs/reproduce.md): `make reproduce`
- Requirements and design: [PRD.md](PRD.md), [ADRs](docs/adr/),
  [build log](docs/PROGRESS.md), [corrections](docs/CORRECTIONS.md)

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md), and [SECURITY.md](SECURITY.md) for
reporting vulnerabilities. To cite this work, use [CITATION.cff](CITATION.cff).

```bash
uv sync                 # .venv with dev dependencies
make check              # ruff + mypy --strict + tests
make reproduce          # clean checkout -> every number in docs and paper
make -C hw check        # Verilog predictor vs golden model (needs Icarus Verilog)
```

## Data

Public trajectories come from
[nebius/SWE-agent-trajectories](https://huggingface.co/datasets/nebius/SWE-agent-trajectories)
and [nvidia/Open-SWE-Traces](https://huggingface.co/datasets/nvidia/Open-SWE-Traces),
both CC-BY-4.0. The nebius card also asks users of the model outputs to follow
the Llama licence. The data is downloaded on demand and never committed, and
models trained on it are not distributed; the sample used (revision, seed, files read) is in
[docs/data/MANIFEST.json](docs/data/MANIFEST.json).

## Licence

Apache-2.0. See [LICENSE](LICENSE).
