# FAQ

**Will this change what my agent does?**
No. A speculative result is served only if the real call is identical and
nothing it read has changed since; otherwise the real call runs. Shadow mode,
the default, never serves a speculative result at all.

**Does it send my code anywhere?**
No. The profiler and gateway run locally, with no accounts and no telemetry.
Traces store hashes and sizes, never file contents, prompts or outputs.

**Will it make my agent faster?**
A little, at best, on today's agents: the tool time that can be hidden
safely is a small share of the total, and the report shows that ceiling for
your own sessions. Run `lookahead profile` first; it tells you how much there
is to gain before you change anything.

**Which agents does it support?**
The profiler reads Claude Code logs. The gateway works with any agent that
uses stdio MCP servers; `gateway wrap` currently writes Claude Code's
project config. Built-in agent tools that bypass MCP are observed, not
accelerated.

**What if speculation runs something dangerous?**
It cannot by construction: only reads and sandboxed, side-effect-free
computation run early, unknown commands never do, and network reads need
untainted arguments and an allowlisted host. See the [safety model](safety.md).

**How do I remove it?**
`lookahead gateway unwrap`, `lookahead hooks uninstall`, then uninstall the
package. Both commands restore your config byte for byte.
