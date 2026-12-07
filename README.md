# Lookahead

Speculative execution, prediction and caching for AI coding agents.

Lookahead treats a coding agent as a stalling in-order processor: it measures
where the agent waits, predicts the next tool call, runs safe calls early, and
commits results only when the agent actually asks for them.

> **Status: alpha (build day 11 of 15).** Only the read-only profiler is
> usable: `pipx install lookahead-agent==0.1.0a1`, then `lookahead profile`. The plan and every requirement are in [PRD.md](PRD.md); progress is in
> [docs/PROGRESS.md](docs/PROGRESS.md).

## Development

```bash
uv sync                 # create .venv with dev dependencies
make check              # ruff + mypy --strict + tests
uv run lookahead ltf validate path/to/trace.ltf.jsonl
uv run lookahead profile                 # read-only: where your Claude Code time goes -> ~/.lookahead/report.html
uv run lookahead cache audit             # read-only: prompt-cache breaks, tokens and money lost
uv run lookahead ingest claude-code      # read-only: ~/.claude/projects -> data/ltf/
uv run lookahead hooks install --dry-run # preview the exact-timing recorder
uv run python scripts/download_datasets.py --sample 20000 --seed 0  # public datasets -> data/raw/
uv run python scripts/ingest_datasets.py # LTF + repo-level splits -> data/ltf/, data/splits/
make study                               # measurement study -> docs/study/study.md (needs `make data` once)
make predict                             # predictors M0-M4 + MIX, calibration, transfer -> docs/predict/
make llm-baseline                        # local gemma3:1b drafter baseline (Ollama on 127.0.0.1)
make effects                             # effect-class coverage of real traces -> docs/effects/
make fuzz                                # shell-classifier fuzz, 10,000 examples
make engine                              # engine miss/hit overhead -> docs/engine/
make shadow                              # 50-session shadow replay with real tools
make gateway                             # MCP gateway overhead budget -> docs/gateway/
make sim                                 # 10,000-session simulation + sweeps S1, S2 -> docs/sim/
```

The measurement study (data, time breakdown, tool latency, Amdahl ceiling,
next-tool predictability, prompt cache) is in
[docs/study/study.md](docs/study/study.md).

## Data

Public trajectories come from
[nebius/SWE-agent-trajectories](https://huggingface.co/datasets/nebius/SWE-agent-trajectories)
and [nvidia/Open-SWE-Traces](https://huggingface.co/datasets/nvidia/Open-SWE-Traces),
both CC-BY-4.0. They are downloaded on demand and never committed; the
sample used (revision, seed, files read) is in
[docs/data/MANIFEST.json](docs/data/MANIFEST.json).

## Licence

Apache-2.0. See [LICENSE](LICENSE).
