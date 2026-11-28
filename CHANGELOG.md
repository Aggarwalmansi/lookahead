# Changelog

All notable changes to this project. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[SemVer](https://semver.org/).

## [Unreleased]

### Added — day 3 (2026-11-29)

- `lookahead.ingest.hf_download` + `scripts/download_datasets.py`: seeded,
  stratified row-group sampling of nebius/SWE-agent-trajectories and
  nvidia/Open-SWE-Traces over HTTP range reads, pinned to a revision,
  licence-checked, with `data/MANIFEST.json` (copy in `docs/data/`).
- `lookahead.ingest.nebius_swe_agent` (SWE-agent text actions) and
  `lookahead.ingest.open_swe_traces` (SWE-agent, OpenHands, Claude Code,
  OpenCode, mini-swe-agent function calls), sharing
  `lookahead.ingest.trajectory` and `lookahead.ingest.dataset_common`.
- Vocabulary tables for every dataset scaffold (`ltf/vocab.py`), each entry
  unit-tested.
- `lookahead.ingest.splits`: repo-level 70/15/15 splits shared across
  datasets, plus held-out model and scaffold axes; `data/splits/*.json`.
- `lookahead.ltf.parquet`: streaming LTF → Parquet compaction.
- CLI: `lookahead ingest nebius|open-swe`, `lookahead splits make|check`,
  `lookahead ltf compact`. `scripts/ingest_datasets.py` (timed ingest +
  splits → `data/results/day3_ingest.json`).
- Dependencies: `pyarrow`, `huggingface_hub` (Apache-2.0).
- ADRs 0008 (repo-level splits) and 0013 (dataset sampling and ingest);
  CORRECTIONS 10–15.

### Fixed — day 3

- Privacy: content-bearing tool arguments (edit strings, file bodies, model
  prose) are stored as `{sha256, bytes}` in `args_canonical` instead of
  text (ADR 0002). `args_key` values for such calls change; re-ingest
  day-2 LTF files.

### Added — day 2 (2026-11-28)

- `lookahead.ingest.claude_code_logs`: tolerant Claude Code session-log
  ingester (split messages, `api-request` request times, statuses incl.
  denied/interrupted/missing, output features as hashes, compaction and
  prompt events, subagent sessions linked to parents).
- `lookahead.ingest.redact` + `scripts/redact_fixture.py`; 3 redacted real
  fixtures and a synthetic edge-case fixture.
- `lookahead.ingest.hook_entry` (`lookahead-hook`) and
  `lookahead.ingest.claude_code_hooks`: hooks install / uninstall
  (byte-identical restore) / status with `--dry-run`, and spool merger for
  exact timing with permission waits separated.
- CLI: `lookahead ingest claude-code`, `lookahead hooks install|uninstall|status`.
- `scripts/measure_hook_overhead.py`; ADR 0012; `lookahead.paths`.

### Fixed — day 2

- Logging resolved `sys.stderr` once at configure time and defaulted to
  stdout before configuration; it now always writes to the current stderr.

### Added — day 1 (2026-11-28)

- Repository scaffold: `uv` project (`lookahead-agent`), `src/` layout,
  Apache-2.0 licence, `CLAUDE.md`, Makefile, pre-commit (ruff, mypy, schema
  drift), GitHub Actions CI (Ubuntu + macOS × Python 3.11/3.12/3.13) and a
  nightly 10,000-example property run.
- `lookahead.clock`: `Clock`, `MonotonicClock`, `VirtualClock`.
- `lookahead.log`: structlog JSON logging.
- `lookahead.ltf`: LTF v1 schema (pydantic v2), JSONL IO with append-only
  writer, validator with semantic checks, canonicalisation (paths, JSON args,
  shell whitespace, `args_key`), Claude Code + shell + MCP vocabulary mapping.
- JSON Schema exported to `docs/ltf/schema.json`.
- CLI: `lookahead version`, `lookahead ltf validate`, `lookahead ltf schema`.
- ADR template, ADR 0001 (single package, injected interfaces), ADR 0002
  (LTF privacy by default). `docs/CORRECTIONS.md`.
- `scripts/check_pypi_name.py`.
