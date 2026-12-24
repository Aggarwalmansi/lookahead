# 0034. Never use an incomplete sandbox copy

- Status: accepted (approved by the owner on 2026-12-24)
- Date: 2026-12-24

## Context

E1 calls run in a copy of the repository. The copy left out git-ignored files, nested
`node_modules` and `.venv` directories, submodules and empty directories. The content
root, which the commit check compares, left out the same paths. So a test that needs
one could fail in the sandbox, pass in the repository, and have the failure served
(CORRECTIONS 71). That breaks the lossless-commit rule (ADR 0004).

## Options

1. Copy everything. Ignored paths can be very large (data sets, builds) and can hold
   secrets.
2. Refuse E1 when the copy would lack something.
3. Document the gap.

## Decision

Option 2.

- **One check, two places.** `coherence.first_uncopied` finds the first repository path
  that is not copied. `Sandbox.sync` calls it before copying; the runner drops the
  speculation (`uncopied` in the squash metrics). The content index calls it too and
  marks its root, so a path that appears after the run blocks serving.
- **What may be missing.** Python, pytest, mypy and ruff caches, `.coverage` and
  `.DS_Store` at any depth; at the top level `.git`, and the dependency directories the
  sandbox links.
- **Commands that notice those.** pytest flags that read an earlier run's state
  (`--lf`, `--ff`, `--nf`, `--sw`, `--cov-append`) are refused. Beside a test runner
  only `cat`, `head`, `tail`, `wc` and non-recursive `grep` are accepted, without globs.
  `run_tests` accepts only a test runner.
- **Special files.** A sandbox no longer tries to read a named pipe, which blocked it.

## Consequences

- Fewer early test runs. A repository with an ignored `.env`, `dist/` or `*.egg-info`
  gets none.
- Not covered: tests that read `.git` themselves, file times or permissions, an earlier
  run's cache through a flag set in a configuration file, or files outside the repository.
- Tests: `tests/unit/test_engine_parts.py` creates each kind of missing path;
  `tests/integration/test_agent_record_replay.py` checks that no wrong result is served
  when the file exists before the run or appears after it.
