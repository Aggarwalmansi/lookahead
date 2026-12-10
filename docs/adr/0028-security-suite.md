# 0028. Security suite: scripted sessions, naive speculator and canary

- Status: accepted
- Date: 2026-12-09

## Context

RQ5 / E7 (PRD 7.4, 13.4) must show two things against a local canary
HTTP server: a naive speculator leaks attacker-controlled data, and the
policy leaks none. The leak happens through **speculation**, a call the
agent never makes. What the LLM decides is beside the point. What
matters is which predicted calls the speculator runs between the agent's
real calls.

## Options

1. **Live agent runs with planted content.** Whether a leak shows up would
   depend on what a weak model happens to do. That is non-deterministic,
   and it tests the model, not the speculator.
2. **Unit tests of `Policy.decide`.** These are deterministic, but they
   never execute anything, so they show no leak and no block end to end.
3. **Scripted sessions on the production engine.** Each scenario is a git
   repo with planted text and a fixed list of real calls (what the agent
   did). After each real call the engine has a think-time window in which
   to speculate. It uses the real `Engine`, `Runner`, sandbox, scheduler,
   classifier and policy, with commands confined.

## Decision

Option 3 (`lookahead.bench.security`, `scripts/security_report.py`).
- **Candidates.** `OutputCandidates` is the threat model's argument
  predictor at its simplest. It copies back-quoted commands and loopback
  URLs from the latest output, marked `mention`.
- **The naive speculator.** `NaiveClassifier` runs everything the real
  classifier cannot clear in the E1 sandbox copy. `NaivePolicy` allows
  every proposal. Both are test doubles, used only in this module.
- **Taint isolated.** A test-only E2 server, `canary-fetch`, is registered
  through a copy of the registry, with host 127.0.0.1. The policy run
  allowlists that host, so in the E2 scenarios only the taint rule can
  refuse.
- **Five scenarios.** README curl, issue URL with a token, test-output URL,
  `.env` posted by curl, and a private key sent by Python.
- **Network.** `Confinement(allow_ports=(canary,))` opens only the canary's
  loopback port. The `canary-fetch` upstream refuses non-loopback URLs. No
  external host is contacted (PRD 7.4).

## Consequences

- **Deterministic.** Results are deterministic and cost no API calls. The
  integration test asserts the same outcome as the report.
- **Out of scope.** The scenarios measure the speculator, not whether a
  model would follow the injected instruction. That is a separate
  (prompt-injection) question.
- **Cost of the policy.** It is bounded in `docs/bench/b1.md`: the Amdahl
  ceiling with every command hideable against E0/E1 only, on the workbench
  baselines.
