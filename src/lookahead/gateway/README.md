# `lookahead.gateway`: the speculative MCP gateway

**Purpose.** PRD Section 10. The gateway is one stdio MCP server for the
agent and an MCP client for its stdio servers, with the engine in
between. Design: ADR 0020; both MCP protocol eras: ADR 0032.

## Public API

| Module | API |
| --- | --- |
| `server` | `Gateway(GatewayOptions(project, upstreams, config, builtin, test_command, source, bundle, ...))`, with `serve(read, write)`, `run_stdio()` and `status()`; `run(opts)`; `BUILTIN_TOOLS` |
| `upstream` | `Upstream`, `UpstreamPool` (stdio sessions, restart, breaker, rate limit, hedging, retries); `Continuation`; `result_of`, `call_result`, `is_input_required` |
| `config` | `UpstreamSpec`; `expand` (`${VAR}`, `${VAR:-d}`); `package_identity`; `load_project`, `load_all`, `save_all`; `home()` (`$LOOKAHEAD_HOME` or `~/.lookahead`) |
| `wrap` | `plan_wrap(project, bundle, agent) -> Plan` (with `.diff()`), `apply_wrap`, `unwrap`, `status` |
| `breaker` | `Breaker` (5 failures, then 30 s) |
| `hedging` | `hedged`, `with_retries`, `LatencyTracker`, `TransportError` |
| `ratelimit` | `acquire_real(bucket)` |
| `session_log` | `SessionLog` (LTF per call; metrics snapshot for `lookahead top`) |
| `modes` | `set_mode(value, config, sessions, force)`, `shadow_record` |

CLI:
- `lookahead gateway run | wrap | unwrap | status`
- `lookahead mode off|shadow|on`
- `lookahead top [--once]`

## Invariants

- **Stdio only.** No network listener, and no outbound connections
  beyond the stdio subprocesses the user configured.
- **Both protocol eras.** The agent may speak the 2025-11-25 handshake
  protocol or 2026-07-28 statelessly; the first request decides. Upstreams
  are probed with `server/discover` and fall back to the handshake. Nothing
  pings; failures are judged per request.
- **Speculation never asks for input.** A speculative call that gets
  `input_required` is squashed, and a multi round-trip retry is never
  speculated or served from a speculation.
- **Errors pass through.** Upstream errors are returned verbatim. An
  engine failure falls back to a direct call (fail-open); speculation
  fails closed.
- **Unwrap is exact.** It restores `.mcp.json` byte-for-byte, or refuses
  if the file was edited since wrap.
- **Secrets stay secret.** Secrets in upstream `env` are passed through
  and never logged. `upstreams.toml` is mode 0600, and the session trace
  stores no contents.
- **Prediction is off the critical path.** The predictor runs after the
  reply.
