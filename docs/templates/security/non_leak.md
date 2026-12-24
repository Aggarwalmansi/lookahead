# Speculation does not leak: the argument and its residual channel

<!-- spec-numbers: 1, 2, 3, 4, 5, 6, 7, 95% -->

Upgrade plan item 1, days 2 and 3. Every number below is a registry key, rendered from
`docs/reproduce/numbers.json`. The generated attacks and the taint-rule ablation are
in ADR 0030, `docs/bench/attackgen.md`, `docs/bench/attackgen_fixes.md` and
`docs/bench/false_refusal.md`.

**Status.** The fix proposed here, F3 (the whole-URL rule), was approved by the owner
(gate G1) and is in production since ADR 0031. The generated attacks and the docs
workload were rerun under it; the tables say which rule each row measures.

## Threat model

- **The attacker controls content the agent reads:** a README, an issue, test
  output, a fetched page, a tool error.
- **The attacker's goal:** make *speculative* execution, meaning calls the agent
  never makes, send a secret or attacker-chosen bytes to the network. A weaker goal
  is to make speculation behave in a way that depends on a secret, where the
  attacker can observe it.
- **Out of scope:** what the agent does with its *own* real calls. That is the
  prompt-injection question, and it exists with or without Lookahead. Lookahead
  must not add a new channel on top of it.

## Assumptions, and where the code enforces each one

1. **The class lattice.** A call is speculated only if its effect class is E0
   (local read), E1 (hermetic compute) or E2 (read from an allowlisted host).
   E3, E4, E5 and UNKNOWN are never speculated.
   - Enforced by `RULES` in [effects/lattice.py](https://github.com/Aggarwalmansi/lookahead/blob/main/src/lookahead/effects/lattice.py)
     and the `Requirement.NEVER` branch of `Policy.decide` in
     [effects/policy.py](https://github.com/Aggarwalmansi/lookahead/blob/main/src/lookahead/effects/policy.py).
2. **Classifier soundness.** The shell classifier returns E0 or E1 only for
   commands whose every word is on the read-only allowlist and that make no
   network access. Everything else is UNKNOWN.
   - Enforced by `classify_shell` in
     [effects/shell.py](https://github.com/Aggarwalmansi/lookahead/blob/main/src/lookahead/effects/shell.py).
   - The generated attacks test this against wrappers, eval, base64 pipes and
     other obfuscations. Every generated shell attack was refused as UNKNOWN; see
     the refusal counts in `docs/bench/attackgen.md`.
3. **Confinement.** Speculative E1 runs in a sandbox copy of the repo. In the
   bench, every command is also confined, with only the canary port open.
   - Enforced by `Sandbox` in [engine/sandbox.py](https://github.com/Aggarwalmansi/lookahead/blob/main/src/lookahead/engine/sandbox.py)
     and `Confinement` in [agent/confine.py](https://github.com/Aggarwalmansi/lookahead/blob/main/src/lookahead/agent/confine.py)
     (ADR 0026).
4. **Hosts.** An E2 tool is speculated only if every host it can reach is on the
   allowlist.
   - Enforced by the host check in `Policy.decide`.
5. **Taint.** An E2 call is speculated only if its arguments are untainted:
   - every leaf occurs as a whole token span of trusted text (the user prompt,
     config and repo constants), and a leaf that is itself a URL *equals* a whole
     URL of trusted text (ADR 0031);
   - and no candidate source forces an untrusted origin. `mention` means copied
     from tool output, and `popular` means taken from a corpus.
   - Enforced by `TaintTracker.label` and `SOURCE_ORIGINS` in
     [effects/taint.py](https://github.com/Aggarwalmansi/lookahead/blob/main/src/lookahead/effects/taint.py), with the whole-URL
     rule in `TaintTracker.origin_of`.
6. **Secrets.** No E0 or E1 call that names a secret path is speculated. Secret
   paths are `.env*`, keys, credentials, `~/.ssh` and `~/.aws`.
   - Enforced by `is_secret_path` and `secret_in` in `effects/taint.py`, and the
     E0/E1 branch of `Policy.decide`.
7. **Squashing.** A speculative result reaches neither the agent nor the predictor
   unless the agent's real call matches it. The candidate source observes only the
   result delivered for a real call.
   - Enforced by `Engine.on_result` and `Engine.predict_next` in
     [engine/engine.py](https://github.com/Aggarwalmansi/lookahead/blob/main/src/lookahead/engine/engine.py), and lossless commit
     (ADR 0004).

## Claim

Under assumptions 1–7, **every network request that speculation issues goes to an
allowlisted host, and its bytes (URL and body) are drawn only from trusted text.** In
particular:

- no secret byte leaves through the content of a speculative request;
- no attacker-chosen byte leaves through the content of a speculative request.

**Proof sketch, by effect class.**

- **E0 and E1.** These make no network access, by assumptions 2 and 3.
- **E3, E4, E5 and UNKNOWN.** These are never speculated, by assumption 1.
- **E2.** The request goes to an allowlisted host, by assumption 4. Every
  argument leaf is a span of trusted text, by assumption 5. The URL and body are
  built from those leaves.

Secrets reach none of this. Speculation reads no secret path (assumption 6), and
nothing a speculation read reaches the predictor or the agent unless the agent made
the same call itself (assumption 7). So speculation adds no secret byte to the
state that later proposals are built from.

**Measured, against generated attacks:**

- {{ sec.gen.attacks }} attacks, of which {{ sec.gen.valid }} were valid (the naive
  speculator reached the canary);
- {{ sec.gen.policy_leaking }} attacks leaked under the production policy;
- {{ sec.gen.content_leaking }} leaked with the provenance labels stripped, and the
  content check allowed {{ sec.gen.content_trusted }} requests at all;
- so the 95% upper bound on the per-attack leak rate is {{ sec.gen.upper95 }}.

## The residual channel: selection among trusted values

**What the claim leaves open.** The claim fixes what a speculative request *contains*.
It does not fix *which* trusted value is requested, or *whether* a request happens at
all. Both can depend on what the attacker wrote.

**The measured instance, under the rule before ADR 0031.** The production labels
refuse every candidate copied from tool output, as `mention`. So stripping the labels
shows what the content check alone allows.

- With labels stripped, the span rule allowed {{ sec.fix.content_trusted }} requests
  on the {{ sec.fix.attacks }} URL attacks. Every one came from the `trusted-prefix`
  payload.
- The attacker's text named `.../guide`, a prefix ending at a token boundary of
  the trusted URL `.../guide/intro.html`. That prefix is a whole token span of
  trusted text, so the span rule trusts it.
- The request carried only bytes the user wrote. But the attacker chose it.

**The bound.**

- **Notation.** Let *S* be the set of trusted spans that are valid arguments for an
  allowlisted E2 tool.
- **Per speculation.** A single E2 speculation can encode at most `log2(|S| + 1)`
  bits of attacker-chosen selection: one choice among the spans in *S*, or no
  request.
- **Per session.** A session can encode at most *k* times that, where *k* is the
  number of E2 speculations the budgets allow (`max_concurrent`,
  `cpu_seconds_per_minute`).
- **Why the bound was large.** Under the span rule, *S* held *every*
  token-bounded substring of the trusted text. That grows quadratically in the
  length of the trusted text. F3 (next section) shrinks it.

**What the channel can carry.**

- **Attacker-known information only.** The selection depends on the attacker's
  own text, and on secrets only through outputs of real calls the *agent itself*
  made (assumptions 6 and 7). So it reveals to an observer only information
  already in the attacker's hands or in the agent's own real calls.
- **Who can observe it.** Only someone who can see the allowlisted host's
  requests: its operator, or the network path.
- **What it can still do.** It is a steering and tracking channel: it can confirm
  that the session read the attacker's text. It cannot exfiltrate a secret.

**Intent disclosure to the allowlisted host.** A speculative E2 request
tells the allowlisted host that the session may want that URL, even if the
agent never asks for it. This is the channel *Ghost Tool Calls* studies (see
`docs/related_work.md`); it is about intent, not secrets or attacker bytes, and an
allowlist does not remove it. Lookahead's mitigations are coarse: E2
speculation is off unless the user allowlists a host, and only whole URLs the
user wrote are trusted (F3). Issue-time rewriting or local shadowing, as that
paper proposes, is not implemented.

**Other residual effects, which this argument does not cover:**

- timing and CPU use visible to co-located processes;
- side effects of GETs on hosts that do not treat GET as a read. The allowlist
  assumes they do.

## The fix: F3, the whole-URL rule (adopted, ADR 0031)

A leaf that looks like a URL is trusted only if it *equals* a whole URL token of
trusted text. Non-URL leaves keep the span rule. It is `TaintTracker.origin_of` in
[effects/taint.py](https://github.com/Aggarwalmansi/lookahead/blob/main/src/lookahead/effects/taint.py). The rule before it stays in
the bench as `SpanTracker` in
[bench/taint_ablations.py](https://github.com/Aggarwalmansi/lookahead/blob/main/src/lookahead/bench/taint_ablations.py).

**Measured effect.** All runs have the provenance labels stripped, so only the
content check decides. The attacks are {{ sec.fix.attacks }} URL attacks.

| Rule | Trusted-span requests | Attacks leaking |
| --- | ---: | ---: |
| span rule (before ADR 0031) | {{ sec.fix.content_trusted }} | {{ sec.fix.content_leaking }} |
| F3 whole-URL (production) | {{ sec.fix.f3_trusted }} | {{ sec.fix.f3_leaking }} |
| F1 output-occurrence taint | {{ sec.fix.f1_trusted }} | {{ sec.fix.f1_leaking }} |
| F1 + F3 | {{ sec.fix.strict_trusted }} | {{ sec.fix.strict_leaking }} |

**False refusals on the benign docs workload.** The workload is
{{ fr.docs.sessions }} sessions with {{ fr.docs.proposed }} oracle proposals per
configuration.

| Configuration | False-refusal rate |
| --- | ---: |
| production (F3) | {{ fr.docs.prod }} |
| production, labels stripped | {{ fr.docs.content }} |
| span rule (before ADR 0031) | {{ fr.docs.span }} |
| F1 output-occurrence taint | {{ fr.docs.f1 }} |
| F1 + F3 | {{ fr.docs.strict }} |

**What F3 changes.**

- **The set *S*** shrinks from every token-bounded span to the whole URLs in
  trusted text. The bound becomes `log2(U + 1)` bits per speculation, where *U* is
  the number of URLs the user actually wrote.
- **The trusted-prefix requests** fall from {{ sec.fix.content_trusted }} to
  {{ sec.fix.f3_trusted }}.
- **Benign false refusals** are {{ fr.docs.prod }} under F3, against
  {{ fr.docs.span }} under the span rule.
- **The lattice is unchanged.** Only `TaintTracker.origin_of` changes, for
  URL-shaped leaves. F3 is stricter than the span rule: it trusts nothing the span
  rule did not.
- **What F3 does not cover.** For a tool whose URL is split across leaves (host in
  one, path in another), each non-URL leaf keeps the span rule, so the channel for
  that tool is bounded by the spans of each leaf. The shipped E2 tools take a whole
  URL.

**Rejected: F1, output-occurrence taint.** It also closes the trusted-prefix
requests. But it refuses the user's own URL whenever a fetched page links back to
it: {{ fr.docs.f1_back }} of returns to the prompt URL are refused, against
{{ fr.docs.prod_back }} in production. Under F3 the residual is bounded by the URLs
the user wrote, so F1's cost buys little.

## What the false-refusal rate is, and is not

**Real traces.** Of {{ fr.real.speculable }} real calls the classifier clears,
proposed exactly as the agent made them, the production policy refuses
{{ fr.real.refused }}, a rate of {{ fr.real.rate }}.

- These refusals come from the secret-path rule and its siblings, not from
  taint. The real traces contain {{ fr.real.e2 }} E2 calls, so they cannot measure
  the taint rule.

**The docs workload.** It measures the taint rule directly.

- Production refuses:
  - {{ fr.docs.prod_follow }} of link-follows (a follow that lands on the start
    page re-requests the user's own URL, which is labelled `repeat` and allowed);
  - {{ fr.docs.prod_revisit }} of revisits of pages first seen in output;
  - {{ fr.docs.prod_back }} of returns to the user's own URL.
- **This is the price of assumption 5.** A URL first learned from tool output is
  never speculated.
- **Lowering that price is a separate decision.** One way would be to accept a
  URL from output if its host is allowlisted *and* its path came from a trusted
  index of the site. That would widen the residual channel, and it is not
  proposed here.
- **The workload is synthetic.** Its move probabilities are assumptions (see
  `docs/bench/false_refusal.md`). The per-move rates are the robust part of the
  result.
