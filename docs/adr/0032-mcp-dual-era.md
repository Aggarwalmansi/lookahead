# 0032. Serve and consume both MCP protocol eras (2026-07-28 and the handshake)

- Status: accepted
- Date: 2026-12-17

## Context

MCP revision 2026-07-28 makes the protocol stateless (SEP-2575, SEP-2322, SEP-2549):

- there is no `initialize` handshake: every request carries its protocol version,
  client capabilities and client info under reserved `_meta` keys;
- `server/discover` is mandatory for servers;
- results carry `resultType`, and the cacheable results (`server/discover`, the four
  list methods, `resources/read`) carry `ttlMs` and `cacheScope`;
- `ping`, protocol sessions and `Mcp-Session-Id` are gone;
- tool-list changes are delivered on a `subscriptions/listen` stream, not as an
  unsolicited notification;
- server-to-client requests are replaced by multi round-trip requests (MRTR): a
  `tools/call` may answer `input_required`, and the client retries with
  `inputResponses` and `requestState`;
- an unknown version gets `UnsupportedProtocolVersionError` (-32022).

The spec defines a "dual-era" server that serves both: an `initialize` request selects
the legacy semantics for the stdio process, and a request with modern `_meta` is
served statelessly. A dual-era client probes `server/discover` and falls back to
`initialize` on any other error or silence.

The gateway sits between an agent and its upstream servers, so both of its sides are
affected. Clients built for 2025-11-25 (and Claude Code, whose version is not yet
verified) still do the handshake, and so do most published upstream servers.

v0.1 pinned `mcp>=1.20,<2`, which knows protocol versions up to 2025-11-25. `mcp`
2.3.0 (MIT) implements 2026-07-28 and the handshake era in one runner.

## Options

1. **Stay on 2025-11-25.** No work, but 2026-07-28-only clients and upstreams cannot
   use the gateway.
2. **Two gateways, one per era.** Simple per process, but the agent's config must
   pick one, and an upstream's era is unknown until probed.
3. **Dual-era on both sides, on `mcp` 2.3.** The SDK's runner decides the agent's
   era from its first request; the SDK's `Client` in `auto` mode probes each
   upstream and falls back.

## Decision

Option 3, with `mcp>=2.3,<2.4`.

**Agent side** (`gateway/server.py`):

- The low-level `Server` is built with handlers for `tools/list`, `tools/call` and
  `subscriptions/listen` (`ListenHandler` over an `InMemorySubscriptionBus`). The
  SDK serves `server/discover`, stamps `resultType` and the gateway's own
  `serverInfo`, and answers unknown versions with -32022.
- `tools/list` carries `ttlMs: 0`, `cacheScope: "private"`. The aggregated list can
  change whenever an upstream's does, so a client should refetch, never cache it.
- A tool-list change from an upstream is published on the bus (2026-07-28 listen
  streams) and sent as `notifications/tools/list_changed` to the latest
  handshake-era session.
- MRTR: an upstream's `input_required` result is relayed to a 2026-07-28 agent.
  The agent's retry, recognised by `inputResponses` or `requestState`, goes straight
  to the upstream, bypassing the engine: it is not a new call to predict, speculate
  or serve from a speculation. A handshake-era agent cannot answer `input_required`,
  so it gets a tool error naming the reason.
- The upstream's `serverInfo` stamp is dropped from relayed results; the agent sees
  the gateway's. Everything else in the result is relayed unchanged.
- The agent's protocol version is recorded in `status()` (`client_protocol`), and so
  in the session metrics file. A real Claude Code session will show which era it
  speaks.

**Upstream side** (`gateway/upstream.py`):

- `Client(stdio_client(...), mode="auto", cache=None)`. `auto` probes
  `server/discover` and falls back to the handshake. The gateway relays, so the
  client-side response cache is off.
- Tool-list changes: from a modern upstream on a `subscriptions/listen` stream,
  from a legacy one as a notification. Both trigger a refetch.
- Calls use the session-level `call_tool(..., allow_input_required=True)`, not
  `Client.call_tool`, which would try to answer the input requests itself.
- **Speculation never asks for input.** A speculative call that gets
  `input_required` raises `SpeculationRefused` and is squashed; a speculative call
  with a continuation is refused outright.
- Health is judged by request-level failures (breaker, restart on transport
  failure). Nothing pings.

## Consequences

- The gateway works with 2026-07-28 clients and upstreams and with handshake-era
  ones, in any mix, from one process. The integration suite runs every
  conformance test once per era, checks the 2026-07-28 surface on the raw wire, and
  checks fallback against a handshake-only upstream written to the raw wire.
- **What `server/discover` lists.** `supportedVersions` lists only `2026-07-28`, as
  the SDK derives it. The handshake versions are not usable with per-request
  `_meta`, so listing them would invite a client to send a version the stateless
  path rejects; a dual-era client reaches them through `initialize`. The -32022
  error's `supported` list is the SDK's as well and also names only the modern
  version, although the spec's example lists both eras. This was the plan's
  criterion "server/discover lists both versions"; see `docs/CORRECTIONS.md`.
- **What the gateway advertises upstream.** It declares no sampling, elicitation or
  roots capabilities to upstreams, as in v0.1, so an upstream will not send it
  those input requests. A `requestState`-only round trip is relayed.
- **The SDK is a major version with a provisional surface** (its middleware and
  context types are marked as subject to change in 2.x minors). The pin is to 2.3.x.
- `httpx` became an explicit dependency: the benchmark's LLM client used it, and it
  arrived only through `mcp` 1.x before.
- The engine is unchanged. The shadow replay and the security suite do not touch the
  MCP SDK; they were rerun to confirm that (`docs/results/checks/`).
- **Overhead.** On the same machine in the same session
  (`docs/results/checks/gateway_overhead_ab.json`), 2.3 adds less latency on a miss
  than 1.30 and about 2 MB of memory without the predictor. With the predictor, both
  SDKs read about 171–175 MB, above the PRD's 150 MB budget and above the 125 MB of
  the committed December 1 run. That gap is not from the SDK; the published numbers
  were left as they are (see `docs/PROGRESS.md`).
  *Correction, 2026-12-24:* the two SDKs ran on different Python versions, and the
  memory metric was unreliable, so this bullet supports no comparison between them
  (CORRECTIONS 67, 68).
- Streamable HTTP is still not served (PRD 10.1 lists it as optional; ADR 0020).
  When it is, `Mcp-Method` and `Mcp-Name` headers and -32020 `HeaderMismatch` will
  apply.
