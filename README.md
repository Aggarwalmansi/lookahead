# Lookahead

Speculative execution, prediction and caching for AI coding agents.

Lookahead treats a coding agent as a stalling in-order processor: it measures
where the agent waits, predicts the next tool call, runs safe calls early, and
commits results only when the agent actually asks for them.

> **Status: pre-alpha (build day 4 of 15).** Nothing here is ready to install
> yet. The plan and every requirement are in [PRD.md](PRD.md); progress is in
> [docs/PROGRESS.md](docs/PROGRESS.md).

## Development

```bash
uv sync                 # create .venv with dev dependencies
make check              # ruff + mypy --strict + tests
uv run lookahead ltf validate path/to/trace.ltf.jsonl
uv run lookahead profile                 # read-only: where your Claude Code time goes -> ~/.lookahead/report.html
uv run lookahead ingest claude-code      # read-only: ~/.claude/projects -> data/ltf/
uv run lookahead hooks install --dry-run # preview the exact-timing recorder
uv run python scripts/download_datasets.py --sample 20000 --seed 0  # public datasets -> data/raw/
uv run python scripts/ingest_datasets.py # LTF + repo-level splits -> data/ltf/, data/splits/
```

## Data

Public trajectories come from
[nebius/SWE-agent-trajectories](https://huggingface.co/datasets/nebius/SWE-agent-trajectories)
and [nvidia/Open-SWE-Traces](https://huggingface.co/datasets/nvidia/Open-SWE-Traces),
both CC-BY-4.0. They are downloaded on demand and never committed; the
sample used (revision, seed, files read) is in
[docs/data/MANIFEST.json](docs/data/MANIFEST.json).

## Licence

Apache-2.0. See [LICENSE](LICENSE).
