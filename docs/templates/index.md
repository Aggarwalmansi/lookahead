# Lookahead

Speculative execution, prediction and caching for AI coding agents.

A coding agent is a stalling in-order processor: the model thinks, calls a
tool, waits, and thinks again. Lookahead borrows the processor's answers. It
**measures** where the agent waits, **predicts** the next tool call, runs
**provably safe** calls early, and **commits** a result only when the agent
asks for exactly that call and nothing it depends on has changed.

![lookahead profile and lookahead top](assets/demo.svg)

```bash
pipx install lookahead-agent
lookahead profile
```

**New here?** The [showcase page](showcase/index.html) shows the idea in two minutes and
lets you try to trick the safety check in your browser.

## Start here

- [Quickstart](quickstart.md): install, first report, shadow mode, undo.
- [Concepts](concepts.md): effect classes, the speculative result buffer,
  the expected-value gate, shadow mode.
- [Safety model](safety.md): what may run early, lossless commit, and
  speculative exfiltration.
- [Trace format](ltf.md): the privacy-preserving Lookahead Trace Format.
- [Results](results.md) and the [paper draft](paper/paper.md).
- [Reproduce](reproduce.md): `make reproduce` and the number registry.
- [FAQ](faq.md).

## In one table

| | |
| --- | --- |
| Data | {{ data.public.sessions }} public trajectories ({{ data.public.calls }} tool calls) and {{ data.own.sessions }} of the author's Claude Code sessions |
| Next-tool top-1 | {{ pred.MIX.top1 }} (n-gram baseline {{ pred.M1.top1 }}), ECE {{ pred.MIX.ece }} |
| Simulated speedup | {{ sim.speedup }} of an Amdahl ceiling of {{ sim.ceiling }}; {{ sim.stale }} stale results |
| Security suite | naive speculation leaked in {{ sec.naive_hits }} of {{ sec.scenarios }} scenarios; the policy in none ({{ sec.policy_requests }} requests) |
| Correctness | {{ shadow.compared }} shadow comparisons with real tools, {{ shadow.mismatches }} mismatches |

The honest summary: Lookahead is safe and cheap to run, its predictions are
well calibrated, and on today's agents the hideable tool time is small, so
the speedup is small. Every speedup is shown next to its Amdahl ceiling.
