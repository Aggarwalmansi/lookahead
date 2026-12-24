# Contributing

Issues and pull requests are welcome.

## Set up

```bash
uv sync
make check        # ruff, mypy --strict and the tests; must pass
```

## Rules

- **No hand-typed numbers.** Every figure in the README, docs or paper comes
  from a results file through `docs/reproduce/numbers.yaml`. Edit
  `docs/templates/`, then run `uv run python scripts/render_docs.py`. A test
  enforces this.
- **Safety first.** Unknown tools are never speculated. Open an issue before
  proposing a change to the effect lattice, the taint rule or anything that
  adds network access.
- **Record design choices** as an ADR in `docs/adr/`
  ([template](docs/adr/0000-template.md)).
- **Privacy.** Never commit prompts, file contents or tool outputs from real
  sessions. Redact fixtures with `scripts/redact_fixture.py`.
- **Dependencies** must be free and permissively licensed: MIT, BSD,
  Apache-2.0, MPL-2.0, PSF or ISC.
- Tests take an explicit seed and never sleep on wall time.

A change is done when it has code, tests, docs and a `CHANGELOG.md` entry.
Contributions are licensed under Apache-2.0.
