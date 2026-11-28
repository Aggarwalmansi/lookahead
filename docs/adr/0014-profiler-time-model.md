# 0014. Profiler time model: priority sweep, active-time Amdahl, inline SVG

- Status: accepted
- Date: 2026-11-29

## Context

PRD 6.1 asks for `T_wall = T_llm + T_tool_stall + T_human + T_overhead` as
disjoint intervals, 6.2 for a critical path and an Amdahl ceiling, 6.4 for a
user report, and 14.3 for a self-contained HTML file with matplotlib SVG.
Running the first version on the owner's real logs showed two problems the
PRD does not cover:

- Claude Code sessions stay open for days. 95% of 122.9 h of wall time was
  waiting for the user, so a ceiling computed over wall time was 1.00x for
  everyone and said nothing.
- `AskUserQuestion` (and `ExitPlanMode`) are tools whose "execution" is the
  user answering; one call lasted 7,098 s and was counted as tool stall.

## Options

1. Overlap rules. (a) Sum each class independently. This double-counts and
   breaks the invariant. (b) Pick one owner per elementary segment by a
   fixed priority. This is disjoint by construction and O(n log n) with a
   sweep line.
2. Amdahl denominator. (a) Wall time, the literal PRD reading. (b) Active
   time = wall − waiting on you. (c) Critical-path length.
3. Charts. (a) matplotlib SVG, as the PRD says. This pulls in numpy and
   Pillow; Pillow's MIT-CMU licence is not on the Section 0 list, and the
   imports cost roughly a second of the 60 s first-run budget. (b) A few
   hand-written SVG primitives, with no dependency.

## Decision

- Priority sweep: **LLM > tool > permission wait > waiting for a prompt >
  overhead.** A model request in flight is never stall. Parallel tools count
  once. A permission wait counts only while nothing executes. Waiting for a
  prompt runs from the end of the last activity to each `user_prompt`, plus
  the idle tail after a final `end_turn`. The window is widened to cover hook
  events outside the log's span. A property test checks the sweep against an
  independent set-difference-of-unions reference.
- `HUMAN_TOOLS = {AskUserQuestion, ExitPlanMode}`: their intervals are
  waiting on you, and they are never hideable.
- Hideable time per step = min(the critical path through the step's tool
  batches, the step's LLM time), capped per session by measured tool stall.
  **f = hideable / active time.** With f ≤ min(LLM, stall) / active, the
  ceiling is at most 2x under this model. That is the honest bound for "run
  the next tool while the model is thinking".
- Inline SVG built by `ui/svg.py`; jinja2 (BSD-3) for the template with
  autoescape. The report has no `<script>`, `<link>` or external URL, and a
  test enforces this.
- The time totals in the report exclude subagent sessions (their time is
  inside the parent's tool call), while token totals include them.
- USD spend is shown as "not priced" until `pricing.yaml` is verified
  (day 5); the report states the pricing version it used.

## Consequences

- The ceiling is comparable across users with different idle habits. The
  report still shows wall-time shares, so the idle time stays visible.
- Approximate (log-timed) sessions still contain permission-prompt waits
  inside tool time (PRD 5.1 bias); the methodology section says so, and
  `lookahead hooks install` is the suggested next step.
- Any other tool that blocks on a person must be added to `HUMAN_TOOLS`,
  or it inflates tool stall.
- Charts are deliberately simple (100% bars, a step CDF). The study figures
  (day 5) may still use matplotlib as a dev-only dependency if needed.
