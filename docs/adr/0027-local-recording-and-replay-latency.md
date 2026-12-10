# 0027. Recording budget for E5/E9, and replay latency from a cloud fit

- Status: accepted
- Date: 2026-12-09

## Context

E5 and E9 (PRD 13.5, 12.5) need about 20–30 recorded workbench tasks.
On day 12 the free hosted tiers allowed about one recording per day
(CORRECTIONS 50, 56):
- Groq has 200K tokens per day per model and 8K tokens per minute;
- Gemini allows 20 requests per day per model;
- OpenRouter allows 50 requests per day.

The build machine is an 8 GB M3 that the owner uses for other work at the
same time. The owner asked that recording neither load nor heat it.

Replays wait each call's recorded LLM latency (PRD 13.3). Recordings come
from different models (fast hosted ones, or a slow local CPU model).
Recorded latencies would then make tasks incomparable, and a local CPU
model's minutes per step would make the 450-replay protocol last days.

## Options

1. **A 7B local model.** It uses about 5 GB of the 8 GB and the GPU at full
   load. The owner ruled it out.
2. **A 1.5B local model, throttled** (`qwen2.5-coder:1.5b`, Apache-2.0;
   2 CPU threads, no GPU). It is light (1.8 GB). **Tried on day 13, and it
   failed:**
   - it answered with about ten fenced actions at once, so 3 of the first
     4 tasks ended on format errors with no command run;
   - with replies cut to their first action (ADR 0023), it went on to
     invent command output and to imitate the format-error message;
     click-1 ran one real command in 4 steps.

   A model this small cannot run the agent loop.
3. **Free hosted tiers, queued as budget allows**
   (`scripts/record_queue.py`). Each task uses one model. A target is
   tried only when its rolling 24 h window leaves room for a whole run,
   and a failed run is retried later on another target. This puts no load
   on the machine, but gives fewer tasks than 30 in one night.
4. **Replay latency:** the recorded latency, or a profile computed from the
   call's token counts.

## Decision

- **Recording: option 3.** The task order is fixed in advance, smallest
  suites first. Targets are Groq `gpt-oss-120b` and `qwen3.8-27b`,
  OpenRouter Nemotron 3 Ultra (`:free`) and Gemini Flash models. New
  recordings use a step limit of 17, so a 20-request-per-day model can
  finish a run. The tasks recorded by the morning deadline are the E5/E9
  sample. Its size is reported, and nothing is added after results are
  seen.
- **Replay latency: a token profile, the same for every task and
  configuration.** `scripts/fit_replay_latency.py` fits
  `a + b · input_tokens + c · output_tokens` on the 33 Groq calls recorded
  on day 12: 0.369 s + 21.6 µs per input token + 2.20 ms per output token,
  with a mean absolute residual of 0.10 s. The fit is stored in
  `src/lookahead/bench/replay_latency.json` with the inputs' sha256s. It is
  applied with `bench.run replay --latency <profile>`. The default stays
  `recorded`, as on day 12.
- The local-model attempt is kept for the record. Its Modelfile is
  `scripts/ollama/lookahead-coder-1.5b.Modelfile`, and its data went to
  `data/bench-local`, which is not used.

## Consequences

- **Fair comparison.** Every configuration of a task waits the same LLM
  latencies, so paired comparisons are unaffected. The prompt-hash guard
  still checks every step.
- **Short LLM windows.** The windows are those of a very fast hosted
  model, mostly under 1 s. This is the hard case for speculation, and the
  Amdahl ceiling is reported next to every speedup. Slower models (the
  day-11 latency models put Claude steps near 10 s) leave more room. This
  is a stated threat to validity.
- **Mixed models.** The sample mixes several models across tasks, each
  task with one model. Agent behaviour, and so the tool mix, differs by
  model (PRD 17.3).
- **Sample size.** The sample is smaller than the 30-task suite. E9 may not
  reach PRD 12.5's 20 tasks, and the reports state n.
