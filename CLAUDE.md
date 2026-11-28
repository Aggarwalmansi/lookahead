# CLAUDE.md — conventions for building Lookahead

`PRD.md` is the single source of truth. Build strictly in the order of PRD
Section 18; a day starts only after the previous day's acceptance criteria pass.

## Hard rules (PRD Section 0)

1. Read the whole PRD before writing code.
2. **Never fabricate a number.** Every metric, figure and table in README, docs
   or paper is produced by a script in `scripts/` from data on disk.
3. Every non-trivial design choice gets an ADR in `docs/adr/NNNN-title.md`
   (context, options, decision, consequences). Template: `docs/adr/0000-template.md`.
4. Free and open source only: no paid APIs/services, no GPU requirement.
   Dependency licences: MIT, BSD, Apache-2.0, MPL-2.0, PSF, ISC. Dataset
   licences go in `data/MANIFEST.json`.
5. Conservative safety: unknown tools are never speculated; shadow mode is the
   default first run.
6. No secrets in the repo. `.env` is gitignored; `.env.example` lists names only.
7. **Ask the human before:** changing the effect lattice (PRD Section 7),
   adding any network egress, or using a dataset whose licence is unclear.
8. If a PRD fact is wrong when checked, verify against the real source, fix the
   code, and log it in `docs/CORRECTIONS.md`.

## Code conventions

- Python 3.11+, `src/` layout, `uv`. Type hints everywhere; `mypy --strict`
  (at least on `ltf/`, `effects/`, `engine/`, `predict/`; currently whole package).
- `ruff` lint + format; `pytest` + `hypothesis`; `pre-commit` runs both.
- Pure functions where possible; I/O behind small interfaces so tests inject fakes.
- All randomness takes an explicit seed. All time goes through
  `lookahead.clock.Clock` (`MonotonicClock` in production, `VirtualClock` in
  simulator/tests). Tests never sleep on wall time.
- Logging via `structlog` JSON (`lookahead.log`). **No `print` in library code**
  (ruff `T20` enforces it outside `scripts/` and `tests/`).
- Each module has a `README.md` with purpose, public API and invariants.
- Privacy by default: LTF stores hashes, sizes, token counts and derived
  features, never file contents, prompts or outputs. Fixtures from real logs
  must be redacted (`scripts/redact_fixture.py`).

## Definition of done

Code + tests + docs + `CHANGELOG.md` entry + that day's acceptance criteria
demonstrably passing. End of each day: update `CHANGELOG.md`, ADRs and
`docs/PROGRESS.md` (done, deviations, numbers measured, open issues).

## Commands

```bash
uv sync
make check        # lint + typecheck + tests
make test         # tests only (HYPOTHESIS_PROFILE=dev|ci|nightly)
make schema       # regenerate docs/ltf/schema.json
```
