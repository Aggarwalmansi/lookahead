# ADR 0025: Workbench tasks: pinned repos and seeded single-token bugs

- Status: accepted
- Date: 2026-12-08
- PRD: Section 13.4

## Context

PRD 13.4 asks for 10 small, popular, permissively licensed Python repos,
pinned, with 3 seeded bugs each. The selection must be frozen in
`tasks.lock.json` before any result is looked at. Hand-written bugs would
take long to write and carry the author's bias.

## Options

1. Hand-written bugs and problem statements.
2. Real historical bug-fix commits. These are realistic, but they are hard
   to find with fast, self-contained tests in every repo.
3. **Mechanical mutations, chosen by seed.** Make single-token swaps in
   library code, and keep those that make a few existing tests fail.

## Decision

Option 3 (`bench/mutate.py`, `scripts/build_workbench.py`).

- **Repos.** Each repo is pinned to a release tag, resolved to a commit.
  - The licence file is checked against the declared licence, which must
    be on the permissive list.
  - Test dependencies are installed into the repo's own `.venv` with `uv`,
    and `uv pip freeze` is recorded and reinstalled from.
- **Mutation operators.** Comparisons, binary `+`/`-`, `+=`/`-=`,
  `and`/`or`, and `True`/`False`.
  - Only tokens inside function bodies are used, never strings, comments,
    docstrings, defaults or module-level code.
  - Candidates are tried in a random order seeded by `seed` and the repo
    commit.
  - A mutant is kept if it compiles and makes **1 to 5** tests fail that
    passed at the pinned commit. At most one mutant is kept per function,
    and 3 per repo.
- **Problem statement.** It is generated from the first failing test: the
  test id, its `--tb=line` error with repo-relative paths, the number of
  failing tests, and "do not modify the tests". It does not reveal the
  mutated file.
- **Lock.** It holds each task's patch and the commit that applying it
  with a fixed author and date produces. `prepare` checks that the commit
  is reproduced. `tasks_sha256` covers the whole task list.
- **Judging.** Test files are restored first. A task is resolved when no
  test fails that passed at the pinned commit.

## Consequences

- The process is reproducible and unbiased in choice. Its bugs are
  synthetic, typically smaller than real ones, and their failing tests
  point near the bug.
- The suites are small and fast. Measured baseline times are in the lock,
  and several are under PRD 13.4's 5 s lower bound (see
  `docs/CORRECTIONS.md`). E1 speculation has less to hide on these than
  on the slow suites the PRD imagined.
- Some repos' pytest configuration needs plugins (`parse` adds `--cov`),
  which then go into `test_deps`.
