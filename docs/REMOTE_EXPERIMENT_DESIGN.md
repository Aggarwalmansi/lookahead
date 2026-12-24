# Design: does early execution help with slow remote tools?

Status: **approved, 2026-12-24.** It replaces the order of
work in item 2 of `docs/UPGRADE_PLAN.md`: a free local test first, AWS only if
that test passes.

## Question

Lookahead shows no speedup on local tools. Remote tools make an agent wait for
the network. Can Lookahead hide that wait under its current safety rules?

## What we know before starting

- **The gain has a hard limit.** A call can be hidden only while the model is
  thinking. With `G` seconds of thinking before each call, a remote call of `L`
  seconds, and a share `h` of calls started one step early, the speedup is at most
  `(G + L) / (G + L - h * min(G, L))`.

  | G | L | h = 20% | h = 50% | h = 100% |
  | --- | --- | --- | --- | --- |
  | 2 s | 0.1 s | 1.010x | 1.024x | 1.050x |
  | 2 s | 0.3 s | 1.027x | 1.070x | 1.150x |
  | 2 s | 1 s | 1.071x | 1.200x | 1.500x |
  | 5 s | 0.3 s | 1.011x | 1.029x | 1.060x |
  | 5 s | 1 s | 1.034x | 1.091x | 1.200x |
  | 5 s | 3 s | 1.081x | 1.231x | 1.600x |

  So a fast server, Lambda included, gives little. The gain needs tools that
  take about a second or more, such as searches and slow APIs.
- **The safety rules refuse most link-following.** In the synthetic
  docs-browsing test, 81.4% of the agent's real next fetches were refused, and
  92.5% of those that followed a link in a page
  (`docs/bench/false_refusal.md`). URLs named in the user's prompt were never
  refused.
- **We have no real remote traces.** The recorded sessions hold no E2 calls, so
  the predictor has never seen one, and every workload here is synthetic.

## Hypothesis

When the user's prompt names the things to fetch ("fix issues 12, 15 and 18"),
Lookahead can fetch them early under today's rules and give a measurable
speedup at a delay of 1 s or more. When the agent discovers what to fetch from
earlier output, it cannot.

## Design

**Server.** A test MCP server run as a local process, like today's upstreams. It
has three read-only tools, `get_issue`, `read_doc` and `search_docs`, over fixed
content. It waits a set time before answering. No network is used.

**Delays.** Fixed at 0.1, 0.3, 1 and 3 s, plus one variable setting (log-normal,
median 1 s) so that a slow tail is covered. Seeded.

**Workloads.** Seeded, generated sessions, reported separately and never averaged
into one headline:

1. *Named:* the prompt lists the items to fetch.
2. *Discovered:* the agent learns the items from a search result.
3. *Mixed:* half of each.

Thinking time is drawn from the model times of the recorded workbench runs and,
as a second setting, fixed at 5 s, because those runs used a fast model.

**Configurations.**

| Name | What it shows |
| --- | --- |
| off | Baseline |
| on, today | The shipped predictor. Expected: no hits |
| on, with prompt items | Adds a source that proposes items named in the prompt and not yet fetched |
| oracle, with safety rules | The agent's next two remote calls, if the rules allow them |
| one ahead | The formula above with every call hidden (computed, not run). Starting two calls ahead can beat it when the delay is longer than the thinking time |

**New code.** The server, the workload generator, a report script and the
prompt-items source. The source can only propose; the safety policy still decides.

**Measured.** Speedup with a bootstrap 95% interval over sessions, share served
early, wasted remote calls, extra load on the server, refusals by reason, and
wrong or stale results (must be 0).

## Safety

- **No rule changes.** The tools are E2, the existing class. The test
  configuration alone registers the server and allowlists its host. The shipped
  allowlist stays empty.
- **E2 is weaker than the local guarantee.** A remote result can be up to 30 s
  old when served, because Lookahead cannot see a remote change. The content is
  fixed here, so this test cannot measure that; the report will say so.
- **Attacks.** The generated URL attacks are rerun with the prompt-items source
  on. Any leak stops the work.

## Decision rule, fixed before any run

Taking the *named* workload, 1 s delay and 5 s of thinking time:

- **Go to AWS** if the lower end of the 95% interval is at least 1.05x, with 0
  wrong results and 0 leaks.
- **Otherwise stop**, publish the negative result and skip AWS.

The timing counts only if sessions without Lookahead take at most 3% longer than
their waits.

A pass supports only this claim: "on synthetic tasks whose prompt names slow
remote items". It says nothing about typical agent work.

## If it passes: AWS

AWS replaces the simulated delay with a real one. It would need, each approved
separately: an HTTP connection in the gateway (new network access), your own AWS
account, tool installs, and a current check of prices with a spending alert.
A plain Lambda reply may be too fast to matter, so the server would do real work,
such as a search over a large document set.

## Not proposed now

One rule change could raise the *discovered* case: allow an early repeat of a call
the agent itself already made to the same host, since that host has already seen
those exact arguments. It still reveals timing and intent, so it needs its own
attack tests and approval.
