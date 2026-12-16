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
