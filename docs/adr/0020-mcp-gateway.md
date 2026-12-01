# ADR 0020: MCP gateway: stdio only, project-scope wrap, fail-open, off-path prediction

- Status: accepted
- Date: 2026-12-01
- PRD: Sections 10, 14.4; open question 19.2 #2

## Context

The gateway is the product: an MCP server to the agent and an MCP client
to the user's servers, with the engine in between. On day 10:

- the owner chose **stdio upstreams only** for v0.1, so Lookahead makes no
  outbound connections (CLAUDE.md hard rule 7);
- config locations had to be verified per agent;
- the overhead budget of PRD 10.5 had to be met.

## Options

**Transport to the agent.** Stdio only, or stdio plus Streamable HTTP on
127.0.0.1.

**What wrap edits.** Claude Code's project `.mcp.json`, or also the
local and user scopes in `~/.claude.json`.

**Tool names.** Expose upstream tools under their own names, or as
`<server>__<tool>`.

**Prediction timing.** Before the reply, or after it.

## Decision

**Server** (`gateway.server`):
- One stdio MCP server named `lookahead`, built on the official SDK
  (`mcp` 1.30, MIT) through its low-level `Server`.
- It offers the 7 built-in tools, plus every upstream tool as
  `<server>__<tool>`. Descriptions, schemas and annotations are passed
  through unchanged, and tools whose full name would exceed Claude Code's
  128-character limit are dropped.
- Upstream `tools/list_changed` notifications are forwarded. Resources
  and prompts are not proxied in v0.1.
- Nothing listens on a network port.

**Upstreams** (`gateway.upstream`):
- Each stdio upstream runs in an owner task, so anyio's rule (the task
  that enters a context exits it) holds across restarts.
- The SDK reports a dead process as `McpError(CONNECTION_CLOSED)`; that
  triggers a restart.
- Upstream errors are returned verbatim.
- Real calls go through, in order:
  - a breaker (5 consecutive failures, then a 30 s cooldown);
  - an optional token bucket (real calls wait, speculation uses only 20%);
  - hedging after p95 (E0/E2 only);
  - up to 3 tries with full-jitter backoff (idempotent only).
- A `tools/list_changed` notification arrives inside the SDK's receive
  loop. Calling `list_tools` there deadlocks, so the refresh runs as a
  task. The deadlock was found by the integration test.

**Wrap** (`gateway.wrap`):
- Edits **Claude Code's project `.mcp.json` only**. Its location and the
  stdio entry format were checked against code.claude.com/docs/en/mcp.
- `~/.claude.json` is not edited, because Claude Code rewrites it itself
  and a byte-exact restore could not be promised.
- Stdio entries move to `~/.lookahead/upstreams.toml` (mode 0600; `${VAR}`
  is expanded at launch, as Claude Code does). HTTP/SSE entries stay.
- The original bytes go to `~/.lookahead/backups/`.
- `unwrap` restores them exactly, but refuses if the file changed since
  wrap (`--force` overrides).
- Cursor, Codex and Cline are refused: their config locations were not
  verified (CORRECTIONS 43).

**Fail-open.** Any engine exception sends the call straight to its tool
or upstream, and the call is counted (`fail_open`).

**Prediction off the critical path.**
- Before the reply, `Engine.on_result(admit=False)` applies fences, shadow
  comparison and caching.
- After the reply is queued, the predictor and admission run in a
  `call_soon` callback (`Engine.predict_next`).

**Observability.**
- Each call is one LTF step in `~/.lookahead/sessions/<id>.ltf.jsonl`
  (new source `lookahead_gateway`), holding hashes, sizes and features
  only, never contents.
- A metrics snapshot, written at most every 0.5 s, feeds `lookahead top`.

**`lookahead mode on`** requires at least one shadow comparison and zero
recorded mismatches, unless `--force`.

## Consequences

**Tool names change.** `mcp__github__x` becomes
`mcp__lookahead__github__x`, and permission rules naming old tools stop
matching. `wrap` says so.

**Overhead.** The SDK's own stdio round trip, against a server that does
no work, is about 2 ms on this machine. Gateway numbers are in
`docs/gateway/overhead.md`.

**Memory.** The day-7 predictor bundle loads a 17 MB LightGBM text model
(about 63 MB in memory) and the M1 tables (about 41 MB). With it, the
gateway is over PRD 10.5's 150 MB; without it, it is under. Shrinking the
models or running the predictor in its own process are the options; this
is open.
