# ADR 0009: Record-and-replay benchmarking

- Status: accepted
- Date: 2026-12-08
- PRD: Sections 13.3, 13.5; experiments E5, E9

## Context

Live benchmarks compare Lookahead off against Lookahead on, for the same
agent on the same task. Free LLM tiers are slow, rate-limited and
non-deterministic. Two live runs of one task diverge after a few steps,
whatever Lookahead does, and each run spends daily quota.

## Options

1. **Live runs per configuration.** This is realistic, but the differences
   are dominated by LLM noise, and the cost grows with configurations ×
   repetitions.
2. **Simulation only.** This is cheap, but it needs latency models, and it
   is what the live runs are meant to validate.
3. **Record once, replay per configuration.** The baseline run makes the
   real calls. Every configuration then replays the recorded responses
   with their recorded latencies, while the tools run for real.

## Decision

Option 3.

- **Recording.** One baseline run with speculation off. It saves, per
  step, the request hash, the response, the latency, the usage, and the
  provider and model. It stores hashes, never prompts.
- **Replay.** The recorded response is served after waiting the recorded
  latency, on the real clock. Tools execute for real, through the engine
  in the configuration under test.
- **Guard.** Each replayed request's hash must equal the recorded one;
  otherwise `ReplayMismatch` stops the run. If speculation is lossless,
  the agent sees exactly the observations it saw when recording, so it
  sends exactly the same prompts.
- **One model per baseline.** If the fallback chain switches model
  mid-task, the recording is discarded (`ModelSwitched`).

**Deterministic observations.** For the guard to hold even with
speculation off, two runs of the same command on the same files must print
the same bytes. Some things they print never match:
- test durations;
- random seeds;
- sandbox paths;
- `ls -l` modification times.

The agent masks these before they enter the prompt
(`agent.prompts.normalise_output`). This is a change to mini-swe-agent's
observation template, recorded in `agent/NOTICE.md`. Test runs also leave
no caches in the repo (`PYTEST_ADDOPTS=-p no:cacheprovider`,
`PYTHONDONTWRITEBYTECODE=1`, in every configuration). A result served
from the sandbox then leaves the repo exactly as a real run would, and a
later `ls -la` does not differ (ADR 0023).

## Consequences

- Differences between configurations come only from tool execution and
  Lookahead. Each task costs one baseline's worth of API quota.
- Any non-lossless behaviour shows up as a loud failure, not as a
  quietly different trajectory. The toy-repo test shows the guard firing
  when the world differs.
- Replay measures the agent the model was in the recording. It cannot show
  whether faster tools would change the model's behaviour, and they should
  not.
- Masking the volatile fields changes what the agent sees, slightly, in
  every configuration alike. It is part of the reference agent, not of
  Lookahead.
