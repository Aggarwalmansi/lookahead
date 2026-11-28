# `lookahead.ltf` — Lookahead Trace Format v1

**Purpose.** The one schema every module reads and writes (PRD Section 4).

## Public API

| Module | API |
| --- | --- |
| `schema` | `Session`, `SessionHeader`, `Step`, `LLMCall`, `ToolCall`, `Event`, `PromptSegment`, `SpecInfo`; enums `Source`, `Outcome`, `TimingQuality`, `ToolStatus`, `Effect`, `CanonicalTool`, `SegmentKind`, `SpecOutcome`, `EventKind` |
| `io` | `LTFWriter` (append-only, fsync on `end()`/`close()`), `write_sessions`, `read_sessions`, `iter_records`, `LTFReadError` |
| `validate` | `validate_file(path) -> ValidationReport`, `check_session(session) -> list[str]` |
| `canonical` | `canonical_path`, `canonical_shell`, `canonical_json`, `content_digest`, `args_key`, `shell_tokens`, `split_simple_commands`, `make_session_id`, `make_repo_id` |
| `vocab` | `map_claude_code`, `map_scaffold_tool`, `map_swe_agent_command`, `classify_shell`, `classify_mcp`, mapping tables |
| `jsonschema` | `ltf_json_schema()` (exported to `docs/ltf/schema.json`) |
| `parquet` | `compact(ltf_path, out_dir)` → `<source>/sessions.parquet` + `tool_calls.parquet` (streaming), `session_rows` |

CLI: `lookahead ltf validate FILE...`, `lookahead ltf schema [--out PATH]`,
`lookahead ltf compact FILE [--out DIR]`.

## On-disk format

JSONL, one record per line, tagged `record: session | step | event`. A later
`session` record with the same id replaces the header. See `io.py`.

## Invariants

- `write_sessions` then `read_sessions` returns equal sessions, and re-writing
  is byte-identical (property test `tests/property/test_ltf_roundtrip.py`).
- `args_key == sha256(canonical {"tool", "args"})`; equal keys mean the same
  call. Canonicalisation never merges calls whose results could differ.
- Steps are 0-based and contiguous; `call_id`s are unique per session.
- Datetimes are timezone-aware and stored in UTC.
- No content: outputs, prompts and file bodies are hashes/sizes/features only;
  content-bearing argument fields (`CONTENT_FIELDS`) become `{sha256, bytes}`.
- Parquet is a derived cache of the JSONL (`compact` equals the in-memory
  flattening, tested); JSONL stays the source of truth.
- Effects set by `vocab` are conservative ingest labels; the speculation
  decision belongs to `lookahead.effects` (day 8).
