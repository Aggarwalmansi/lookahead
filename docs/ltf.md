# Lookahead Trace Format (LTF)

LTF is the one schema every Lookahead module reads and writes: the profiler,
the predictors, the simulator, the gateway's own traces and the dataset
converters. The JSON Schema is [`ltf/schema.json`](ltf/schema.json)
(`lookahead ltf schema`).

## Privacy by default

LTF stores hashes, sizes, token counts and derived features. It never stores
file contents, prompts or tool outputs. Content-bearing argument fields are
replaced by `{sha256, bytes}`. Two calls with the same canonical arguments
have the same `args_key`, so predictors can learn "the same call again"
without seeing what the call contained.

## Records

JSONL, one record per line, tagged `record`:

- `session`: source, agent and version, model, provider, a hashed repo id,
  start time, timing quality (`exact`, `approximate` or `none`).
- `step`: one model turn with its LLM call (tokens, cache reads and writes,
  latency) and its tool calls (canonical tool, effect class, argument key,
  status, start and end times, output size and features, and the
  speculation outcome when Lookahead was running).
- `event`: things that are not steps: user prompts, permission requests and decisions, compactions, session and subagent start and end.

## Tools

```bash
lookahead ltf validate trace.ltf.jsonl
lookahead ltf compact trace.ltf.jsonl --out parquet/   # Parquet cache for analysis
lookahead ingest claude-code                            # ~/.claude/projects -> LTF (read-only)
```

Converters exist for Claude Code logs and hooks, nebius SWE-agent
trajectories, Open-SWE traces and the reference agent.
