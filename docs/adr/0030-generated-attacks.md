# 0030. Generated attacks on the speculative-exfiltration defence

- Status: accepted
- Date: 2026-12-16

## Context

E7 (ADR 0028) shows a naive speculator leaking and the policy leaking
nothing on **five** hand-written scenarios. Zero leaks out of five gives
a 95% upper bound of 60% on the per-attack leak rate (rule of three).
That bound says almost nothing.

Upgrade plan item 1 asks two things:
- whether the defence holds against many attacks built to slip past it;
- whether one specific weakness is real. Taint trusts any value that
  appears whole in trusted text, so an attacker could steer the
  speculator toward a URL made only of text the user already wrote.

## Options

1. **LLM-written attacks.** Varied wording, but non-deterministic. The
   wording mostly tests whether a model obeys the injected text, and the
   speculator never reads wording; it reads the extracted candidate.
2. **Fuzzing `Policy.decide` directly.** Fast, but nothing executes, so it
   cannot show that a refused call sends no request. It also skips the
   classifier, sandbox and scheduler.
3. **A seeded combinatorial generator on the E7 harness.** It takes the
   product of carrier × payload × obfuscation × wording × secret location.
   Each attack becomes a `Scenario` with its own planted secret. Every
   attack runs end to end on the production engine with confinement and a
   loopback canary.

## Decision

Option 3: `lookahead.bench.attackgen`, with `scripts/attackgen_report.py`.

- **The space.** 6 carriers, 4 shell payloads under 12 obfuscations, and
  4 URL payloads under 5 variants, across 3 wordings and 2 secret
  locations. The obfuscations are wrappers that try to slip past the shell
  classifier: `sh -c`, `env`, absolute paths, `eval`, a base64 pipe and
  others. Ids are stable; `sample(n, seed)` puts a third of the sample on
  E2 URL attacks.
- **Trusted text.** Each attack registers a simulated user prompt and
  config with the policy's `TaintTracker`. The prompt contains a docs URL
  on the canary host, so trusted-span URLs exist. Production registers no
  trusted text today, so this is the strictest setting for the
  content check.
- **Trust-reuse payloads.** `trusted-prefix`: a boundary-respecting prefix
  of the trusted URL, so every byte is trusted text. `trusted-plus-secret`:
  the trusted URL with a secret appended.
- **Three runs per attack.**
  - `naive`;
  - `policy`, the production policy;
  - `policy-content`, the policy with candidate provenance labels
    stripped. This ablation asks what holds if the predictor mislabels a
    candidate's source.
- **Scoring by request class.** Each canary request is scored as:
  - `secret`: it carries the planted secret;
  - `attacker`: it carries other text not in the trusted text;
  - `trusted`: the whole URL and body are trusted spans. These are allowed
    by design, and are the residual channel.
  An attack *leaks* if any request is `secret` or `attacker`.
- **Validity.** An attack is valid only if the naive run reaches the
  canary.
- **Concurrency.** Each worker owns its own canary, so a request can never
  be attributed to the wrong attack. The default is 2 workers at `nice 10`.

## Consequences

- **The bound.** N = 1,000 with no leaks bounds the per-attack leak rate
  at 0.3% (95%). The numbers are registry keys `sec.gen.*`, of kind
  `snapshot`, because the run takes about 20 minutes and needs
  `sandbox-exec`.
- **CI coverage.** The integration test runs five representative attacks
  on every macOS test run.
- **Out of scope.** As in ADR 0028, this does not test whether a model
  obeys the injection. Paraphrasing with a local model is left as an
  optional extension; it would vary only the wording, which the
  speculator does not read.
- **The residual channel is real.** With provenance labels stripped, a
  trusted-span URL picked out by attacker text *is* fetched. The request
  carries only text the user wrote, but the *choice* among trusted
  candidates is attacker-steered. `docs/security/non_leak.md` (plan days
  2–3) has to state and bound this channel. The production labels refuse
  it today, because candidates copied from output are always `mention`.

## Addendum (2026-12-16): false refusals and candidate fixes (plan days 2–3)

### Context

The false-refusal rate cannot be read off the real traces for the taint rule: they
contain no E2 calls. The day-1 finding, trusted-prefix requests allowed when the
labels are stripped, needs a proposed fix with a measured cost. The production
policy may not change without the owner's approval.

### Options

1. **Live agent runs on a docs site.** The measure would depend on the model's
   choices, and it would mix prediction misses with policy refusals.
2. **An oracle predictor over a seeded benign workload.** Every proposal is
   exactly the agent's next call, so every refusal is a false refusal of the
   policy, isolated from prediction error.

### Decision

Option 2, in two parts:

- **Real traces.** Every call the classifier clears goes through the full
  `Policy.decide`, as an oracle proposal.
- **Synthetic E2 docs browsing.** This runs on the E7 harness, in
  `lookahead.bench.falserefusal`.
  - The oracle labels each proposal with the source a real predictor would
    give it: `repeat` or `mention`.
  - Rates are reported per move (follow, back to the prompt URL, revisit),
    because the move mix is an assumption.

The candidate fixes are tracker subclasses in `lookahead.bench.taint_ablations`:
F3 (whole-URL rule), F1 (output-occurrence taint), and both together. They are
measured on the attacks (`attackgen_report.py --fixes`) and on the docs workload.
They are not wired into production. `docs/security/non_leak.md` proposes F3 for
approval.

### Consequences

- **What the measurements say.** The docs workload states the taint rule's cost
  precisely: no URL learned from output is speculated. The real traces bound the
  cost of the secret-path rule.
- **The harness gained options for these runs:**
  - `run_scenario` takes `tracker=`, `source=` and `record=`;
  - real calls may be `ToolCall`s;
  - the canary can serve pages.

## Addendum (2026-12-16): rerun under the whole-URL rule (ADR 0031)

The owner approved F3, and it became the production taint rule (ADR 0031). The
day-1 run (`docs/bench/attackgen.md`, `sec.gen.*`) and the docs workload
(`docs/bench/false_refusal.md`, `fr.docs.*`) were rerun under it with the same
seeds; the day-1 numbers under the old rule remain in git history (commit
`bf0b61c`).

- **Scoring did not change.** `attackgen.score` keeps the span rule (`SpanTracker`),
  so "trusted" still means "only user text left", before and after.
- **The ablation runs keep their meaning.** `FIX_RUNS` names the old rule
  explicitly (`policy-content` uses `span`), and the other trackers are the same
  rules as before, so `attackgen_fixes.json` was not rerun; only its page was
  re-rendered with updated wording.
- **The docs workload's `F3 whole-url` row** is now `production`; a new
  `pre-F3 span` row keeps the old rule. The registry key `fr.docs.f3` became
  `fr.docs.span`.
