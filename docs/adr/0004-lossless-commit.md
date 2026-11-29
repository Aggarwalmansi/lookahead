# ADR 0004: Lossless commit invariant and coherence via read-set snoop

- Status: accepted
- Date: 2026-11-29
- PRD: Sections 7.3, 9.2, 9.7, 16.1

## Context

A speculative result may replace a real call only if the agent cannot tell
the difference. PRD 7.3 states the invariant:

> Serve `r_s` for `c_a` only if `args_key(c_a) = args_key(c_s)` and
> `v_a(x) = v_s(x)` for every `x` in the read-set `R`.

It also asks for stat-based version stamps, a watcher, a fresh stat at
commit (the "snoop"), and a Merkle tree for E1. Two facts found on day 9
make the bare rule unsound, so this ADR adds to it.

1. **Coarse timestamps.**
   - File systems store mtimes at a granularity G. Linux updates mtimes
     from a jiffy-granular clock; HFS+ stores whole seconds.
   - So a file written twice within G, with the same size, keeps the same
     stamp.
   - The property test found this at once: with the racy-timestamp rule
     removed, it serves a stale read.
2. **Ignored directories.** Walking `.venv` to stamp a whole-tree read
   takes 400 ms on this repo; without it, 12 ms.

## Options

**Racy timestamps.**
1. Trust stat stamps; accept the race.
2. Hash content at stamp and at commit for every file (always sound, but
   slow).
3. git's "racy clean" rule: a stat stamp is trusted only if every stamped
   mtime is at least G older than the moment of stamping. Otherwise wait
   until it is.

**E1 snapshot.**
1. A stat tree over the repo.
2. A content Merkle root of exactly the bytes copied into the sandbox.

## Decision

- **When stamps are taken.** At speculation **start**
  (`Engine.begin`), again at finish, and fresh at commit
  (`Snooper.check`). Any difference squashes the speculation.

- **Stamps of each read-set part** (`engine.coherence`):

  | part | stamp |
  |---|---|
  | file | `(kind, mtime_ns, size, inode, watcher generation)` |
  | directory | its stamp + a hash of its listing |
  | tree | a hash of every path's stat under the root + the subtree generation |
  | E1 content | the content Merkle root of the copied bytes |

- **Racy rule.**
  - `Snooper.racy_until` reports a stamp whose newest mtime plus G is
    later than the stamping time.
  - The engine then defers the job until that time, instead of trusting
    or discarding it.
  - G is 50 ms by default, above Linux's 4–10 ms jiffy. It must be raised
    on HFS+ (1 s) or network file systems.
  - Content stamps are never racy.
  - The argument: if the stamped mtime `m` satisfies `m + G <= t_stamp`,
    any later write sets mtime to a tick of at least `t_stamp - G >= m`.
    The two are equal only if the write falls in m's own tick, which
    ended before `t_stamp`. So any write after the stamp changes it.

- **E1 uses content.**
  - The sandbox copies files and records the SHA-256 of each copied byte
    string. Its Merkle root is the stamp.
  - The commit snoop recomputes the repo's content root with a stat cache
    governed by the same racy rule (`ContentIndex`).
  - The result is served only if the repo's current content equals what
    the tests ran on.
  - The sandbox's own copies are re-verified by content while they are
    racy, so a run that edits its copy is undone on the next sync.

- **Tree stamps skip what cannot matter.**
  - Always skipped: `.git/objects`, because objects are content-addressed
    and every ref is stamped.
  - Also skipped: directories git ignores (`git ls-files -oi
    --directory`). `rg` and `git status/diff/log` never read them. The
    list is recomputed whenever a `.gitignore` or `.git/info/exclude`
    changes; those files are themselves stamped.
  - Shell-command trees skip only `.git/objects`, because a shell command
    may read ignored files.

- **Fences.**
  - An E4 call with a known write-set squashes the entries whose read-set
    it touches.
  - Anything else that is not E0/E1/E2 squashes everything.

- **Watcher.** Watcher events bump generations and squash DONE entries
  early. Correctness never depends on them: the snoop always re-stats.

- **Determinism caveats** (PRD 7.3):
  - E2 results expire after 30 s.
  - `run_tests` output is compared after masking durations, random seeds
    and the sandbox path. This is the declared equivalence for test runs
    (`executor.normalize_test_output`); everything else is compared
    byte-for-byte.
  - Tools with time-dependent output are not registered as E0.

## Consequences

**Evidence.**
- `tests/property/test_engine_coherence.py` runs random interleavings of:
  - agent reads, writes and unknown writes;
  - external edits in the same tick, of the same size, and ABA sequences;
  - watcher events that arrive late or never;
  - speculative jobs that start, read and finish at random points.

  Every served result must equal a non-speculative execution's. It passes
  at 10,000 examples.
- **The test catches real bugs.** Removing the racy rule, or the commit
  snoop, lets Hypothesis find a stale serve (a test pins both mutations).

**Residual assumptions.**
- The file-system clock and the wall clock agree within G.
- Hand edits inside an installed package in a symlinked `.venv` or
  `node_modules` are not seen. E1 stamps the listings of the package
  directories only, which installs and upgrades change.
- An external edit of a `.gitignore` is acted on only when its watcher
  event arrives. Specs stamped in that window use the old ignore list.

**Cost on the hit path.** A file-read hit costs 0.06 ms p99. A tree hit
costs one stat sweep of the non-ignored tree, about 10 ms on this repo. An
E1 hit costs one content-index refresh.
