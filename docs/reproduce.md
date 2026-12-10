# Reproduce every number

<!-- spec-numbers: 700 -->

```bash
git clone https://github.com/Aggarwalmansi/lookahead && cd lookahead
uv sync
make reproduce                                   # public datasets only
make reproduce OWN_LTF=path/to/claude_code.ltf.jsonl   # plus the author's frozen sessions
```

`make reproduce` (`scripts/reproduce.py`) downloads the pinned dataset sample
(revisions, sample sizes and seeds from `docs/data/MANIFEST.json`, about
700 MB), ingests it, builds the study, trains and evaluates the predictors,
computes the transfer matrix and effect coverage, runs the simulator, the
security suite (macOS) and the Verilog check (Icarus Verilog), and finally
writes `data/results/REPRODUCE_REPORT.md`.

## How numbers are traced

- `docs/reproduce/numbers.yaml` names every number used in the README, this
  site and the paper: its results file, the path inside it, its format and
  its kind.
- `scripts/reproduce_report.py` evaluates the registry. `exact` numbers must
  equal the committed ones; `timing` numbers depend on the machine and are
  shown only; `snapshot` numbers come from runs `make reproduce` does not
  repeat (live LLM recordings, the author's real gateway session, the
  long shadow replay, timing benchmarks), each with its reason.
- The committed [report](reproduce/REPRODUCE_REPORT.md) and
  `docs/reproduce/numbers.json` come from the last clean-checkout run, and
  every results file they read is copied to `docs/results/`.
- The README, the site's landing and results pages and the paper are
  rendered from templates in `docs/templates/` by
  `scripts/render_docs.py`; a test fails if a template contains a measured
  number that is not a registry placeholder.

## What is not recomputed

- **Live benchmark (E5) and simulator validation (E9)**: they replay LLM
  responses recorded once from free hosted models; the recordings are not
  in the repository.
- **The author's Claude Code sessions** are not in the repository. With
  `OWN_LTF`, the run uses a frozen copy and checks its sha256 against the
  one the committed study records; without it, the study and predictor
  numbers that involve those sessions differ.
- **The LLM drafter baseline** needs a local Ollama.
