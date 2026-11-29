# ADR 0019: Engine as a synchronous state machine with an asyncio runner; warm sandbox

- Status: accepted
- Date: 2026-11-29
- PRD: Sections 3 (key design rule), 9.1, 9.5, 9.7

## Context

The same engine must run in the gateway (real time, real processes), the
simulator (virtual time) and the property tests (every interleaving
reachable on demand). PRD 9.5 describes asyncio tasks.

## Options

1. Engine logic inside asyncio tasks.
2. A synchronous state machine that only decides, and a thin runner that
   performs the work.

## Decision

**Option 2** (`engine.engine`, `engine.aio`).

**The engine's interface.** The engine exposes `on_call`, `resolve`,
`on_result`, `ready`, `begin`, `finish`, `fail`, `on_fs_event`,
`end_turn` and `timed_out`. It never awaits, sleeps or spawns anything.

**The property test** plays the runner, so every ordering of start, read,
finish, real call, edit and watcher event can be generated.

**`Runner`, the asyncio runner:**
- runs tools in worker threads;
- runs one E1 job at a time per sandbox;
- marshals watcher events onto the loop;
- calls the engine only from the loop thread.

**Built-in tools** (`engine.executor`): `read_file`, `list_dir`,
`search_text`, `git_status`, `git_diff`, `git_log` and `run_tests`.
- `search_text` uses `rg --sort path`, so output order is deterministic.
- git runs with `SPECULATIVE_ENV`.
- They are registered as server `lookahead` (package `lookahead-agent`) in
  the effect registry.

**Sandbox** (`engine.sandbox`):
- **Which files.** One warm copy per session of the files `git ls-files
  -co --exclude-standard` lists, which is PRD 9.7's "tracked plus
  untracked-but-unignored". `.venv`, `venv` and `node_modules` are
  symlinked, not copied.
- **Speed.** On this repo the first sync took 75 ms and an incremental one
  22 ms.
- **Run environment:**
  - `PYTHONDONTWRITEBYTECODE=1`, because coarse source mtimes would make
    `.pyc` caches racy;
  - `UV_NO_SYNC=1`, so `uv run` never installs into the linked, real venv;
  - `PYTHONPATH` pointed at the sandbox copies of the repo paths that
    editable-install `.pth` files name. Otherwise the tests would import
    the real repo, not the copy.
- **Limits.** `nice +10`, `RLIMIT_CPU`, `RLIMIT_NOFILE` and its own
  process group. A timeout sends SIGTERM, then SIGKILL after 2 s.

## Consequences

**Overhead** (`docs/engine/overhead.md`, measured on this repo):
- miss path: 0.19 ms p50 and 0.38 ms p99;
- hit path: 0.06 ms p99.

**What the sandbox does not contain.**
- Tests can still write outside the sandbox through absolute paths, and
  reach the network. E1 is "hermetic" only as far as the repo is
  concerned.
- `npm test` may write caches into the linked `node_modules`.

**Day 10's gateway** wraps `Runner.call` behind MCP.
