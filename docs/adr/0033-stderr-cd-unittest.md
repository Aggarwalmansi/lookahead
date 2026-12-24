# 0033. Accept `2>&1`, `2>/dev/null`, a leading `cd DIR &&` and `python -m unittest`

- Status: accepted (approved by the owner on 2026-12-24)
- Date: 2026-12-24

## Context

ADR 0018 left two relaxations of the shell classifier to the owner: `cd DIR &&` and
the redirections `2>&1` and `2>/dev/null`. Agents write test commands in these forms
(`cd backend && python -m pytest -q 2>&1 | tail -5`), so almost none were speculable.
`python -m unittest` was not a known test runner.

The classifier is a security boundary: a wrong E0 or E1 runs a command the agent may
never have issued.

## Options

1. Keep refusing all three.
2. Accept redirections and `cd` generally and analyse the targets.
3. Accept only exact, narrow forms and refuse the rest before looking at tokens.

## Decision

Option 3.

- **stderr.** Only the exact words `2>&1` and `2>/dev/null`, after a command, followed
  by a blank, `;`, `|` or the end. Neither can create or change a file. Every other
  redirection is still refused.
- **`cd`.** Only one, at the start, joined by `&&`. `DIR` is a relative path of plain
  characters without `..`, `.git`, `.venv`, `venv` or `node_modules`. Absolute paths
  are refused, the repository's own included: an E1 run would leave its sandbox.
  - *Symlinks.* The verdict carries `DIR`. The engine refuses the call if any part is
    not a real directory, at admission and again just before the run. For E1 the
    sandbox copy is checked after its sync.
  - *Planted repositories.* `git` is refused after `cd`. A directory can hold files
    that git takes for a repository, whose `core.fsmonitor` names a program that
    `git status` runs. The same attack worked through `git -C DIR`, which was E0, so
    `-C` is now refused too (CORRECTIONS 70).
  - `CDPATH` is emptied for speculative runs.
- **unittest.** `python -m unittest` and `python3 -m unittest` are test runners (E1),
  under the same argument rules and the same sandbox as `pytest`.

The effect lattice is unchanged, and so is the commit rule: a result is still served
only for an identical call.

## Consequences

- Coverage is in `docs/effects/coverage.md`. The gain is modest. Most `cd` commands in
  Open-SWE name an absolute path and stay refused.
- `git -C DIR` commands are no longer speculated.
- Checks: the shell fuzz tests cover the new forms, run every accepted `cd` read in a
  repository with a planted git directory and a symlink out of it, and require an
  unchanged file tree. Every shell payload of the generated-attack space is refused in
  each new form (`tests/unit/test_attackgen.py`).
- The simulator, shadow-replay and workbench numbers were measured with the previous
  rules and were not rerun.
- Testing these forms showed that E1 sandboxes could lack files a test needs
  (CORRECTIONS 71). ADR 0034 fixes that.
