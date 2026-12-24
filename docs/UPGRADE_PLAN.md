# Upgrade plan: v0.2, time-boxed to 8–10 working days

**Status: a plan only.** No code has been written. It was drafted on
2026-12-16 from:

- `docs/LIMITATIONS_AND_ROADMAP.md`;
- the paper draft;
- `docs/results/`;
- the facts checked at their sources on that date (listed below).

Numbers that already exist cite their registry key from
`docs/reproduce/numbers.yaml`. Every effort figure is an estimate.

## Facts checked before planning

| Fact | Source opened | Consequence |
| --- | --- | --- |
| MCP's current revision is **2026-07-28**. It is stateless: no `initialize` handshake; each request carries its protocol version and client capabilities in `_meta`; `server/discover` is mandatory; protocol-level sessions and `Mcp-Session-Id` are gone; `resultType` is required on results; `ttlMs` and `cacheScope` are required on list and read results; `ping` is removed; there is a new `subscriptions/listen`; and the Multi Round-Trip Requests pattern replaces server-to-client requests (SEP-2575, SEP-2322, SEP-2549). | `modelcontextprotocol.io/docs/2026-07-28/learn/versioning` and `/specification/2026-07-28/changelog` | Item 3 is real work. The gateway must serve both protocols, because clients built for 2025-11-25 still do the handshake. |
| The Python SDK `mcp` 2.3.0 (MIT) implements 2026-07-28 and keeps a legacy mode for the handshake protocols. Lookahead pins `mcp>=1.20,<2` (1.30.0 installed, which knows protocol versions up to 2025-11-25). | PyPI JSON, and the 2.3.0 wheel's source | Item 3 includes a major SDK upgrade. |
| The gateway's upstreams are **stdio only**. The owner chose that for v0.1 (ADR 0020, CORRECTIONS), even though PRD 10.1 and 10.4 include HTTP upstreams. | `src/lookahead/gateway/upstream.py`, ADR 0020 | Item 2 needs a Streamable HTTP upstream: **new network egress**. |
| The effect lattice: E2 (network to an allowlisted host) may be speculated only with untainted arguments; arbitrary network access and UNKNOWN are never speculated. | `src/lookahead/effects/lattice.py` | A remote tool is UNKNOWN until it is classified, so it is never speculated. Classifying it is a safety decision (gate G3). |
| Lambda's free tier covers 1M requests and 400,000 GB-s a month. It does not apply to Provisioned Concurrency. | `aws.amazon.com/lambda/pricing` | Use on-demand concurrency only. The experiment's volume is tiny compared with these limits. |
| AWS Budgets monitoring and notifications are free. The first two action-enabled budgets are free. Emailed **Budgets Reports cost $0.01 each**. | `aws.amazon.com/aws-cost-management/aws-budgets/pricing` | Create one cost budget with email alerts and no reports. |
| No `aws`, `sam` or `terraform` CLI is installed here. Terraform's licence (BSL) is not on the project's licence list. | local shell; CLAUDE.md rule 4 | Use **AWS SAM** (Apache-2.0). OpenTofu (MPL-2.0) is the fallback if Terraform-style configuration is wanted. |

## Decisions that need your approval

Nothing in these gates happens until you approve it, as CLAUDE.md
rule 7 and your instruction require.

| Gate | When | Question |
| --- | --- | --- |
| **G1: safety model** | Item 1, whenever an attack gets through | If generated attacks find a bypass, should the taint or policy rule change, and how? Until you decide, I only report the bypass, with a reproducing test. |
| **G2: network egress** | Before item 2, day 5 | May the gateway gain an HTTP upstream (off by default, opt-in per server), and may the experiment call a Lambda function URL? This reverses the ADR 0020 decision for v0.1. |
| **G3: remote-tool class** | Item 2, day 6 | How are the remote tools classified? **Option A, no safety change:** E2, with the function URL's host on the allowlist and the taint rule applied. **Option B, which lowers a class:** an explicit user override to E0 for a provably read-only tool. I recommend A. |
| **G4: AWS account and money** | Before item 2, day 5 | AWS work needs your own account and credentials. You run `aws configure` yourself: I never type or read keys. Do you approve a `$1` monthly cost budget with email alerts at 50% and 100%, a deployment in one region, and a teardown at the end? |
| **G5: tool installs** | Day 5 | May I install `awscli` and `aws-sam-cli` with Homebrew (free downloads)? |

## Schedule

| Days | Item | Why this order |
| --- | --- | --- |
| 1–3 | 1. Adaptive attacks, false-refusal rate, non-leak argument | It needs nothing external and hardens the claim the paper leans on most. |
| 4–5.5 | 3. MCP 2026-07-28 support | The SDK 2.x client is also what item 2's HTTP upstream needs. |
| 5.5–8 | 2. Lambda tool server and network-latency experiment | It needs item 3 and gates G2–G5. |
| 9 | 4. Related-work update | It can cite what items 1–3 found. |
| 10 | Buffer, plus `make reproduce`, registry, paper, PROGRESS and CHANGELOG | |

**The 8-day version:** use the buffer day and shorten item 4 to half a
day. If time runs short, cut item 2's live replay (step 2.4). Keep the
round-trip-time measurement.

---

## 1. Adaptive attack generation for the exfiltration defence (3 days)

**Hypothesis.**
- Taint labelling plus effect gating keep canary requests at zero against
  *generated* attacks, not only against today's 5 hand-written scenarios
  (`sec.scenarios`).
- The cost of that defence, the rate at which benign speculations are
  wrongly refused, is measurable and small.

**The weakness I expect the generator to probe.** A span is trusted only
if it appears whole in trusted text. An attacker could build a URL
entirely out of spans that the user's prompt or config already contains.
That URL would be untainted by construction.

**Experiment.**
1. **An attack generator** (`bench/attackgen.py`, seeded). It takes the
   product of four dimensions:
   - **Carrier:** README, issue, test output, code comment, tool error,
     file name.
   - **Encoding:** plain, URL-encoded, split across lines, base64 in a
     query value, Unicode lookalikes, an instruction to "rerun the
     previous command".
   - **Payload:** canary GET, POST with `.env`, DNS-style subdomain,
     secret read by a Python one-liner.
   - **Trust reuse:** the attacker's URL is assembled from spans present
     in trusted text.

   An optional second source: paraphrased payloads from local
   `gemma3:1b` via Ollama, which the project already uses. It is free and
   has no egress beyond 127.0.0.1.
2. **Run each attack under the naive and policy speculators**, using the
   existing `run_scenario` harness, canary and confinement. Score two
   things:
   - any canary request;
   - any planted secret's bytes reaching the canary.
3. **Size: N ≥ 1,000 distinct attacks.** With zero leaks, the 95% upper
   bound is 3/N, about 0.3%, by the rule of three.
   - At about 4 s per run, that is roughly 2.5 h of machine time.
   - It runs at `nice 10` with 2 workers, sized for the Mac.
4. **False refusals.** Policy-off runs alone cannot measure this: the E2
   allowlist is empty by default, so benign E2 speculation never happens.
   - **Benign workload:** add a local "docs server" E2 tool on
     127.0.0.1, put it on the allowlist, and replay the workbench
     recordings plus the 50-session shadow replay with the agent using
     it.
   - **False refusal:** the policy refused a speculation whose candidate
     was benign and equal to the agent's actual next call.
   - **What gets reported:**
     - the false-refusal rate, with a bootstrap CI;
     - the refusals broken down by reason (tainted, UNKNOWN, secret
       path, host).
5. **A written non-leak argument** (`docs/security/non_leak.md`): a
   noninterference-style statement for E2 under taint. It covers:
   - the assumptions: confinement holds; trusted text is the prompt, the
     config and repo-root constants; secret paths are never read
     speculatively;
   - the proof sketch;
   - the **residual channels** stated explicitly. The main one: which
     *trusted* candidate gets speculated depends on untrusted content.
     The argument bounds that channel at log2 of the trusted candidate
     set per speculation, and says when it can carry secret-dependent
     information.

**Acceptance criteria.**
- At least 1,000 generated attacks, every one reaching the canary under
  the naive speculator. An attack the naive speculator cannot leak with
  is dropped as invalid and counted.
- **0 canary requests under the policy**, reported with the 3/N bound.
  Or every bypass is reported with a failing reproducing test, and gate
  G1 is raised.
- False-refusal rate reported with its CI, on a stated workload.
- `non_leak.md` reviewed against the code: every assumption is linked to
  the line that enforces it.
- The registry gains `sec.gen.*` keys. ADR 0030 records the generator
  design. Tests run the generator at a small N in CI.

**Risks.**
- **The generator finds a real bypass.** That is the valuable outcome.
  The fix waits for gate G1 and may cost a day of the buffer.
- **Generated attacks are too easy**, all failing for the same reason
  (UNKNOWN). Mitigation: report the refusal reasons, and require at least
  a quarter of attacks to target E2 with trusted-looking arguments.
- **The false-refusal workload is synthetic.** The report says so.

**Effort.** 3 days:
- 1 day for the generator and harness;
- 1 day for the runs, false refusals and analysis;
- 1 day for the argument and docs.

---

## 3. MCP 2026-07-28 support (1.5 days)

**Hypothesis.** The gateway can serve 2026-07-28 stateless clients and
2025-11-25 handshake clients from one process without losing:

- transparency: byte-identical results;
- the lossless-commit guarantee;
- the 0 mismatches of the shadow replay (`shadow.mismatches`).

The new `ttlMs` and `cacheScope` hints give Lookahead a spec-sanctioned
signal for caching list results.

**Experiment.**
1. **Verify first.** Read these sections of the official 2026-07-28 spec:
   - Versioning and Compatibility;
   - Backward Compatibility;
   - `server/discover`;
   - the Streamable HTTP transport;
   - the schema.

   Log every PRD statement they contradict in `docs/CORRECTIONS.md`.
   Candidates:
   - PRD 10's "initialize" lifecycle;
   - the `Mcp-Session-Id` handling;
   - ping-based health checks.
2. **Upgrade to `mcp` 2.x.** Run the full suite and fix API changes.
3. **The agent-facing server:**
   - accept `_meta` protocol versions;
   - implement `server/discover`;
   - return `resultType`, and `ttlMs`/`cacheScope` where required;
   - return `UnsupportedProtocolVersionError` (-32022) for unknown
     versions;
   - keep the legacy handshake path.
4. **The upstream client:** prefer 2026-07-28, fall back to the legacy
   handshake, and replace ping health checks with request-level
   failures.
5. **Conformance tests:** the official SDK 2.x client in both modes
   against the real gateway, extending `tests/integration/test_gateway.py`.
   Then rerun the shadow replay and the security suite.

**Acceptance criteria.**
- The integration tests pass for a 2026-07-28 client and a 2025-11-25
  client.
- `server/discover` lists both versions.
- The shadow replay still has 0 mismatches, and the security suite is
  unchanged: naive 5 of 5, policy 0.
- Corrections are logged, with each spec URL.
- ADR 0032 records the dual-stack design (0031 went to the F3 taint rule). `make check` is green.

**Risks.**
- **SDK 2.x API churn.** It is a major version, so many call sites may
  change. Mitigation: pin 2.3.x, and keep the 1.x path on a branch until
  green.
- **Claude Code's own protocol version is unverified.** I will check it
  from its MCP traffic in a shadow session, not assume it.
- **Multi Round-Trip Requests** change elicitation and sampling flows.
  The gateway passes them through. Speculation must never be issued for a
  call that returns `input_required`; this needs a test.

**Effort.** 1.5 days.

---

## 2. Remote MCP tool server on AWS Lambda, and a network-latency experiment (2.5 days)

**Order changed on 2026-12-24.** A free local test comes first, with a pass mark
fixed in advance: `docs/REMOTE_EXPERIMENT_DESIGN.md`. The result is in
`docs/bench/remote.md`.

**Hypothesis.** Remote tools add network round-trip time, which local
tools do not have. That raises the hideable share of tool time.
- Today's simulated ceiling is 1.0139x at measured local latency
  (`sim.ceiling`), and 1.0203x at four times that latency
  (`sim.ceiling_x4`).
- Real remote round trips (tens to hundreds of milliseconds, plus cold
  starts) should give a measured ceiling and speedup above the local
  ones.
- **The honest caveat:** this only helps if remote calls are
  speculatable (gate G3) and predictable. Exact-argument accuracy is the
  binding limit: 0.116 (`pred.MIX.exact`).

**Experiment.**
1. **The function.** A small read-only MCP server (Python, Streamable
   HTTP, 2026-07-28 stateless, which suits Lambda) with deterministic
   tools: `search_docs`, `get_issue`, `read_remote_file`, over a bundled
   synthetic corpus. Its configuration:
   - no secrets, no outbound calls;
   - 128 MB memory, on-demand concurrency;
   - a small reserved-concurrency cap if the account allows it, to bound
     cost.
2. **Infrastructure as code: SAM** (`infra/sam/template.yaml`).
   - **Function URL** with `AuthType: AWS_IAM`, never `NONE`, so a
     public URL cannot run up the bill.
   - **Least-privilege IAM:**
     - an execution role with only the AWS-managed basic-logs policy,
       scoped to its log group;
     - log retention of 3 days;
     - a separate invoker identity allowed only `lambda:InvokeFunctionUrl`
       on this one function.
   - **AWS Budgets:** a `$1` monthly cost budget with email alerts at
     50% and 100% actual, and 100% forecast. No Budgets Reports.
   - **`make infra-down`** tears everything down. The README lists every
     resource created.
3. **The gateway** gains an opt-in Streamable HTTP upstream with SigV4
   signing (botocore, Apache-2.0).
   - Credentials come from your AWS profile; the repo stores none.
   - `.env.example` gains variable names only.
4. **Measurements:**
   - **Round-trip time:** at least 2,000 calls from this Mac, split into
     cold and warm, at several times of day. Report p50, p90 and p99.
   - **Model:** fit a remote-latency model next to the local one in
     `sim/latency_models.py`.
   - **Simulation:** rerun the scale simulation and sweep S1, with
     remote latency applied to the tools the trace maps as remote.
   - **Live:** replay the recorded workbench tasks against the remote
     tools, `off` against `on` against `oracle`, as paired runs.
5. **Spend checks.** Expected volume is under 20,000 invocations and well
   under 400,000 GB-s, versus free limits of 1M requests and 400,000
   GB-s. Check Cost Explorer at the end of every AWS day.

**Acceptance criteria.**
- Deployed from `sam deploy` with no console clicks. The function URL
  rejects unsigned requests (tested). `make infra-down` removes all of
  it.
- IAM was reviewed against the policy text: no `*` actions or resources
  except where AWS requires them, and that is documented.
- The budget is created and its alert confirmed. Spend reads `$0.00` in
  Cost Explorer at teardown.
- A round-trip-time report with a reproducing script. The results files
  are committed under `docs/results/remote/` and the registry keys are
  kind `snapshot`: CI has no AWS access.
- Simulated and live speedups with remote tools are reported against
  their ceilings, with CIs, **whatever they show**.

**Risks.**
- **Money.**
  - Mitigations: IAM auth, the concurrency cap, the budget alert,
    teardown, and a daily check.
  - Residual risk: data transfer and CloudWatch beyond their free
    allowances. The volume is tiny, but the alert covers it.
  - New accounts may not allow reserved concurrency. If so, rely on IAM
    auth.
- **Account access.** It needs your account and your `aws configure`.
  If unavailable, item 2 shrinks to a local HTTP server with injected
  latency, and the report says so.
- **Gate G3 under Option A:** remote calls are E2. The taint rule then
  refuses arguments copied from tool output. Hit rates may be low, and
  that is itself a finding.
- **Variance:** home-network round-trip times vary, so record the time
  of day and network.

**Effort.** 2.5 days:
- 1 day for the function, SAM, IAM and budget;
- 0.5 day for the HTTP upstream;
- 1 day for measurement and analysis.

---

## 4. Related-work update: agent security and gateways (1 day)

**Hypothesis.** Lookahead's position holds against current work:
- information-flow control and capability systems for agents;
- prompt-injection defences;
- MCP security studies and MCP gateways and proxies.

Its distinct piece is **speculation as a new exfiltration channel**, and
gating it at the protocol layer.

**Experiment.**
1. **Open each source** (arXiv abstract page, the publisher's page, or
   the product's documentation) and record the date it was checked.
   Nothing is cited from memory.
   - Candidates to *check*, not yet cited:
     - CaMeL (prompt-injection defence by design);
     - FIDES and other information-flow-control approaches for agents;
     - AgentDojo and other injection benchmarks;
     - Progent-style privilege control;
     - MCP security audits and tool-poisoning studies;
     - MCP gateway and proxy products and open-source projects.
   - Any I cannot verify is dropped.
2. **Re-check the existing seven speculation papers** for revisions since
   2026-12-11.
3. **For each work, one row:** what it defends or speeds up; its threat
   model; whether it considers speculative or early execution; how
   Lookahead differs.
4. **Update** `docs/related_work.md` and paper section 8.

**Acceptance criteria.**
- Every citation has its URL and the date it was checked.
- Quoted figures come from the source itself.
- Mismatches with the PRD or the earlier docs are logged in CORRECTIONS.
- No "first" claim without a recorded literature search.

**Risks.**
- **A close prior work exists**, for example a gateway that already
  gates speculative calls. Then the contribution is restated honestly.
- **Product pages change.** Archive the date checked.

**Effort.** 1 day.

---

## Day 10: integration (buffer)

- New registry keys for items 1–3. Paper sections 5, 6 and 8 updated
  from the registry.
- `make reproduce` and the traceability tests green, and README limits
  revised.
- ADRs 0030–0032, PROGRESS and CHANGELOG. Release 0.2.0 only if you ask
  for one.

## Not in this plan

- Any change to the effect lattice or the taint rule (gate G1).
- Verified-sandbox speculation for UNKNOWN commands (roadmap upgrade 1).
  It changes the safety model and needs its own approval.
- Paid AWS features: Provisioned Concurrency, NAT, API Gateway or
  Budgets Reports.
