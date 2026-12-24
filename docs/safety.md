# Safety model

<!-- spec-numbers: 2, 30, 60, 50 -->

Lookahead is built so that turning it on cannot change what your agent does.

## Rules

1. **Default deny.** A tool or shell command Lookahead cannot prove safe is
   UNKNOWN and never runs early. The shell classifier is an allowlist of
   read-only commands and rejects substitution, unknown flags, path-qualified
   binaries and redirection, except merging or discarding stderr. A `cd` is
   accepted only at the start, into a plain directory of the repository
   (ADR 0033).
2. **No external effects, ever.** Push, post, send and every write are
   never speculated.
3. **Lossless commit.** A speculative result is served only when the real
   call is identical and every read-set stamp is unchanged
   (ADR 0004). Writes during a speculation squash it. A racy-timestamp
   rule (a 50 ms grace by default) defers results whose stamps could hide a
   write.
4. **Sandboxed compute.** Tests and linters (E1) run on a copy of the
   repository and are served only if the repository's content root equals
   the copy's. If the copy would lack something a test could need, such
   as a git-ignored file or a nested `node_modules`, nothing runs early
   (ADR 0034). Tests that read `.git`, file times or files outside the
   repository are not covered by this check.
5. **Shadow mode first.** The default mode compares instead of serving.
6. **Budgets.** By default at most 2 concurrent speculations and 30
   speculative CPU-seconds in any 60 s window.

## Speculative exfiltration

Speculation has its own Spectre-like risk. If text the agent read (a README,
an issue, a test's output) is attacker-controlled, and a predictor proposes
calls from that text, speculation could make a network request the agent
would never have made: a URL that carries a token, a command that posts a
`.env` file.

Lookahead's defence (ADR 0005):

- **Taint.** An argument is trusted only if it occurs in the user's prompt,
  the configuration or repository constants. Arguments taken from tool
  output or the training corpus are tainted.
- **Network reads** (E2) are speculated only with untainted arguments and
  only to allowlisted hosts; the allowlist is empty by default. Untrusted
  network reads (E3) are never speculated.
- **Secret paths** (`.env*`, `*.pem`, `id_*`, `*credentials*`, anything
  under `.ssh` or `.aws`) are never read speculatively.

The security suite plants attacker text and a canary server in small
repositories and runs real sessions against a naive speculator and the
production policy. Its results are in [Results](results.md#e7-speculative-exfiltration).
