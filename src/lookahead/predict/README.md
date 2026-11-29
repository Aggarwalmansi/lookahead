# `lookahead.predict`: next-tool predictor

**Purpose.** PRD Section 8: predict the next tool call as a short list of
complete calls with probabilities,
`P(call) = P(tool | history) · P(args | tool, history)`. Design: ADR 0016.

## Public API

| Module | API |
| --- | --- |
| `events` | `stream_seqs(ltf_path) -> Iterator[Seq]`, `seq_from_records`, `Seq.targets()`, `Call`, `CLASSES`, `END`, `signature`, `hash_paths`, `with_path` |
| `features` | `SessionState` (`update(call)`, `name_features()`), `FEATURE_NAMES` |
| `ngram` | `FrequencyModel` (M0), `KneserNey` (M1: `fit`, `predict`, `update_seq`) |
| `gbdt` | `NameGBDT` (M2), `ArgRanker` (LightGBM lambdarank) |
| `args` | `candidates(state, tool, agent, popular)`, `rank_features`, `labels`, `softmax` |
| `runtime` | `Predictor` (`start`, `predict -> (dist, [Candidate])`, `update`), `M0`/`M1`/`M2` adapters, `ArgsModel`, `save_bundle`, `load_bundle` |
| `train` | `first_pass`, `second_pass`, `fit_all` |
| `evaluate` | `run(seqs, models, args) -> Records`, `summarise(records, mask, resamples, seed)`, `ece`, `non_overlapping` |

`make predict` runs `scripts/train_predictors.py`, which writes
`data/results/predict_day6.json`, `docs/predict/p1.md` and a bundle in
`data/models/<hash>/`. This needs the `predict` extra (`lightgbm`, `numpy`;
on macOS also `brew install libomp`).

## Invariants

- **Causal.** At a prediction point (the first event of a step) the models
  see only earlier steps. Online models update after each step.
  `SessionState` features never change when later calls are appended
  (tested).
- **Hit = exact call.** A candidate hits when its signature equals a real
  call's. A signature is `args_key` identity with path arguments hashed;
  mention-built candidates can match because output path mentions use the
  same hash (tested).
- **No content.** Everything works on canonical tools, argument
  structures with paths and content replaced by hashes, statuses and
  derived output features.
- Fitting uses only `train` repos and early stopping uses `validation`
  repos; `test` repos and the owner's Claude Code sessions are evaluation
  only.
- All randomness is seeded (`--seed`); bundles are content-addressed.
