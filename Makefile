.PHONY: install lint format typecheck test test-ci check schema clean data study predict llm-baseline effects fuzz engine shadow gateway sim reproduce demo

install:
	uv sync

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff check --fix .
	uv run ruff format .

typecheck:
	uv run mypy

test:
	uv run pytest -q --cov=lookahead --cov-report=term-missing --cov-fail-under=85

test-ci:
	HYPOTHESIS_PROFILE=ci uv run pytest -q -m "not perf" --cov=lookahead --cov-report=term --cov-fail-under=85

check: lint typecheck test

schema:
	uv run lookahead ltf schema --out docs/ltf/schema.json

data:  # network: downloads ~700 MB of public trajectories (pinned revisions)
	uv run python scripts/download_datasets.py --sample 20000 --seed 0
	uv run python scripts/ingest_datasets.py

study:  # needs `make data` once; refreshes the local Claude Code LTF (read-only)
	uv run lookahead ingest claude-code --out data/ltf/claude_code.ltf.jsonl
	uv run python scripts/build_study.py

predict:  # needs `make data` once; trains M0-M4 + MIX, calibrates, evaluates, transfer matrix
	uv run python scripts/train_predictors.py
	uv run python scripts/transfer_matrix.py

llm-baseline:  # needs `make predict` and a local Ollama (127.0.0.1) with gemma3:1b
	uv run python scripts/llm_drafter.py

effects:  # needs `make data` once; effect-class coverage of real traces (~35 s)
	uv run python scripts/effects_coverage.py

fuzz:  # shell-classifier fuzz at 10,000 examples (nightly profile)
	HYPOTHESIS_PROFILE=nightly uv run pytest -q tests/property/test_shell_fuzz.py

engine:  # engine overhead on this repo (miss and hit paths) -> docs/engine/overhead.md
	uv run python scripts/engine_overhead.py

shadow:  # needs `make predict`; 50-session shadow replay with real tools (~25 min)
	uv run python scripts/shadow_replay.py --sessions 50 --steps 40 --think-min 0.2 --think-max 1.0

gateway:  # gateway overhead budget (PRD 10.5) -> docs/gateway/overhead.md
	uv run python scripts/gateway_overhead.py

sim:  # needs `make data` and `make predict`; 10,000-session scale run + sweeps S1, S2 -> docs/sim/
	uv run python scripts/simulate.py

reproduce:  # clean checkout -> every number in docs and paper (~1.5 h, ~700 MB download)
	uv run python scripts/reproduce.py $(if $(OWN_LTF),--own-ltf $(OWN_LTF)) $(if $(WORKERS),--workers $(WORKERS))


demo:  # needs VHS, ffmpeg, Piper + voice (demo/README.md); -> demo/lookahead_demo.mp4 + 60 s cut
	nice -n 10 uv run --with pillow python demo/build.py

clean:
	rm -rf .pytest_cache .mypy_cache .ruff_cache .coverage htmlcov dist build
