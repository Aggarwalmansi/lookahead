# 0016. Predictor: step-level prediction points, hashed-path signatures, shared ranker

- Status: accepted
- Date: 2026-11-29

## Context

PRD 8 asks for M0 (frequency), M1 (Kneser-Ney n-gram), M2 (LightGBM),
argument candidates with a lambdarank ranker, and a strictly causal
evaluation in which a hit means the exact arguments matched. LTF stores no
path text or content, only hashes. Agents issue several calls in one model
response (parallel batches).

## Options

1. Prediction points. (a) Every call. A call in the same batch as the
   previous one is already issued, so predicting it is pointless, and its
   batch-mates' outputs are not yet known, which would leak. (b) The first
   event of each step, after the previous step's results are in. This is
   when a speculator can act.
2. Matching exact calls. (a) `args_key`. Mention-derived candidates
   ("read the file in the traceback") could never be scored offline,
   because the path text is gone. (b) A signature with every path argument
   replaced by the same 16-hex hash used for output mentions at ingest.
3. Exact-call scoring across models. (a) A separate argument model per name
   model. (b) One argument ranker shared by all name models, so exact-call
   differences come only from the tool-name distribution.

## Decision

1b: targets are the first event of each step. `<end>` marks a model
response with no tool call. A candidate that matches any call of the step
is a hit, because order inside a parallel batch is arbitrary.

2b: `signature = sha(tool_raw, canonical args with paths hashed)`, which is
equivalent to `args_key` equality. Mention candidates reuse the session's
latest call of the same tool as a template, once with and once without its
region arguments.

3b: `P(call) = P(tool) · softmax(ranker scores) · recall[tool]`. Here
`recall[tool]` is the training share of steps whose true call was among the
candidates, so probability mass outside the candidate list is not
assigned. The top 3 tools are expanded, and the top 5 calls returned.

M1 updates online during evaluation as in deployment. Test sessions are
replayed sorted by session id, and its counts carry over between sessions
(one global stream). M2 and the ranker are static.

Training: two streaming passes over the LTF. Samples are seeded: 35% of
train steps as M2 rows, 25% as ranker groups. Validation repos are used
for early stopping. LightGBM uses `num_threads=1` at prediction time, for
latency.

## Consequences

- Name and exact-call accuracy are reported separately, as the PRD asks.
  Calls that cannot be predicted by construction (edits with new content,
  new search terms) cap the exact-call accuracy.
- PRD candidates that need path text are left to the runtime, which sees
  outputs in memory. These are `list_dir` parent directories and files
  imported by the last read file.
- Probabilities are not calibrated until day 7 (temperature and isotonic
  regression on validation repos).
