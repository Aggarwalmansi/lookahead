# Build progress

Numbers below are copied from command output on the day; the command is
given next to each so it can be re-run.

## Day 1 — 2026-11-28: scaffold + LTF

### Done

- Scaffold: `uv`, `src/` layout, CI, pre-commit, `CLAUDE.md`, ADR template.
- LTF: `schema.py`, `io.py`, `validate.py`, `canonical.py`, `vocab.py`,
  `jsonschema.py`; JSON Schema at `docs/ltf/schema.json`.
- CLI `lookahead ltf validate|schema`.
- ADRs 0001, 0002.

### Acceptance criteria

| Criterion | Result | Evidence |
| --- | --- | --- |
| CI green on 3 Python versions | see CI run linked in the day-1 commit | `.github/workflows/ci.yml` (Ubuntu + macOS × 3.11/3.12/3.13); locally: 150 passed on 3.11, 3.12, 3.13 with `HYPOTHESIS_PROFILE=ci` |
| LTF round-trip property test passes | PASS | `tests/property/test_ltf_roundtrip.py` (4 properties, 500 examples each under `ci`) |
| PyPI name checked | PASS: `lookahead-agent` free, `lookahead-ai` free, `lookahead` taken (2026-11-28T14:24:45Z) | `uv run python scripts/check_pypi_name.py lookahead-agent lookahead-ai lookahead` |

### Numbers measured

- Tests: 150 passed (`uv run pytest -q`).
- Coverage: 99% line+branch on the whole package (`make test`).
- `mypy --strict`: no issues in 12 source files.

### Deviations

- `mypy --strict` runs on the whole package, not only the four PRD modules.
- Parquet compaction + DuckDB are deferred to day 3, when there is enough data
  for them to matter; JSONL is the only LTF store today.
- Vocabulary tables for SWE-agent / OpenHands are deferred to day 3, so they
  can be written against real dataset rows instead of guessed.
- Effects recorded at ingest are conservative labels: every shell command and
  MCP tool is `UNKNOWN` until the day-8 classifier exists.
- PRD clarifications logged in `docs/CORRECTIONS.md` (4 entries).

### Open issues

- `ToolStatus` has no value for "result never seen" (e.g. session killed
  mid-call). Decide on day 2 with real logs.
