# `lookahead.predict`: next-tool predictor

**Purpose.** PRD Section 8: predict the next tool call as a short list of
complete calls with probabilities,
`P(call) = P(tool | history) · P(args | tool, history)`, calibrated so
the EV gate can trust it. Design: ADR 0016 (models, candidates,
evaluation) and ADR 0017 (calibration, M3, M4, MIX, LLM baseline).

## Public API

| Module | API |
| --- | --- |
| `events` | `stream_seqs(ltf_path) -> Iterator[Seq]`, `seq_from_records`, `Seq.targets()`, `Call`, `CLASSES`, `END`, `signature`, `hash_paths`, `with_path` |
| `features` | `SessionState` (`update(call)`, `name_features()`), `FEATURE_NAMES` |
| `ngram` | `FrequencyModel` (M0), `KneserNey` (M1: `fit`, `predict`, `update_seq`) |
| `gbdt` | `NameGBDT` (M2; `predict_one(row, temperature)`, `raw_batch`), `ArgRanker` (LightGBM lambdarank) |
| `gru` | `GRU` (M3: `step`, `logits`, `forward`/`backward`), `fit`, `make_batches` |
| `perceptron` | `Perceptron` (M4: `fit`, `train_step`, `dist`), `inputs(codes, agent)` |
| `hw_perceptron` | M4-HW, the bit-exact golden model of `hw/rtl/predictor.v` (PRD 15; ADR 0011): `GROUP_OF` (22 classes -> 16 groups), `history_bits`, `Weights` (`scores`, `apply`, `to_hex`/`from_hex`), `decide`, `run(records, weights, lag=2)`, `session_records`, `record_hex`/`parse_record`/`output_hex` |
| `mix` | `hedge_step`, `HedgeState`, `replay_loss`, `tune` |
| `calibrate` | `fit_temperature`, `Isotonic` (PAV), `Calibrator` (per agent and rank: `apply`, `to_json`) |
| `drafter` | `prompt(history, agent)`, `parse(reply)` (LLM baseline; no HTTP here) |
| `report` | `write_all(docs_dir, results, transfer, llm)`: P1-P3 tables and figures |
| `args` | `candidates(state, tool, agent, popular)`, `rank_features`, `labels`, `softmax` |
| `runtime` | `Predictor` (`start`, `predict -> (dist, [Candidate])`, `update`; optional `calibrator`), adapters `M0`-`M4`, `MIX`, `calibrate`, `ArgsModel`, `save_bundle(..., Extras)`, `load_bundle`, `Bundle.predictor(model="MIX")` |
| `train` | `first_pass`, `second_pass`, `fit_all`, `fit_m3`, `fit_m4`, `m2_temperature`, `expert_dists`, `fit_calibrators` |
| `evaluate` | `run(seqs, models, args, calibrators=) -> Records`, `summarise(records, mask, resamples, seed)`, `ece`, `reliability_bins`, `non_overlapping` |

`make predict` runs `scripts/train_predictors.py` (writes
`data/results/predict.json`, a bundle in `data/models/<hash>/`,
`docs/predict/p1.md` and figures P1, P3) and `scripts/transfer_matrix.py`
(`transfer.json`, `docs/predict/p2.md`, figure P2). `make llm-baseline`
runs `scripts/llm_drafter.py` against a local Ollama on 127.0.0.1 only.
This needs the `predict` extra (`lightgbm`, `numpy`; on macOS also
`brew install libomp`). M3 and M4 need nothing beyond numpy.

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
- All randomness is seeded (`--seed`); bundles are content-addressed
  (M3/M4 weights are `.npy`, whose bytes are deterministic).
- **Calibration never reorders.** Isotonic maps are monotone and each
  candidate's calibrated p is capped at the one ranked above, so top-k
  accuracy is identical with and without calibration (tested).
  Temperatures, MIX parameters and calibrators are fitted on validation
  repos only.
- **Shared experts are fed once.** In evaluation MIX reads the stand-alone
  M1/M2/M4 objects (`shared=True`); per-point memos keyed by
  `(state.uid, len(calls))` make that equal to a MIX with its own copies
  (tested).
- **M4 is hardware-shaped.** Integer weights saturate in [-128, 127];
  inputs are a fixed multiplicative hash of event codes and the agent.
