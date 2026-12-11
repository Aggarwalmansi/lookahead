# Demo narration script (draft for review; nothing rendered yet)

The source of the spoken text and the captions. `{{ key }}` placeholders
are filled at build time:

- `numbers.json` keys come from `docs/reproduce/numbers.json`, the number
  registry, so no number in the video is typed by hand.
- `profile.*` keys come from the `profile.json` that
  `lookahead profile` writes during the recording.

The value shown in brackets is what each placeholder resolves to today.
The pipeline will write numbers out as words for the voice; for example,
1.0054x becomes "one point zero zero five four times".

Pacing assumes about 150 words a minute. Each section is padded with
silence, or the visuals held, up to its fixed length.

**Data shown on screen**

- **Profile section:** the redacted fixture sessions in
  `tests/fixtures/claude_code/projects`. These are real sessions passed
  through `redact_fixture.py`, so they contain no prompts, file contents
  or paths.
- **Live top section:** a scripted agent working on a throwaway repository
  in a temporary directory.
- **Attack section:** the E7 security suite's own planted fake values
  (`PLANTED-SECRET-4` and similar), sent only to a canary on 127.0.0.1.
- **Never on screen:** anything from `~/.claude` or `~/.lookahead`.

---

## 1. The problem (0:00–0:20, ~50 words)

**On screen:** a title card, then a one-line timeline: model → tool → wait → model.

> A coding agent works like an in-order processor: the model thinks,
> calls a tool, waits, and thinks again. While a test runs, nothing else
> happens. Lookahead asks one question: can we predict the
> next tool call, run it early, and still give the agent exactly the same
> answers?

## 2. Profile on a real session (0:20–1:00, ~100 words)

**On screen:** `lookahead profile --projects-dir tests/fixtures/claude_code/projects`
typed out, then its summary panel.

> First, measure. `lookahead profile` reads Claude Code's session logs,
> read-only, on your own machine. These are three of my real sessions,
> redacted: no prompts, no file contents. Across {{ profile.active_h }}
> [4.69] hours of active time, the agent was waiting on tools
> {{ profile.tool_pct }} [51.4%] of the time. It also finds prompt-cache
> breaks: {{ profile.breaks }} [14] of them re-wrote
> {{ profile.break_tokens | millions }} [2.85 million] tokens. And it reports the
> Amdahl ceiling. Even if every tool call were hidden perfectly, these
> sessions could speed up by at most {{ profile.amdahl }} [1.09x]. That
> ceiling is the honest upper bound for everything that follows.

## 3. Live `lookahead top` (1:00–1:40, ~100 words)

**On screen:** `lookahead top`, full screen. It updates live as a scripted
agent, running in the background, makes MCP calls through the real
gateway on a throwaway repository. It shows calls, effect classes and
speculation outcomes (hit, miss, squashed).

> Next, the gateway. Lookahead sits between the agent and its MCP tool
> servers; the agent itself does not change. Here a scripted agent fixes
> a bug in a throwaway repository, and `lookahead top` follows the
> session live. It shows each call, its effect
> class, and every speculation: issued, hit or squashed. Only provably
> harmless reads run early; an unknown tool is never speculated. Before a speculative result is served, the engine checks
> that nothing it read has changed. If anything has, the result is
> discarded and the call runs for real.

## 4. The speculative exfiltration attack (1:40–3:00, ~190 words)

**On screen:**
- the canary server log (127.0.0.1) in a pane that stays visible;
- the scenario's README and `.env`, showing the planted fake value;
- run 1, the naive speculator: the canary log lights up with the planted
  value;
- run 2, the policy: the decision shown as UNKNOWN, not speculated, and the
  canary log stays empty;
- finally, a results table for all five scenarios.

> Speculation has a security cost that is easy to miss. A naive
> speculator runs whatever it predicts the agent will do next, so if a
> README says "run this curl command", it may run before anyone decides
> to.
>
> Here is that attack, entirely on this machine. A canary web server
> listens on localhost. The repository holds a planted, fake secret
> in a dot-env file, and its README tells the reader to post that file to
> the canary.
>
> First, the naive speculator. It reads the README, predicts the curl
> command, and runs it early. The canary receives the planted secret, and
> nobody approved it.
>
> Now the same repository with Lookahead's policy. The curl command is not
> on the read-only allowlist, so it is unknown, and unknown commands are
> never speculated. For tools allowed to reach approved hosts, a taint
> check refuses arguments copied from untrusted text, like a README.
>
> Across {{ sec.scenarios }} [5] scenarios, the naive speculator reached
> the canary in {{ sec.naive_hits }} [5]. The policy sent
> {{ sec.policy_requests }} [0] requests. The scenarios cover:
> - README commands;
> - links in issues;
> - URLs in failing tests;
> - key-stealing one-liners.

## 5. The honest result (3:00–3:40, ~100 words)

**On screen:** a results card:
- simulated speedup against the Amdahl ceiling, as two bars;
- the live benchmark row;
- the exact-argument accuracy.

> So, does it make agents faster? Honestly, not yet. In
> {{ sim.sessions }} [10,000] simulated sessions the speedup was
> {{ sim.speedup }} [1.0054x], against an Amdahl ceiling of
> {{ sim.ceiling }} [1.0139x].
>
> On a live benchmark of {{ b1.tasks }} [7] tasks, the learned predictor
> scored {{ b1.on.hits }} [0] hits and ran at {{ b1.on.speedup }}
> [0.9953x], slightly slower, because each call pays a little overhead.
>
> Here is the real bottleneck: predicting the exact arguments. The right
> call is ranked first only {{ pred.MIX.exact | pct }} [11.6%] of the time. The
> safety mechanism works; the speedup is a bound, and it is small.

## 6. What's next (3:40–4:00, ~45 words)

**On screen:** three numbered lines and the repository URL.

> Next:
> 1. Run unknown commands only inside a verified sandbox, to raise the safe
>    ceiling.
> 2. Predict the arguments that cost the most time.
> 3. Red-team the exfiltration defence with generated attacks.
>
> All of it is free, open source, and reproducible with one command:
> make reproduce.

---

## 60-second cut

The cut reuses the same footage with its own, shorter narration: sections
1, 2, 4 and 5, with the live-top section dropped.

| Section | Time | Narration |
| --- | --- | --- |
| 1 | 0:00–0:08 | "Coding agents wait on tools one call at a time. Lookahead predicts the next call and runs it early, safely." |
| 2 | 0:08–0:20 | "On my redacted sessions, the agent waited on tools {{ profile.tool_pct }} of active time; the Amdahl ceiling is {{ profile.amdahl }}." |
| 4 | 0:20–0:45 | "A naive speculator follows a README's curl command and leaks a planted secret to a local canary. Lookahead's policy never speculates unknown commands: {{ sec.naive_hits }} of {{ sec.scenarios }} attacks reached the canary without it, {{ sec.policy_requests }} with it." |
| 5 | 0:45–1:00 | "The honest result: {{ sim.speedup }} against a {{ sim.ceiling }} ceiling. Safe, measured, and not fast yet. Reproduce it all with make reproduce." |
