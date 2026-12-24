# Related work

Every source below was opened on the date in its row (arXiv abstract page, the
publisher's page or the project's own README); nothing is cited from memory.
Figures are the sources' own, from the page named. Differences from figures
quoted earlier (PRD Section 2, this page's previous version) are logged in
`docs/CORRECTIONS.md` (items 61 and 65).

## Where Lookahead stands

Lookahead makes **no "first" claim**. Two findings of the December 2026 search
shape how its contribution is stated:

- **Speculation as a disclosure channel is not new.** *Ghost Tool Calls*
  (June 2026) shows that speculative tool calls disclose inferred user intent
  to external observers even when the branch is abandoned, and proposes an
  issue-time monitor (allow, rewrite, shadow, defer, block). Lookahead's
  exfiltration analysis is a different cut of the same channel: it bounds
  what a speculative request may *contain* (no secret byte, no attacker-chosen
  byte, a bounded selection among user-written values), measures that against
  generated attacks, and turns network speculation off unless the user
  allowlists a host. It does not hide *intent* from an allowlisted host;
  that residual is the one *Ghost Tool Calls* addresses
  (`docs/security/non_leak.md`).
- **Gating speculation on declared effects is shared ground.** SIA restricts
  speculation to tools marked read-only; SpecMem gates on a declared
  `safe_to_speculate` flag; AOSpec speculates only effects it can isolate in
  a sandbox fork. Lookahead's effect lattice is a finer version of the same
  idea (E0 local read, E1 hermetic compute in a sandbox, E2 allowlisted
  read with untainted arguments, everything else never).

What remains specific to Lookahead is the combination: speculation at the
MCP protocol layer for unmodified agents and models, the effect lattice with
read-set commit, the taint rule with a measured residual bound, and the open
traces. None of the MCP gateways or MCP security papers checked mentions
speculative, predictive or prefetch execution of tool calls.

**Search record (2026-12-17).** Web searches: "speculative tool execution LLM
agent exfiltration security side effects speculation"; "MCP gateway proxy
security tool poisoning audit arXiv 2025 2026"; "information flow control LLM
agents FIDES CaMeL Progent prompt injection defense". Plus the related-work
sections of *Ghost Tool Calls* and SpecMem. Repeated on 2026-12-24 with
"speculative tool execution LLM agents paper 2026 security side effects", which added
SWAN and ToolVisor. Sources found but not opened are not
cited.

## Speculative execution for agents

| Work (checked 2026-12-17) | What it speeds up | Effects it will speculate | How Lookahead differs |
| --- | --- | --- | --- |
| PASTE, *Parallelizing Tool Execution and LLM Generation for Low-Latency Agent Serving* (Sui et al., [arXiv 2603.18897](https://arxiv.org/abs/2603.18897), v4 14 Dec 2026) | Runs predicted tool calls while the LLM generates, inside the serving system. The v4 abstract reports 19–46% lower mean task completion time than vLLM across load levels. | Isolated until confirmed. | Lookahead sits at the MCP layer on the user's machine and needs no serving change; it adds an effect lattice and an exfiltration analysis. |
| *Speculative Actions: A Lossless Framework for Faster Agentic Systems* (Ye et al., [arXiv 2510.04371](https://arxiv.org/abs/2510.04371), v2 23 Apr 2026) | A faster model predicts next actions; up to 55% next-action accuracy and up to 20% latency reduction. | Not stated in the abstract. | Lookahead's predictors are cheap learned models with no extra LLM calls, gated by expected value; an LLM drafter is a baseline. |
| *TomasuLLM: Out-of-Order Speculative Execution for LLM Agents* (Yu et al., [arXiv 2609.38201](https://arxiv.org/abs/2609.38201), v2 1 Oct 2026) | Drafts future actions, runs them in copy-on-write sandboxes, commits in order; 1.31x on SWE-bench Verified, 1.35x on Terminal-Bench 2.0, 1.27x on SWE-Marathon. | Sandboxed. | Closest in mechanism. Lookahead is a drop-in gateway for unmodified agents, validates by read-set snooping, refuses tainted egress, and publishes traces and format. |
| *Speculative Macro Commit for Faster Tool-Using Agents* (Liu et al., [arXiv 2609.03236](https://arxiv.org/abs/2609.03236), MLSP 2026) | A drafter executes mined macro chains; 10.23% lower latency than Speculative Actions on the tau²-Bench Telecom subset. | Not stated in the abstract. | Two-model mechanism; a different baseline family. |
| *Speculate with Memory* (Li et al., [arXiv 2607.12236](https://arxiv.org/abs/2607.12236), v1 14 Jul 2026) | Memories of past trajectories raise speculation accuracy: 19–39% relative on action prediction. | Not stated in the abstract. | Lookahead's online n-gram and mixture predictors use the same insight. |
| SPORK, *Self-Speculative Forking to Accelerate Agentic LLM Inference* (Bai et al., [arXiv 2607.03333](https://arxiv.org/abs/2607.03333), v1 3 Jul 2026) | The model forks a probe of its own next tool call; tool wait is 16–37% of wall time in its workloads. | Not stated in the abstract. | Supports the Amdahl framing; Lookahead measures the same share for coding agents. |
| SIA, *Speculative Interaction Agents* (Hooper et al., [arXiv 2605.13360](https://arxiv.org/abs/2605.13360), v2 14 May 2026) | Asynchronous I/O and speculative tool calls for real-time agents; 1.3–1.7x with cloud APIs, 1.6–2.2x with 3B edge models. | Only tools marked read-only by hand; others wait for a commit point. No security discussion. | The same read-only principle, as Lookahead's E0; Lookahead adds hermetic compute in a sandbox, gated network reads, and taint. |
| SpecMem, *Accelerating Agentic Tool Calling via Live Memory Management* (Song et al., [arXiv 2610.31840](https://arxiv.org/abs/2610.31840), Findings of EACL 2027) | Retrieved past calls as speculative-decoding drafts; up to 1.74x wall-clock speedup. | A declared per-tool `safe_to_speculate` flag; the abstract says gating on declared side effects, not confidence, eliminates irreversible mistakes. | Lookahead derives the class from an effect lattice and classifier rather than a single flag, and also checks argument taint. |
| AOSpec, *Action and Observation Co-Speculation for Low-Latency Agent Serving* (Chen et al., [arXiv 2608.00881](https://arxiv.org/abs/2608.00881), v2 13 Dec 2026) | Co-speculates actions and observations; 9.1–22.0% lower mean end-to-end latency. | Effects isolated in sandbox forks; non-filesystem effects excluded. No security discussion. | Lookahead's E1 is the same isolation idea; its E2 class admits some network reads under taint and host rules. |
| SWAN, *Speculate Wide, Answer Narrow* (Song et al., [arXiv 2612.00940](https://arxiv.org/abs/2612.00940), v1 1 Dec 2026; checked 2026-12-24) | Prefetches a wider region and answers a narrower call from it. 1.023x on SWE-bench Verified with its larger model, where tools are 3.26% of the time and the ceiling is 1.034x; ceilings over its three benchmarks and two models run from 1.020x to 1.126x. | Read-only calls, or calls that run on a discardable copy. No security discussion. | Independent support for a low ceiling on coding tasks. Lookahead matches calls exactly; answering a narrower call from a wider result is an idea it could adopt. |
| ToolVisor, *Interface Virtualization for Speculative Tool Execution by AI Agents* (Nath et al., [arXiv 2612.17637](https://arxiv.org/abs/2612.17637), v1 10 Dec 2026; checked 2026-12-24) | Not latency: write tools run in a private session and take effect only after an approved commit. | Writes, held back until commit. | A different use of the word. Lookahead never runs writes early. |
| *Don't Break the Cache* (Lumer et al., [arXiv 2601.06007](https://arxiv.org/abs/2601.06007), v2 31 Jan 2026) | Prompt caching for long agent tasks; 41–80% lower API cost. | n/a | Lookahead's cache module builds on it; not claimed as new. |

## Speculation, privacy and exfiltration

| Work (checked 2026-12-17) | Threat model | Mechanism | How Lookahead differs |
| --- | --- | --- | --- |
| *Ghost Tool Calls: Issue-Time Privacy for Speculative Agent Tools* (Mohammadi et al., [arXiv 2606.02483](https://arxiv.org/abs/2606.02483), v1 1 Jun 2026) | External observers of tool calls (provider, network, logs, co-tenant, auditor) infer user intent from speculative calls, including abandoned ones. | Issue-time "privacy contracts": allow, rewrite, shadow with a trusted local substitute, defer until promotion, or block; per-task disclosure budget. Its authors say allow-lists do not unsend what an observer already holds. | Closest prior work on the channel. Lookahead constrains request *content* and measures it under generated attacks; network speculation is off by default and limited to allowlisted hosts; intent disclosure to an allowlisted host is a stated residual. |
| *Silent Egress* (Lan et al., [arXiv 2602.22450](https://arxiv.org/abs/2602.22450), v1 25 Feb 2026) | Injected instructions in URL previews make an agent send outbound requests carrying runtime context; egress probability 0.89 over 480 runs. | Finds domain allowlisting and redirect-chain analysis far more effective than prompt-layer defences. | Real calls, not speculation. Lookahead's host allowlist for E2 is the same kind of control, applied to calls the agent never made. |
| TLDR, *Hijacking Output Channels of Tool-Using LLM Agents for Privacy Exfiltration* (Wang et al., [arXiv 2612.08973](https://arxiv.org/abs/2612.08973), v1 5 Dec 2026) | An attacker controlling tool definitions and responses downgrades leaks to the tool channel; 90.5% mean attack success over nine models. | An attack. | Real calls; Lookahead adds no channel to it, since speculative results never reach the agent unless the real call matches. |

## Prompt-injection defences and agent security

| Work (checked 2026-12-17) | What it defends | Mechanism | Speculative execution? | How Lookahead differs |
| --- | --- | --- | --- | --- |
| CaMeL, *Defeating Prompt Injections by Design* (Debenedetti et al., [arXiv 2503.18813](https://arxiv.org/abs/2503.18813), v2 24 Jun 2025) | Agents over untrusted data; exfiltration through unauthorised flows. | Control and data flow extracted from the trusted query; capabilities checked at tool calls; 77% of AgentDojo tasks with provable security against 84% undefended. | Not stated. | Defends the agent's real calls. Lookahead's taint rule is a narrow analogue for speculative calls only, and leaves real calls to the agent and defences like these. |
| FIDES, *Securing AI Agents with Information-Flow Control* (Costa et al., [arXiv 2505.23643](https://arxiv.org/abs/2505.23643), v2 3 Sep 2025) | Prompt injection, with confidentiality and integrity labels. | A planner with dynamic taint tracking and deterministic policy enforcement. | Not stated. | The same family as Lookahead's taint rule, applied at the planner to real actions. |
| Progent, *Securing AI Agents with Privilege Control* (Shi et al., [arXiv 2504.11703](https://arxiv.org/abs/2504.11703), v3 14 May 2026) | Unauthorised tool actions from indirect injection. | Symbolic policies over tool names and arguments, checked on every call; updates classified by an SMT solver. | Not stated. | Lookahead's policy is a fixed lattice plus allowlist for speculation, not a per-task privilege policy. |
| *The LLMbda Calculus* (Garby, Gordon and Sands, [arXiv 2602.20064](https://arxiv.org/abs/2602.20064), v2 10 Jul 2026) | Prompt injection, with provenance labels on every value. | A calculus with dynamic IFC and a noninterference theorem proved in Lean. | Not stated. | Lookahead's non-leak argument is a proof sketch tied to code, with a measured residual, not a mechanised proof. |
| AgentDojo (Debenedetti et al., [arXiv 2406.13352](https://arxiv.org/abs/2406.13352), v3 24 Nov 2024) | A benchmark: 97 tasks, 629 security test cases. | Environment for attacks and defences. | Not stated. | Lookahead's generated attacks target speculation, not the agent; AgentDojo-style tasks are future work. |
| MalTool (Hu et al., [arXiv 2602.12194](https://arxiv.org/abs/2602.12194), v3 9 May 2026) | An attack study: malicious tool code, 1,300 standalone and 5,727 embedded malicious tools. | Synthesis framework. | Not stated. | A malicious upstream tool is outside Lookahead's guarantee for real calls; Lookahead never speculates a tool it cannot classify. |

## MCP security studies

| Work (checked 2026-12-17) | Studies | Speculative execution? |
| --- | --- | --- |
| ShieldMCP, *Securing the Tool Layer* (Yergattikar, [ACL 2026 Industry](https://aclanthology.org/2026.acl-industry.58/)) | A threat taxonomy and runtime interception of MCP tool calls and responses; tool-poisoning attack success from 74% to under 9%, with under 120 ms median added latency. | Not mentioned. |
| MCPTox (Wang et al., [arXiv 2508.14925](https://arxiv.org/abs/2508.14925), v2 29 Sep 2026) | Tool-poisoning benchmark on 45 live MCP servers and 353 tools; 72.8% attack success on o1-mini. | Not mentioned. |
| *MCP Threat Modeling and Analyzing Vulnerabilities to Prompt Injection with Tool Poisoning* (Huang et al., [arXiv 2603.22489](https://arxiv.org/abs/2603.22489), v1 23 Mar 2026) | STRIDE/DREAD modelling; compares seven MCP clients' defences. | Not mentioned. |
| *MCP Safety Audit* (Radosevich and Halloran, [arXiv 2504.03767](https://arxiv.org/abs/2504.03767), v2 11 Apr 2025) | Exploits through MCP tools; a scanner for MCP servers. | Not mentioned. |
| *MCP: Landscape, Security Threats, and Future Research Directions* (Hou et al., [arXiv 2503.23278](https://arxiv.org/abs/2503.23278), v3 7 Oct 2025) | Survey: server lifecycle and 16 threat scenarios. | Not mentioned. |

These study attacks through MCP on the agent's real calls. Lookahead's question is
different: whether a gateway that runs calls early adds a channel of its own.

## MCP gateways and proxies

| Project (README checked 2026-12-17) | What it is | Features it lists | Speculation? |
| --- | --- | --- | --- |
| [docker/mcp-gateway](https://github.com/docker/mcp-gateway) (MIT) | Docker CLI plugin gateway; servers run in containers. | Secrets, OAuth, per-profile tool allowlists, logging and call tracing. | Not mentioned. |
| [microsoft/mcp-gateway](https://github.com/microsoft/mcp-gateway) (MIT) | Reverse proxy and management layer on Kubernetes; requires 2026-07-28 clients. | Entra ID auth, role-based access, tool-name routing. | Not mentioned. |
| [IBM/mcp-context-forge](https://github.com/IBM/mcp-context-forge) (Apache-2.0) | Registry and proxy federating MCP, A2A and REST/gRPC. | Auth, retries, rate limiting, Redis-backed caching, 40+ plugins, tracing. | Not mentioned. |
| [TrueFoundry MCP gateway](https://www.truefoundry.com/blog/blog-mcp-tool-poisoning-gateway-defense) (commercial; vendor blog updated 15 Oct 2026) | Gateway with a tool-poisoning defence pipeline. | Server trust, RBAC/ABAC, schema checks, guardrails before and after each call, logging. | Not mentioned; its guardrails run before execution. |

Lookahead shares the gateway position (a proxy between agent and servers) and
some mechanisms (allowlists, rate limits, logging). It is the only one of these
that executes calls before the agent asks, and its caching serves only results
verified against the real call's read set.

## Classic systems foundations

Tomasulo's algorithm (1967), two-level adaptive branch prediction (Yeh and Patt,
1991), perceptron branch prediction (Jiménez and Lin, 2001), ARC (Megiddo and
Modha, 2003), *The Tail at Scale* (Dean and Barroso, 2013), Spectre (Kocher et al.,
2019) and Amdahl's law (1967). Not re-checked in December 2026.
