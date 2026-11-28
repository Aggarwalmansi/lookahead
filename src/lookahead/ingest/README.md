# `lookahead.ingest` — trace adapters

**Purpose.** Convert agent traces to LTF (PRD Section 5).

## Public API

| Module | API |
| --- | --- |
| `claude_code_logs` | `parse_file(path, projects_root) -> IngestResult`, `ingest_dir(root, since_mtime, project)`, `discover(root, since_mtime, project)`, `output_features(text, repo_root)` |
| `claude_code_hooks` | `install / uninstall / status(settings_path, home, ...)`, `settings_path(scope, cwd, claude_dir)`, `hook_command(event)`, `read_spool(dir, session_id)`, `merge_spool(session, records)` |
| `hook_entry` | `main()` (the hook process), `build_record`, `run`, `spool_path`, `input_hash` |
| `redact` | `Redactor`, `redact_file(src, dst)` — real logs → shareable fixtures |
| `hf_download` | `download(spec, remote, out_dir, n, seed)`, `NEBIUS`, `OPEN_SWE`, `HfRemote` (network), `LocalRemote` (tests), `update_manifest` |
| `nebius_swe_agent` | `parse_row(row, stats)`, `ingest(paths, out)`, `parse_action`, `extract_action`, `repo_from_instance` |
| `open_swe_traces` | `parse_row(row, stats)`, `ingest(paths, out)`, `tool_output`, `detect_repo_root`, `SCAFFOLDS` |
| `trajectory` | `RawCall`, `RawTurn`, `TrajectoryInfo`, `build_session` — shared untimed-trajectory builder |
| `dataset_common` | `ingest_files`, `DatasetIngestStats`, `github_repo_id`, `dataset_session_id`, `raw_files` |
| `splits` | `assign_repos(repo_ids, seed)`, `make_splits(ltf_paths, out_dir, seed)`, `check`, `check_saved`, `held_out_models` |

CLI: `lookahead ingest claude-code|nebius|open-swe`, `lookahead hooks install|uninstall|status [--project] [--dry-run]`,
`lookahead splits make|check`. Downloads: `scripts/download_datasets.py`; timed ingest + splits:
`scripts/ingest_datasets.py`.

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
- Dataset ingest never raises on a bad row: it is counted in
  `DatasetIngestStats.rows_failed`. Unknown tool names are counted per
  scaffold and mapped to `other` / `UNKNOWN`.
- Every dataset session has `timing_quality = none` and no timestamps; its
  `licence` is the dataset licence; `meta` holds dataset, revision, file and
  row (provenance).
- `repo_id` for public repos is `github:<owner>/<repo>` (lower case) hashed,
  identical across datasets; splits are by `repo_id` with zero overlap.
- Downloads are pinned to a resolved revision and refuse licences outside
  `ACCEPTED_LICENCES`.
