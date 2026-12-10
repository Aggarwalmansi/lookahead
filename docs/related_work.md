# Related work

Checked on 2026-12-11 against each paper's arXiv abstract page; figures
below are the sources' own, quoted from the abstracts. Differences from the
figures PRD Section 2 quoted are logged in `docs/CORRECTIONS.md` (item 61).

Search for prior "protocol-layer" speculation: Lookahead makes **no "first"
claim**. Its contribution is stated as a combination (see the paper's
introduction), so the PRD rule that a "first" claim needs a recorded
literature search does not trigger.

| Work | What it does | How Lookahead differs |
| --- | --- | --- |
| PASTE: *Parallelizing Tool Execution and LLM Generation for Low-Latency Agent Serving* (Sui et al., arXiv 2603.18897, 2026) | Predicts likely tool calls from recurring agent patterns and runs them while the LLM is still generating, isolated until confirmed; the abstract reports 43.5% lower average task time. | Inside the serving system; Lookahead sits at the MCP layer on the user's machine, needs no serving change, and adds an effect lattice and an exfiltration analysis. |
| *Speculative Actions: A Lossless Framework for Faster Agentic Systems* (Ye et al., arXiv 2510.04371, 2025; revised 2026) | A faster model predicts the next actions; the abstract reports up to 55% next-action accuracy and up to 20% latency reduction across gaming, e-commerce and web search. | Lookahead's predictors are cheap learned models with no extra LLM calls, gated by expected value on calibrated probabilities; an LLM drafter is a baseline. |
| *TomasuLLM: Out-of-Order Speculative Execution for LLM Agents* (Yu et al., arXiv 2609.38201, 2026) | Drafts future actions, runs them in copy-on-write sandboxes, commits in trajectory order after validation; reports 1.27–1.35x on SWE-bench Verified, Terminal-Bench 2.0 and SWE-Marathon. | Closest in spirit. Lookahead is a drop-in gateway for unmodified agents, validates by read-set snooping, refuses tainted egress, and publishes its traces and trace format. |
| *Speculative Macro Commit for Faster Tool-Using Agents* (Liu et al., arXiv 2609.03236, MLSP 2026) | A drafter executes mined macro action chains; the authoritative actor's next call commits them. | Two-model mechanism; a different baseline family. |
| *Speculate with Memory: Lossless Acceleration for LLM Agents* (Li et al., arXiv 2607.12236, 2026) | Online memories of past trajectories (transition table, episodic memory, error tracker) raise speculation accuracy. | Lookahead's online n-gram and mixture predictors use the same insight. |
| *SPORK: Self-Speculative Forking to Accelerate Agentic LLM Inference* (Bai et al., arXiv 2607.03333, 2026) | The model forks a probe to predict its own next tool call and dispatches it early; the abstract reports tool wait at 16–37% of wall time. | Supports the Amdahl framing; Lookahead measures the same share for coding agents on real sessions. |
| *Don't Break the Cache* (Lumer et al., arXiv 2601.06007, 2026) | Evaluates provider prompt caching for long-horizon agents; the abstract reports 41–80% lower API cost. | Lookahead's cache module builds on it; cache auditing is not claimed as new. |

Classic systems foundations: Tomasulo's algorithm (1967), two-level
adaptive branch prediction (Yeh and Patt, 1991), perceptron branch
prediction (Jiménez and Lin, 2001), ARC (Megiddo and Modha, 2003), *The
Tail at Scale* (Dean and Barroso, 2013), Spectre (Kocher et al., 2019) and
Amdahl's law (1967).
