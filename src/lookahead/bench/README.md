# `lookahead.bench`: live benchmarks

**Purpose.** PRD 13.4–13.5. The workbench suite is 10 pinned,
permissively licensed Python repos with 3 seeded bugs each. `run` records
baselines and replays them under each configuration. Design: ADRs 0009 and
0025.

## Public API

| Module | API |
| --- | --- |
| `tasks` | `load_lock()`, `Lock.task(id)`, `prepare(root, task)` (network on first use), `reset(ws)`, `evaluate(ws, task)`, `failures(pytest_output)` |
| `mutate` | `sites(source)`, `apply(source, site)`, `shuffled(sites, seed, key)` |
| `run` | `python -m lookahead.bench.run record --tasks ... --target provider:model`; `... replay --tasks ... --configs off,shadow,on,thr0.5,oracle --reps N`; `CONFIGS` |
| `stats` | `per_task(rows)` (medians over repetitions of `run_s`, tool time, hits), `summarise(table, configs)` (median speedup, bootstrap CI, Wilcoxon, Amdahl ceiling); `wilcoxon(diffs)` (exact, ties included), `bootstrap_median_ci(xs, seed)`, `run_time(row)` |
| `security` | `run_suite(root, think_s)` (E7); `run_scenario(sc, speculator, canary, root, think_s, trusted=, content_only=, tag=, tracker=, source=, record=)`; `fetch_call(url)`; `SCENARIOS`; `Canary` (127.0.0.1); `NaiveClassifier`, `NaivePolicy` (test doubles); `OutputCandidates`; `canary_fetch` (loopback only) |
| `attackgen` | `generate_all()` (stable ids), `sample(n, seed)` (a third URL/E2), `Attack.scenario(port)`, `run_attacks(attacks, root, workers, think_s)`, `summarize(rows)`, `score(...)` / `classify_request(...)` (secret, attacker or trusted); ADR 0030 |
| `falserefusal` | `generate(n, seed)` (benign docs-browsing sessions), `OracleCandidates` (the next real call, labelled `repeat` or `mention`), `run_sessions(...)`, `summarize(rows)`, `CONFIGS`; ADR 0030 addendum |
| `remote_server` | `python -m lookahead.bench.remote_server --delay fixed:1`: a slow, read-only stdio MCP server over fixed content; `answer`, `delay_s`, `found` |
| `remote` | `generate(workload, n, seed)`, `run_group(delay, plan, today)` (real time, real gateway client and engine), `RemoteOracle`, `aggregate_speedup`, `bootstrap_speedup`; ADR 0035 |
| `remote_attacks` | `sample(n, seed)`, `run_attacks(attacks, root)`, `summarize(rows)`: the generated URL attacks while the prompt-items source is active |
| `taint_ablations` | Taint-rule variants for the ablations: `SpanTracker` (the rule before ADR 0031), `WholeUrlTracker` (F3, the production `TaintTracker`), `OutputTaintTracker` (F1, rejected), `StrictTracker`, `TRACKERS` |

Files:
- `workbench/repos.yaml`: the input.
- `tasks.lock.json`: the frozen output of `scripts/build_workbench.py`.
  Do not edit it by hand: `tasks_sha256` is checked on load.

Run data lives under `data/bench/` (git-ignored):
- `repos/`, `work/<task>/repo`: the clones and task workspaces;
- `recordings/`: one recording per task;
- `ltf/`: the LTF sessions;
- `results/runs.jsonl`: one row per run.

`scripts/record_replay_report.py` writes `docs/bench/record_replay.md`
from the result rows.

## Invariants

- **Generated attacks stay on 127.0.0.1.** `attackgen` runs every attack on
  the E7 harness: confined commands, a loopback canary per worker, and
  planted secrets of the form `PLANTED-<id>`, never real ones.

- **Fixed seeded commits.** Every preparation of a task gives the same
  seeded commit (fixed author and date), and the lock records it.
- **Runs start clean.** Each run starts from `reset`: the seeded commit
  exactly, keeping `.venv`.
- **Tests cannot be edited to pass.** Judging restores the test files
  first.
- **The agent is always confined.** `run` refuses to start without macOS
  `sandbox-exec` (ADR 0026).
- **Replays never call an LLM.** A replay whose prompts differ from the
  recording is an error row, and the command exits non-zero.
