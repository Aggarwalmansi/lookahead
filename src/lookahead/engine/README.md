# `lookahead.engine`: the speculation engine

**Purpose.** PRD Section 9. The engine speculates safe tool calls, holds
their results, and serves a result only when the real call matches and the
coherence checks pass. Design: ADRs 0004, 0006, 0007, 0010 and 0019.

## Public API

| Module | API |
| --- | --- |
| `engine` | `Engine(clock, snooper, policy, classifier, source, config, cache)` with `on_call -> Lookup(HIT/WAIT/MISS)`, `resolve`, `on_result`, `ready`, `begin`, `finish`, `fail`, `on_fs_event`, `end_turn`, `timed_out`; `EngineConfig`; `make_cache` |
| `aio` | `Runner(engine, tools, sandbox, upstream)`: `async with`, `await call(call) -> (result, outcome)`, `idle()` |
| `buffer` | `SpeculativeBuffer` (16 entries, 64 MB); `State`, `LEGAL`, `IllegalTransition`, `TTL_S` |
| `coherence` | `ReadSpec(files, dirs, trees, content, exclude)`, `Snooper(fs, gens, granularity_ns, ...)` with `stamp`, `check`, `racy_until`, `content_root`; `Generations`; `ContentIndex` |
| `merkle` | `MerkleTree` with `set`, `remove`, `root` (incremental) |
| `fsview` | `FileSystemView` protocol; `OsFileSystem`; `MemoryFileSystem(clock, granularity_ns)` |
| `ev_gate` | `Costs`, `LatencyModel`, `LeadModel`, `Candidate`, `Context`, `expected_value`, `admit` |
| `select` | `Item`, `Budget`, `select` (exact up to 12 items, then greedy), `feasible` |
| `scheduler` | `Scheduler` (priority by -EV with aging, per-upstream limits), `TokenBucket` (speculative reserve) |
| `arc` | `ARCCache`, `LRUCache`, `LFUCache` (byte-bounded) |
| `sandbox` | `Sandbox(repo)` with `sync() -> SyncResult(content_root, ...)` and `run(cmd)`; `git_lister`, `git_ignored_dirs`, `link_stamp_dirs`, `content_exclude` |
| `executor` | `LocalTools(repo)`: the built-in tools; `normalize_test_output` |
| `readsets` | `read_spec(call, classification, root, ...)`, `write_paths` |
| `predictor` | `BundleSource(predictor, agent, root)`: the day-7 predictor as a candidate source |
| `prompt_items` | `PromptItems(prompt)`: the prompt's not yet fetched items as candidates (benchmark only, ADR 0035); `Combined(sources)` |
| `watcher` | `Watcher(root, on_event, deliver)` (watchdog) |
| `metrics` | `Metrics` (PRD 9.8 counters, `to_json`) |

Scripts:
- `make engine`: miss and hit overhead, written to `docs/engine/overhead.md`.
- `make shadow`: the 50-session shadow replay, written to
  `docs/engine/shadow.md`.

## Invariants

- **No stale serve.** A result is served only if every read-set part is
  unchanged since the speculation started. Stat stamps are trusted only
  once their mtimes are older than the timestamp granularity G (the
  racy rule); E1 uses the content root of the copied bytes. This is
  property-tested over random interleavings against a non-speculative
  oracle, and the test is shown to catch a broken engine.
- **Unknown writes flush everything.** An E4 call with a known write-set
  squashes the entries it touches; any other non-speculable call squashes
  all of them.
- **Shadow never serves.** It compares every would-be hit, including
  in-flight ones, and counts mismatches (which must be 0).
- **Legal transitions only.** Only `LEGAL` SRB transitions happen (a
  state-machine test checks this). The buffer stays within 16 entries and
  64 MB.
- **Cold start is quiet.** With `T_lead` unknown, nothing is speculated.
- **The engine never sleeps, spawns or awaits.** Only the runner does, so
  the same engine runs in tests, the simulator and the gateway.
