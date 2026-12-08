# Free LLM tiers for the reference agent (PRD 13.2)

Read on **2026-12-08** from each provider's own documentation. None of the
pages showed a "last updated" date. Numbers are copied as the pages state
them; "not stated" means the page gives no number. These are the providers
`src/lookahead/agent/providers.yaml` configures. The client-side rate
limiter enforces the stated numbers and falls back on the provider's own
`429` + `retry-after` where a number is not stated.

| Provider | OpenAI-compatible base URL | Free? | Source |
| --- | --- | --- | --- |
| Groq | `https://api.groq.com/openai/v1` | Free plan | console.groq.com/docs/rate-limits, /docs/openai |
| Cerebras | `https://api.cerebras.ai/v1` | **No permanent free tier**: a Free Trial of $5 credits that expire 30 days after they are granted | inference-docs.cerebras.ai/support/rate-limits, /resources/openai |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai/` | Free tier | aistudio.google.com/docs/rate-limits, /docs/openai (redirects from ai.google.dev) |
| OpenRouter | `https://openrouter.ai/api/v1` | `:free` model variants | openrouter.ai/docs/api-reference/limits, /docs/quickstart |
| Ollama (local) | `http://127.0.0.1:11434/v1` | Local, no network egress | — |

## Groq

The rate-limit page has two tabs, "Free Plan Limits" and "Developer Plan
Limits". Only one table could be read, and the page text says "the limits
shown below are the base limits for the Developer plan". **The Free Plan
numbers could not be read.** The configured caps are the table below, which
is an upper bound; real free-plan 429s are honoured.

| Model | RPM | RPD | TPM | TPD |
| --- | --- | --- | --- | --- |
| openai/gpt-oss-120b | 30 | 1K | 8K | 200K |
| openai/gpt-oss-20b | 30 | 1K | 8K | 200K |
| qwen/qwen3.8-27b | 30 | 1K | 8K | 200K |

**Confirmed for this account by response headers (2026-12-08)**, from one
call to `openai/gpt-oss-120b`:
- `x-ratelimit-limit-requests: 1000` (requests per day);
- `x-ratelimit-limit-tokens: 8000` (tokens per minute).

These equal the table above, so the free plan of this account has the same
RPD and TPM for this model. With an 8K-token minute, every agent step
after the first few waits about 60 s, because each request carries the
whole history plus room for the reply. A 30-step recording takes about
30 minutes of wall time, although the model itself answers in seconds.
Recordings store the model's own latency, not the waiting, and replays
wait only that.

Limits apply per organisation. Groq's `x-ratelimit-limit-requests` header
"always refers to Requests Per Day". The client keeps these headers on every
completion.

## Cerebras (Free Trial)

| Model | RPM | Uncached TPM | Total TPM | TPH | TPD |
| --- | --- | --- | --- | --- | --- |
| gpt-oss-120b | 5 | 30K | 90K | 1M | 1M |
| qwen-3.8-27b | 300 | 150K | 750K (temporarily raised from 450K) | N/A | N/A |

Requests per hour and per day: not stated. Context length: not stated.

## Gemini

Per-model free RPM/TPM/RPD for the text models (Flash, Flash-Lite, Pro) are
**not stated** on the page: "Limits vary depending on the specific model",
and they are shown in the AI Studio dashboard. The page also says "Specified
rate limits are not guaranteed". RPD resets at midnight Pacific time, and
limits apply per project.

**Observed for this account (2026-12-08, about 10:15–10:45 UTC).** The
models endpoint (`/v1beta/openai/models`) lists `gemini-3.8-flash`,
`gemini-3.7-flash`, `gemini-3.5-flash` and others. During this window:
- `gemini-3.8-flash` and `gemini-3.7-flash` answered HTTP 503 ("This model
  is currently experiencing high demand"), or timed out;
- `gemini-2.5-flash` answered 404 ("no longer available to new users");
- `gemini-3.5-flash` answered. It is a thinking model: with
  `max_tokens: 20` it returned no text (`finish_reason: length`).

No rate-limit headers came back on its responses.

**The free tier allows 20 requests per day per model.** After 13
successful `gemini-3.5-flash` calls (and retried 429/503s), every request
was refused with HTTP 429:
- quota metric `generate_content_free_tier_requests`, limit 20;
- quota id `GenerateRequestsPerDayPerProjectPerModel-FreeTier`;
- the quota named the model `gemini-3.6-flash`, so `gemini-3.5-flash`
  appears to be served by it;
- `google.rpc.RetryInfo.retryDelay` was 74238 s.

Gemini sends no `retry-after` header. The client now reads `retryDelay`
from the body, so a day-long quota moves the chain on at once. A 30-step
recording needs up to 30 requests, so this tier cannot record a
workbench task. `providers.yaml` sets `rpd: 20`.

## OpenRouter (`:free` models)

| Credits ever purchased | Requests/minute | Requests/day |
| --- | --- | --- |
| Less than 10 | 20 | 50 |
| At least 10 | 20 | 1000 |

The page lists no per-model limits and does not say which models are free.

**Observed for this account (2026-12-08).**
- `GET /api/v1/key` reported `limit: 0`, `usage: 0` and
  `is_free_tier: true`. The key was created with a credit limit of 0 and
  the account holds no credits, so it cannot spend money.
- `openai/gpt-oss-120b:free` answered 404: "This model is unavailable for
  free".
- `GET /api/v1/models` listed 11 `:free` ids priced at 0. Among them,
  `nvidia/nemotron-3-ultra-550b-a55b:free` answered with a well-formed
  action, and `google/gemma-4-31b-it:free` answered 429.
- `providers.yaml` marks OpenRouter `free_only: true`. The client refuses
  to send any model id that does not end in `:free`.

## What this means for recording (open question PRD 19.2 #3)

- A baseline recording uses one model throughout (PRD 13.2). Agent prompts
  grow with the history, and a 40-step run can exceed 8K tokens per request.
  Groq's 8K TPM (as read above) then rejects the request outright, whatever
  the waiting.
- Cerebras `qwen-3.8-27b` has room (150K uncached TPM), but its tier is a
  30-day trial, not free indefinitely.
- Which provider recorded each task is in the recording header and in every
  LTF session (`provider`, `model`).
