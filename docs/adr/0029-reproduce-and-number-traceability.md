# 0029. Reproduce pipeline and number traceability

- Status: accepted
- Date: 2026-12-11

## Context

PRD 16.4 asks for `make reproduce` from a clean checkout. Day 15's
acceptance asks that it pass and that every number in the docs be traceable
to a results file. CLAUDE.md rule 2 forbids fabricated numbers. Three facts
shape the design:

- **Results are not committed.** Results files live in the gitignored
  `data/results/`, so a reader of the repository could not check a number
  in the README.
- **Some inputs cannot be recomputed from a clean checkout.**
  - The live benchmark replays LLM responses recorded once from free
    hosted models.
  - The author's Claude Code sessions are personal.
  - The shadow replay and the overhead benchmarks are long or depend on
    the machine.
- **Re-ingesting `~/.claude` would change the inputs.** It picks up every
  session since day 3, which changes the repository-level splits and so
  every predictor and simulator number.

## Options

1. **Hand-copy numbers into the README and paper.** This is simple, but
   nothing stops a stale or mistyped number.
2. **Generate the whole paper from code.** This is strong, but it is
   awkward for prose that discusses numbers.
3. **A number registry plus templates.** Each number is named once:
   source file, JSON path, format and kind. Pages write `{{ key }}`, a
   renderer fills them in, and tests reject hand-typed numbers.

## Decision

Option 3.

- **The registry.** `docs/reproduce/numbers.yaml` evaluates through
  `lookahead.reproduce`. Paths are `/`-separated, with list selectors,
  filters and aggregates, plus arithmetic over earlier keys. Each number has
  one of three kinds:
  - `exact`: recomputed, and must match at display precision;
  - `timing`: recomputed, shown, and not compared;
  - `snapshot`: not recomputed, with a stated reason.
- **The report.** `scripts/reproduce_report.py` writes `numbers.json` and
  `REPRODUCE_REPORT.md`. With `--publish`, it also copies them and every
  results file it read into `docs/reproduce/` and `docs/results/`. That
  makes each number checkable from the repository.
- **The pages.** `scripts/render_docs.py` renders `docs/templates/*` into
  `README.md`, `docs/index.md`, `docs/results.md` and
  `docs/paper/paper.md`. `tests/unit/test_traceability.py` checks four
  things:
  - templates use only registry keys;
  - templates and the hand-written site pages contain no measured number
    outside a placeholder (design constants are declared per page in a
    `spec-numbers` comment);
  - the rendered pages are current;
  - every committed number re-derives from the committed snapshot, whose
    sha256 the report recorded.
- **`make reproduce`.** `scripts/reproduce.py` runs the existing stage
  scripts in order:
  - download pinned to `docs/data/MANIFEST.json`;
  - ingest;
  - study;
  - predict;
  - transfer;
  - effects;
  - sim;
  - security (macOS);
  - hw (Icarus Verilog);
  - report.

  It records a per-stage run record. The author's sessions come in only as
  a frozen LTF file (`OWN_LTF=`), checked by sha256 against the committed
  study, and are never re-read from `~/.claude`.
- **Where the run happens.** The acceptance run is a fresh `git clone` on
  the author's machine. It runs at background priority (`taskpolicy -b`,
  `nice`) because the frozen own-session LTF cannot go to a CI runner.

## Consequences

- **Stale numbers are caught.** A number cannot change in a results file
  without the docs going stale, and the tests say so.
- **Visible exceptions.** Live-benchmark, drafter, shadow and overhead
  numbers are labelled `snapshot` with their reasons, rather than silently
  presented as reproduced.
- **Public-only runs differ.** A reader without the author's sessions
  reproduces the public-data numbers. The study's own-session rows and the
  split-dependent numbers differ, as `docs/reproduce.md` states.
- **Documented values update.** The committed docs adopt the clean run's
  outputs. Where code changed since a result was first produced, the
  documented value changes, and PROGRESS lists which.
