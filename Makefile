.PHONY: install lint format typecheck test test-ci check schema clean data study predict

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
	HYPOTHESIS_PROFILE=ci uv run pytest -q --cov=lookahead --cov-report=term --cov-fail-under=85

check: lint typecheck test

schema:
	uv run lookahead ltf schema --out docs/ltf/schema.json

data:  # network: downloads ~700 MB of public trajectories (pinned revisions)
	uv run python scripts/download_datasets.py --sample 20000 --seed 0
	uv run python scripts/ingest_datasets.py

study:  # needs `make data` once; refreshes the local Claude Code LTF (read-only)
	uv run lookahead ingest claude-code --out data/ltf/claude_code.ltf.jsonl
	uv run python scripts/build_study.py

predict:  # needs `make data` once; trains M0/M1/M2 + ranker, evaluates on test repos
	uv run python scripts/train_predictors.py

clean:
	rm -rf .pytest_cache .mypy_cache .ruff_cache .coverage htmlcov dist build
