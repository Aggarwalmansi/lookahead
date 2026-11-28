# `lookahead.cachelens`: prompt-cache analyzer

**Purpose.** PRD Section 11: measure the prompt-cache hit rate, find what
breaks the cached prefix, and price the loss. Design: ADR 0015.

## Public API

| Module | API |
| --- | --- |
| `pricing` | `load_pricing(path=pricing.yaml) -> Pricing` (`lookup(model)`, `label`), `call_cost(llm_call, pricing, on=None)`, `ModelPrice.prices(prompt_tokens, on)` |
| `radix` | `approx_tokens(text)`, `Segment`, `blockify(segments) -> PromptBlocks`, `RadixTree` (`insert`, `longest`, `refresh`) |
| `providers` | `AnthropicPolicy(breakpoint_segments, ttl_s, min_tokens)`, `openai_policy(ttl_s, legacy)`, `gemini_policy(ttl_s, min_tokens)`; all have `lookup(prompt, now)` and `insert(prompt, now)` |
| `breakers` | `classify(prev, cur, index, ttl_s, price)`, `audit_prompts(prompts)`, `Breaker`, `is_volatile_change` (prefix level) |
| `usage` | `audit_session(session, pricing) -> CacheAudit`, `audit_sessions` (usage level) |

CLI: `lookahead cache audit [--since] [--project] [--ltf] [--json]`. The
profile report includes the same usage-level summary.

## Invariants

- Every price comes from `pricing.yaml`, which gives each entry a
  `source_url` and a `verified_on` date. An unknown model is never priced.
- Token counts are estimates: a local regex tokenizer, with no network.
- Prompt text exists only in memory during prefix-level analysis; nothing
  here writes content.
- A stable append-only conversation within the TTL produces zero breaks.
  This is a property test, along with 100% detection of the 5 planted
  breaker types.
