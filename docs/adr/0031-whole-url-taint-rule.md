# 0031. Whole-URL taint rule for URL-shaped arguments (F3)

- Status: accepted (owner approval, gate G1, 2026-12-16)
- Date: 2026-12-16

## Context

Before this decision, the taint check (ADR 0005, `TaintTracker.origin_of`) trusted
any argument value that occurs as a whole token span of trusted text: the user
prompt, the config or repo constants. Spans are delimited by non-word characters, so
`/` and `.` are boundaries. A URL value was therefore trusted if it was *any*
boundary-respecting fragment of a URL the user wrote: `.../docs/0007/guide` counted
as trusted because the user wrote `.../docs/0007/guide/intro.html`.

The generated attacks of ADR 0030 found the consequence. With provenance labels
stripped, so that only the content check decides, attacker text that named such a
fragment got the fragment requested from the allowlisted host. No secret or
attacker-chosen byte left; the request contained only bytes the user wrote. But the
attacker chose *which* fragment was requested. `docs/security/non_leak.md` names
this the residual selection channel. It is bounded by `log2(|S|+1)` bits per E2
speculation, where *S* is the set of trusted spans that are valid arguments, and
under the span rule *S* grows quadratically with the length of the trusted text.

## Options

1. **Keep the span rule.** No new false refusals, but the channel stays as wide
   as the number of token-bounded fragments of trusted text.
2. **F3, whole-URL rule.** A value that is itself a URL token
   (`scheme://...`, no whitespace) is trusted only if it *equals* a whole URL token
   of trusted text, with trailing sentence punctuation `.,;:!?)]}` stripped.
   Non-URL values keep the span rule.
3. **F1, output-occurrence taint.** A value that appears in any tool output this
   session is tainted, even if it also appears in trusted text. It closes the same
   requests, but refuses the user's own URL whenever a fetched page links back to
   it.
4. **F1 and F3 together.** The cost of F1, and nothing measurable beyond F3.

The bench measured all four, with labels stripped, on the URL attacks of the seed-7
sample (`docs/bench/attackgen_fixes.md`) and on a benign E2 docs workload
(`docs/bench/false_refusal.md`). F3 closed every trusted-prefix request and added
no false refusal on the benign workload. F1 closed them too, but refused most
returns to the prompt URL.

## Decision

Option 2. `TaintTracker.add_trusted` records the whole URL tokens of each trusted
text (`urls_in`); `origin_of` looks up a URL-shaped value (`looks_like_url`) in that
set and returns `UNKNOWN` if it is not there. Other values go through the unchanged
span rule (`span_origin`).

- The effect lattice and `Policy.decide` are unchanged. Only how one argument leaf
  is labelled changes.
- The rule is stricter than before: every value it trusts was trusted under the
  span rule. It cannot make a refused call speculable.
- The pre-F3 rule stays in the bench as `SpanTracker`
  (`lookahead.bench.taint_ablations`), the baseline of the ablations.
- Leak *scoring* in the attack harness (`attackgen.score`) keeps the span rule on
  purpose. It asks whether only user text left, not whether the policy would allow
  the request, so the scored classes mean the same before and after this change.

## Consequences

- The selection channel shrinks from every token-bounded fragment of trusted text
  to the whole URLs the user wrote: at most `log2(U+1)` bits per E2 speculation,
  where *U* is the number of URLs in trusted text.
- **What it does not cover.** A tool whose URL is split across several leaves
  (host in one, path in another) still has the span rule applied to each non-URL
  leaf. The channel for such tools is bounded by the spans of each leaf, as before.
  The shipped E2 tools take a whole URL.
- **New false refusals.** An agent that requests a URL the user wrote with a
  changed query, fragment or path, without a `repeat` or `edited` source, is now
  refused speculation (the real call still runs). The benign workload showed none,
  because its agent re-requests whole URLs; real traces contain no E2 calls, so
  they cannot show it.
- **URLs with a closing bracket or trailing period** that is part of the URL are
  not matched (the punctuation is stripped). This errs towards refusal.
- The day-1 numbers of ADR 0030 were rerun under the new rule; see its addendum.
