# ADR 0024: LLM access: one OpenAI-compatible client, bench-only network egress

- Status: accepted
- Date: 2026-12-08
- PRD: Section 13.2; CLAUDE.md rule 7; open question 19.2 #3

## Context

Recording baselines needs real LLM calls on free tiers, and the workbench
needs repositories from GitHub and packages from PyPI. Until day 11,
Lookahead made no outbound connections: the gateway is stdio-only (day 10
decision). CLAUDE.md requires the owner's approval for any network egress.

## Decision

On day 12 the owner approved egress to LLM APIs, GitHub and PyPI, for
benchmark code only.

- **Client.** `agent/llm.py` is the only module that connects to a model
  provider. It makes one `POST /chat/completions` per step, with no
  streaming, at temperature 0, using `httpx`, which is imported lazily.
  - The providers are Groq, Cerebras, Gemini and OpenRouter, plus local
    Ollama. They are listed in `agent/providers.yaml`, with limits taken
    from the providers' pages (`docs/llm_limits.md`).
  - Keys are read from the environment or `.env`. They are never logged,
    stored or put in URLs.
- **Rate limiter.** It keeps rolling 60 s and 24 h windows of requests and
  tokens per (provider, model) in SQLite (`~/.lookahead/llm_usage.sqlite`).
  - Daily caps therefore hold across runs. A full daily window raises
    `DailyCapReached`, and the chain moves on.
  - Per-minute windows wait instead.
- **Fallback.** On 429/5xx or a network error, the same model is retried
  up to 3 times, honouring a `retry-after` of 90 s or less. After that the
  chain moves to the next target. Providers without a key are skipped. The
  provider and model that answered are recorded per call.
- **Where the network is used.**
  - Cloning and installing happen in `scripts/build_workbench.py` and
    `bench.tasks.prepare`.
  - LLM calls happen only in `bench.run record`.
  - Replays, the gateway, the library and the tests make no network call.
    The client tests use `httpx.MockTransport`.

## Consequences

- Groq's per-minute token cap (8K as read on 2026-12-08) is smaller than a
  long agent prompt. Such a request cannot be served on that model at any
  wait, so recording may need Cerebras or a shorter step limit.
- Cerebras is a 30-day trial, not a permanent free tier. A Cerebras
  recording is still replayable forever.
- Free-tier numbers change. Each recording carries its provider and model,
  and `docs/llm_limits.md` is dated.
