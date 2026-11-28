# 0002. LTF: privacy-by-default (hashes, no content)

- Status: accepted
- Date: 2026-11-28

## Context

Lookahead ingests users' agent sessions, which contain source code, prompts,
secrets in tool output, and private paths. Traces are kept on disk, used to
train predictors, and some may be shared (study data, fixtures, `--share`
reports). Predictors and the profiler need structure (which tool, which
arguments, how long, how big), not content.

## Options

1. **Store hashes, sizes, token counts and small derived features only;**
   content behind an explicit `--keep-content` opt-in for local debugging.
2. Store full content, redact on export. One redaction bug leaks everything;
   the default-on store is a liability on the user's disk.
3. Store nothing about arguments. Makes exact-call prediction (the thing that
   makes a speculation a hit) impossible.

## Decision

Option 1. LTF records `args_canonical` (canonicalised arguments, needed for
exact-call equality), `args_key` (sha256), `output_sha256`, `output_bytes`,
`output_tokens_est` and `output_features` (e.g. `has_traceback`,
`paths_mentioned_hashes`). Prompt segments are stored as `{kind, sha256,
tokens_est, bytes}`. Absolute paths outside the repo are replaced by
`<external>/<hash>`. Repo identity is `repo_<hash>`.

## Consequences

- `args_canonical` can still contain user-typed strings (shell commands,
  search patterns, in-repo relative paths). It never contains file contents or
  tool outputs, but fixtures from real logs must still pass through the
  redaction script before being committed (day 2), and shared datasets must
  hash or drop `args_canonical` string leaves.
- Debugging a parser without content is harder; `--keep-content` exists for the
  user's own machine only and is never used for shared data.
