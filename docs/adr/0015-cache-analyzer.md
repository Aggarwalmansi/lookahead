# 0015. Prompt-cache analyzer: two levels, verified prices, no tokenizer download

- Status: accepted
- Date: 2026-11-29

## Context

PRD 11 asks for a usage-level audit (from provider usage numbers) and a
prefix-level audit (from full prompts with a radix tree of 64-token
blocks), together with provider policy simulation and money lost per
finding. Prices must be verified against the official pages, with dates.

Two facts came out of the real logs and the docs:

- Claude Code writes nearly all of its cache with the **1-hour TTL**. The
  owner's logs show 18,078,802 tokens written at 1 h against 53,892 at
  5 min. A 1-hour write costs 2x the base input price, against 1.25x for
  5 minutes, and expires 12 times later.
- The PRD's tokenizer, `tiktoken`, downloads its BPE files from the network
  the first time it is used. That is product network egress (Section 0
  rule 7).

## Options

1. How to record TTL. (a) Assume 5 minutes. This misprices writes and
   misclassifies breaks during pauses between 5 and 60 minutes. (b) Add an
   optional LTF field holding the 1-hour share of cache writes, read from
   `usage.cache_creation`.
2. Tokens for prefix blocks. (a) `tiktoken`, with network on first use. (b)
   A local regex split, labelled as an estimate. Provider tokenizers differ
   from tiktoken anyway.
3. Breaker causes at usage level. (a) Infer system or tool changes from
   token counts alone, which is guesswork. (b) Use only causes that are
   visible in context (model switch, a compaction event, a gap longer than
   the TTL) and call the rest `unknown`.

## Decision

- 1b: `LLMCall.cache_write_1h_tokens`, which is optional and must not
  exceed `cache_write_tokens`. The Claude Code ingester fills it, and the
  redactor keeps the integer TTL split. Usage-level TTL is 1 hour once a
  session has written any 1-hour entry, otherwise 5 minutes.
- 2b: `cachelens/radix.py` uses a regex tokenizer, and every count it
  produces is labelled an estimate. Blocks are hashed chained, like paged KV
  blocks, and a segment boundary always closes a block, so breakpoints fall
  on block edges.
- 3b: Prefix-level classification runs on the first divergent segment.
  The causes are volatile system value, tool list changed, history
  rewritten, TTL expiry and model switch, plus `system_edited` for a real
  wording change. A volatile value is a changed region that is numeric or
  hex-like, a UUID, or a high-entropy token.
- `pricing.yaml` lists only figures quoted on the providers' pages on
  2026-11-29, each with `source_url` and `verified_on`. It also supports
  prompt-length tiers (Claude Haiku 5.5 above 100k tokens; OpenAI above
  272k) and dated changes (Gemini 4 Carbon from 2026-12-01). Unknown models
  are not priced. The report shows `version+sha256[:8]` of the file.
- Provider policies follow the docs read on 2026-11-29:
  - Anthropic: explicit breakpoints (at most 4), TTL refreshed on a hit,
    and a per-model minimum length.
  - OpenAI: automatic caching above 1,024 tokens, kept at least 30 minutes
    on GPT-5.6+; older models report cached tokens in multiples of 128.
  - Gemini: implicit caching, with a 4,096-token minimum on Gemini 4. Its
    TTL is not documented, so callers must pass one and label it an
    assumption.

## Consequences

- Day-2 LTF files without the new field still validate; their cost falls
  back to 5-minute write prices.
- Breaks caused by system-prompt or tool-list changes show up as `unknown`
  at usage level until prefix-level traces exist (reference agent, day 12).
- `pricing.yaml` must be re-verified before each release. Gemini 4 prices
  double on 2026-12-01, which is already encoded.
