# ADR 0003: Effect lattice and default-deny for unknown tools

- Status: accepted
- Date: 2026-11-29
- PRD: Sections 0 (hard rules 5 and 7), 7.1, 7.2

## Context

Speculation runs a tool call before the agent asks for it. That is safe only
for calls whose effects can be undone or never happen, so every call needs
an effect class before the engine may touch it. The classes and their order
are fixed by PRD 7.1. Changing them needs the owner's approval (hard rule 7).
The day-8 build implements them exactly as written.

## Options

1. An allowlist of individual tools, with no classes.
2. A total order of classes with a join, where every source of evidence
   can only raise a class (the PRD's lattice).
3. A capability set per tool (reads-fs, writes-fs, network, ...), with
   speculation rules over sets.

## Decision

Option 2, as in PRD 7.1: `E0 LOCAL_READ < E1 HERMETIC_COMPUTE <
E2 NET_READ_TRUSTED < E3 NET_READ_UNTRUSTED < E4 LOCAL_WRITE <
E5 EXTERNAL_EFFECT = UNKNOWN` (`effects/lattice.py`).

- **Join.** `join` is the least upper bound. At the top rank `UNKNOWN` wins
  over `E5`, so "nobody knows" is not reported as a confident class.
- **Raising only.** Each source of evidence is joined in: the registry,
  MCP annotations, and the shell classifier's per-command classes, which
  are joined over the pipeline. So a source can only raise a class.
- **The one way down.** A user override in config (`effects.overrides`) is
  the only way to lower a class. `lookahead doctor` lists every override.
- **Default-deny.** Anything not classified is `UNKNOWN`:
  - an unregistered tool or agent;
  - an MCP server whose package is not known;
  - a shell command outside the allowlist.
- **Speculation rules.** These are data (`RULES`):
  - `E0` needs an unchanged read-set;
  - `E1` needs a sandbox and an unchanged repo Merkle root;
  - `E2` needs untainted arguments and an allowlisted host;
  - `E3` and above are never speculated;
  - `E4` is a coherence fence.

Option 3 is more expressive but makes the policy a function of many bits.
That is harder to test exhaustively, and it is not what the PRD defines.

## Consequences

- Join properties (commutative, associative, idempotent, never lowers)
  are Hypothesis tests. The rule table is checked against the PRD text.
- A tool can be safer than its class (an `E4` tool that only appends), but
  it is never treated as safer.
- The ingest label (`ltf.vocab`) stays a conservative hint. The speculation
  decision is `effects.classify` plus `effects.policy`.
