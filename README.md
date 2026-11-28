# Lookahead

Speculative execution, prediction and caching for AI coding agents.

Lookahead treats a coding agent as a stalling in-order processor: it measures
where the agent waits, predicts the next tool call, runs safe calls early, and
commits results only when the agent actually asks for them.

> **Status: pre-alpha (build day 2 of 15).** Nothing here is ready to install
> yet. The plan and every requirement are in [PRD.md](PRD.md); progress is in
> [docs/PROGRESS.md](docs/PROGRESS.md).

## Development

```bash
uv sync                 # create .venv with dev dependencies
make check              # ruff + mypy --strict + tests
uv run lookahead ltf validate path/to/trace.ltf.jsonl
uv run lookahead ingest claude-code      # read-only: ~/.claude/projects -> data/ltf/
uv run lookahead hooks install --dry-run # preview the exact-timing recorder
```

## Licence

Apache-2.0. See [LICENSE](LICENSE).
