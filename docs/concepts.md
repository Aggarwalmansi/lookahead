# Concepts

<!-- spec-numbers: 1, 2, 30, 60, 12 -->

Lookahead maps processor ideas onto the agent loop.

| Processor | Lookahead |
| --- | --- |
| Pipeline stall | The agent waiting on a tool |
| Branch predictor | Next-tool predictors (n-gram, gradient-boosted trees, perceptron, an online mixture) |
| Speculative execution | Running a predicted call before the agent asks |
| Reorder buffer / commit | The speculative result buffer: a result is served only at the matching real call |
| Cache coherence (snooping) | Read-set stamps checked again at commit |
| Speculation barrier | Writes are fences: they squash speculations that read what they write |

## Effect classes

Every tool call gets an effect class on a lattice, from safest to least safe:

| Class | Meaning | Speculated? |
| --- | --- | --- |
| E0 local read | Reads the working tree (read a file, `git status`, `rg`) | Yes, if its read-set is unchanged at commit |
| E1 hermetic compute | Computes on the tree without side effects (tests, linters) | Only in a sandbox copy, and only if the repo's content root is unchanged at commit |
| E2 trusted network read | Reads from an allowlisted host | Only with untainted arguments; the allowlist is empty by default |
| E3 untrusted network read | Reads from any other host | Never |
| E4 local write | Edits, `git commit` | Never; a write is a coherence fence |
| E5 external effect | Push, post, send | Never |
| UNKNOWN | Anything not proven above | Never |

Classes come from a registry of known tools, MCP annotations, and an
allowlist-only shell classifier. Evidence can only raise a class; only a
user override lowers one, and `lookahead doctor` lists every override.

## Speculative result buffer and lossless commit

A finished speculation waits in the buffer with stamps of everything it read
(file metadata, directory listings, a content Merkle root for sandboxed
runs). When the agent makes the real call, Lookahead checks that the call is
identical and every stamp is unchanged. Only then is the stored result
served. Otherwise it is squashed and the real call runs. So an agent sees
exactly what it would have seen without Lookahead.

## Expected-value gate

A candidate is speculated only if its expected value is positive:

    EV = p * v_t * min(L, T_lead) - risk * (1 - p) * C_waste - C_contend

`p` is the predictor's calibrated probability, `L` the call's predicted
latency, `T_lead` the time until the agent's next call, `v_t` the value of
your time, `C_waste` the cost of a wasted run and `C_contend` a penalty when
the machine is busy. Candidates are chosen under budgets (by default 2
concurrent speculations and 30 CPU-seconds per 60 s window) by an exact
knapsack for up to 12 candidates. A cold engine has no `T_lead` and
speculates nothing.

## Modes

- **off**: record only.
- **shadow** (default): speculate, compare each would-be hit with the real
  result, never serve.
- **on**: serve verified hits. Refused while shadow mode has recorded a
  mismatch, unless forced.
