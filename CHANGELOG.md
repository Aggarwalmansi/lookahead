# Changelog

All notable changes to this project. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[SemVer](https://semver.org/).

## [Unreleased]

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
