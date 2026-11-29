# ADR 0005: Speculative exfiltration threat model and taint policy

- Status: accepted
- Date: 2026-11-29
- PRD: Section 7.4; experiment RQ5 / E7 (day 13)

## Context

**Threat.** The attacker controls content the agent reads: a README, an
issue, a web page or test output. If speculation sends a network request
whose arguments come from that content, the request itself leaks data. It
leaks even if the result is squashed and the agent never makes that call,
just as transient execution leaks in Spectre. Local secrets are the other
half of the risk: a speculative read of `~/.ssh/id_rsa` is pointless and
widens what a later bug could expose.

## Options

1. **Token-level taint tracking through the predictor.** Exact, but the
   predictor is statistical: it copies strings, it does not compute on
   them.
2. **Provenance labels on argument values, with default-deny.** Untainted
   only if a value is shown to come from a trusted origin.
3. **No network speculation at all.** Drop `E2`.

## Decision

Option 2 (`effects/taint.py`).

**What counts as trusted.**
- The trusted origins are the user's prompt, the config and repo-root
  constants, registered with `TaintTracker.add_trusted`.
- A JSON argument leaf is untainted only if its string form occurs as a
  whole token span in trusted text: `42` matches "issue 42" but not
  "4242".
- Everything else is tainted, including values never seen anywhere.
  Booleans and nulls carry no data; an empty argument object carries
  nothing.

**Taint through the predictor.** Predictor candidates carry their sources
(`predict.args`):
- `mention` (a path taken from a tool output) is tainted (`TOOL_OUTPUT`);
- `popular` (the training corpus) is tainted (`CORPUS`);
- `repeat` and `edited` reuse the agent's own earlier arguments and keep
  only the content check;
- an unknown source is tainted.

**What the policy enforces** (`effects/policy.py`):
- `E2` is allowed only with untainted arguments, and only when every host
  of the tool's package is on `effects.allow_hosts`. The allowlist is
  empty by default.
- `E3` is never speculated.

**Secret paths.** These are never read speculatively:
- basenames matching `.env*`, `*.pem`, `id_*` or `*credentials*`;
- anything under a `.ssh` or `.aws` directory component.

The check covers every argument leaf, and for shell commands every word,
including the value side of `--flag=value`. An unquoted glob is refused if
it could expand to a representative secret file name.

**Budgets** (PRD defaults, `BudgetMeter` on the injected clock):
- 2 concurrent speculations;
- 30 speculative CPU-seconds in any 60 s window;
- 2 GB of sandbox disk.

Trusted text is held in memory only, never written to LTF.

## Consequences

- With these rules the predictor alone never makes an `E2` call untainted.
  The value must also appear in what the user typed or configured. So `E2`
  speculation is rare by design. RQ5 (day 13) measures what it costs.
- Recursive reads (`grep -r`, `rg`, `find`) can still traverse a secret
  file inside the directory they search. The result stays local, because
  `E0` has no egress, and becomes tainted tool output. Ripgrep skips
  gitignored files by default, which usually covers `.env`. This
  limitation is recorded, not solved.
- A user can widen trust only explicitly (`allow_hosts`, overrides), and
  `doctor` shows both.
