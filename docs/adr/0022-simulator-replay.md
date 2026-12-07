# ADR 0022: Simulator replay: the trace as the agent, the production engine, path hashes as files

- Status: accepted
- Date: 2026-12-07
- PRD: Sections 12.1, 12.3, 12.4; experiments E3, E4, E6

## Context

The simulator must replay thousands of recorded sessions through the
production engine. The traces carry little:
- canonical tools, argument signatures and path hashes;
- for shell calls, the command text;
- no file contents;
- for the datasets, no timing at all.

The engine needs a file system for coherence, concrete calls for its read
and write sets, and a predictor that sees only the past.

## Options

**File state.**
1. Ignore coherence in simulation.
2. A synthetic file system, one file per path hash, with writes from the
   recorded write calls.

**Calls.**
1. Map every call to a generic "speculable read".
2. Classify each call with the day-8 effect model, then map it to the
   engine call with the same read-set.

**Predictor state across sessions.** Online (state carried in each
worker), or off.

## Decision

**File state: option 2.** `MemoryFileSystem`, one file per path hash, with
10 ms mtimes:
- a recorded `edit_file` / `write_file` writes its file;
- an unknown write writes a sentinel file, so every tree and content
  stamp changes.

**Calls: option 2.** Each call gets a kind (`file`, `tree`, `test`,
`write`, `net`, `inert`, `unknown`; see `sim/trace.py`):
- shell commands go through `classify_shell`;
- each kind maps to the engine call with that read-set or effect;
- the call's identity is the predictor's `sig`, so a speculation hits
  exactly when the offline evaluation's "exact call" would.

**Concretising a candidate.** A predicted call is runnable only as the live
gateway's adapter allows: its `sig` was already seen in the session, or it
is a `read_file` of a path hash already seen in an argument or output.

**Results** are `sig` plus the version of what the call reads. A served
result is checked against the true result at the moment of the call, and
a mismatch is a **stale hit**.

**Durations:**
- recorded execution times where the trace has them;
- otherwise draws from the ADR 0021 latency models, once per call per
  seed, so every configuration sees the same draws;
- a speculative call takes the duration of the matching later call, if
  there is one.

**The analytic baseline.** Steps run one after another: each step is its
LLM time plus its longest call (a step's calls run in parallel). The
no-speculation replay must reproduce it exactly, and a test checks this.

**The Amdahl ceiling.** Per step, `min(longest speculable call, that
step's LLM time)` can be hidden, as in profile ADR 0014.

**Predictors run with online learning off.** That makes results
independent of how sessions are split across workers.

**Coherence ablation.** `coherence="none"` turns off both the commit
snoop and the fences, so stale hits become possible. A test shows that
they then occur.

**New engine options:**
- `gate` = `ev` | `top1` | `thr:p` (PRD 12.3 gate sweep);
- only E4, E5 and UNKNOWN fence: an E3 network read changes nothing
  local, and fencing on it was a bug.

## Consequences

- **E1 is pessimistic.** The kind mapping is the day-8 classifier, so
  shell-heavy datasets have few speculable calls (`docs/effects/coverage.md`),
  and the sentinel file means every unknown write invalidates every E1
  result.
- **Absolute speedups are provisional.** Every duration in a dataset
  session is drawn from models fitted on the owner's approximate timing.
  The day-13 validation against live runs (E9) decides how far to trust
  them.
- **Not yet swept** (follow-up, same machinery): cache policy and the
  watcher-only coherence row. Watcher-only needs modelled watcher lag,
  which datasets cannot supply.
