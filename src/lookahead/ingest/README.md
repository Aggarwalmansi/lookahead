# `lookahead.ingest` — trace adapters

**Purpose.** Convert agent traces to LTF (PRD Section 5).

## Public API

| Module | API |
| --- | --- |
| `claude_code_logs` | `parse_file(path, projects_root) -> IngestResult`, `ingest_dir(root, since_mtime)`, `discover(root)`, `output_features(text, repo_root)` |
| `claude_code_hooks` | `install / uninstall / status(settings_path, home, ...)`, `settings_path(scope, cwd, claude_dir)`, `hook_command(event)`, `read_spool(dir, session_id)`, `merge_spool(session, records)` |
| `hook_entry` | `main()` (the hook process), `build_record`, `run`, `spool_path`, `input_hash` |
| `redact` | `Redactor`, `redact_file(src, dst)` — real logs → shareable fixtures |

CLI: `lookahead ingest claude-code`, `lookahead hooks install|uninstall|status [--project] [--dry-run]`.

## Invariants

- Parsing never raises on bad input: bad lines and unknown record types are
  counted in `IngestStats` and `Session.meta`, and a warning summary is logged.
- Tool order, names, args keys and usage are preserved exactly
  (`tests/unit/test_claude_code_logs.py` re-derives them from raw JSONL).
- Usage is counted once per API `message.id`.
- No content in LTF: outputs and prompts become sizes, sha256 and features.
- `hook_entry` prints nothing, always exits 0, imports only the stdlib.
- `hooks uninstall` on an unedited file restores it byte-for-byte (or
  removes it if it did not exist); every setup change has `--dry-run`.
- Subagent sessions are separate LTF sessions with `parent_session_id`;
  their time is never added to the parent.
