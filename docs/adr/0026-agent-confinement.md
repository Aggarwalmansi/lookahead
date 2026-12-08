# ADR 0026: Confine the reference agent's commands (macOS sandbox-exec)

- Status: accepted
- Date: 2026-12-08
- PRD: Sections 13.1, 7.4; CLAUDE.md privacy rules

## Context

mini-swe-agent runs model-chosen shell commands with the user's full
permissions; upstream it is normally run inside Docker. On day 12 the
first confinement-free recordings ran on the owner's machine:
- In `click-1` (qwen/qwen3.8-27b), the model read the username from
  `ls -la` output.
- It then listed the home folder, ran `find /` and `grep -r` over it, and
  printed the first 30 lines of another project's `pyproject.toml`.
- All of that output went to the LLM provider in the following prompts.
  No `.env` or secrets file was read.

The same run also broke the replay guard: a `grep` over the home folder
found the engine's own sandbox copies, which exist only when the engine
runs. A task's world must be closed for record and replay to work, and
for privacy.

## Options

1. **Docker** (as upstream). This gives the strongest isolation. But the
   daemon was not running on the build machine, and each repo would need
   an image built.
2. **Move the bench outside the home folder, with an empty `HOME`.** This
   is cheap, but `find /` and absolute paths still reach the user's files.
   It is not confinement.
3. **macOS `sandbox-exec`** around every command. It is built in, adds no
   dependency and costs milliseconds. Apple deprecates the tool, but it
   ships and works.

## Decision

Option 3, chosen by the owner on day 12 (`agent/confine.py`).

**What a command may do.**
- It may read file contents (which includes listing directories) only
  inside:
  - its working directory (the repo, or the engine's sandbox copy);
  - the agent's own `HOME` and `TMPDIR` (per task, under `data/bench/agent/`);
  - the Python installation behind the repo's `.venv`;
  - for a sandbox copy, the repo's `.venv`.

  Everything else under `/Users`, `/Volumes`, `/private/tmp`,
  `/private/var/folders` and `/private/var/root` is denied. System
  directories stay readable, and so does file metadata.
- It may write only in its working directory, `HOME` and `TMPDIR`.
- It has no network access.
- Python's `random` is seeded with 0 at interpreter start-up, through a
  `sitecustomize.py` in the agent's `HOME` that is put on `PYTHONPATH`.
  Models write unseeded `random` scripts. Without the seed, their output,
  and so every later prompt, differs between the recording and a replay
  (CORRECTIONS 51). This plays the role `PYTHONHASHSEED` plays for
  hashing.

**Where it applies.**
- The same confinement applies to real and speculative runs (a
  `LocalTools` command wrapper), so a command sees the same world on
  every path.
- `lookahead.bench.run` refuses to run where `sandbox-exec` is missing.
  There is no unconfined mode.
- The affected recordings, LTF files and result rows were deleted, and
  the tasks were re-recorded confined.

## Consequences

- An escaping command now prints `Operation not permitted`. That is the
  same bytes in every configuration, so replays still match. Tests check
  that reads, writes and network outside are blocked, and that a confined
  speculative replay still gives identical prompts.
- The benchmark is macOS-only until a Linux equivalent (bubblewrap) or
  Docker is added. CI runs the agent's unit and toy-repo tests
  unconfined. They touch only temporary directories, and the
  confinement tests skip off macOS.
- Day 13's security suite (canary HTTP server) must allow exactly its
  canary port, because the profile denies all network.
