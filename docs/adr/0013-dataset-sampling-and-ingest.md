# 0013. Public dataset sampling and ingest

- Status: accepted
- Date: 2026-11-29

## Context

Day 3 needs 20,000 nebius/SWE-agent-trajectories rows (80,036 total, 1.1 GB
of Parquet) and 20,000 nvidia/Open-SWE-Traces rows. Open-SWE has grown since
the PRD was written: about 100 GB of Parquet on the Hub file listing
(2026-11-29), five scaffolds
(SWE-agent, OpenHands, Claude Code, OpenCode, mini-swe-agent) and several
teacher models, each file a single 2,500-row row group. The PRD suggests
`datasets` streaming. Network egress and both dataset licences (CC-BY-4.0
on both cards) were approved by the project owner on 2026-11-29.

## Options

1. `datasets` streaming with shuffle buffer. Streams whole files in order,
   so a uniform sample still reads most of the data; adds a large
   dependency tree.
2. **Row-group sampling over HTTP range reads** (`huggingface_hub`
   `HfFileSystem` + `pyarrow`): read footers, pick row groups, read only the
   projected columns of those row groups, pinned to a commit sha.
3. Download whole files with `hf_hub_download`. Simple, but 4-10x more bytes.

## Decision

Option 2 (`lookahead.ingest.hf_download`, `scripts/download_datasets.py`):

- Strata: nebius = one; Open-SWE = one per scaffold, equal quotas (4,000
  each), so cross-scaffold transfer (RQ2) has the same sample per scaffold.
  Within a stratum, files are visited round-robin over model / task-source
  directories (seeded), at least 3 files per Open-SWE scaffold, then rows
  are drawn uniformly without replacement.
- Projected columns only: reasoning text (`reasoning_content`) and patches
  are not downloaded; tool calls, tool outputs (hashed at ingest), outcome
  and metadata are.
- The licence on the dataset card at the pinned revision must be on an
  accepted list (`cc-by-4.0`, `cc0-1.0`, `mit`, `apache-2.0`), else the
  download stops and asks for a human.
- Local raw files keep provenance columns `_file`, `_row`, `_revision`;
  session ids are `uuid5(dataset@revision/file, row)`, stable on re-ingest.
- `data/MANIFEST.json` records id, revision, licence, seed, sample size,
  units read and a hash of the chosen row ids; a copy is committed at
  `docs/data/MANIFEST.json`.

Ingest (`nebius_swe_agent.py`, `open_swe_traces.py`, shared
`trajectory.py`): one step per model turn, all calls of a turn in batch 0,
`timing_quality = none`, no token usage. Open-SWE tool messages have no
`tool_call_id`, so results are matched by position after each assistant
message. Status comes from the data where it exists (OpenHands exit code,
mini-swe-agent `returncode`, Claude Code `<tool_use_error>`); elsewhere it is
`ok` with `output_features.status_source = "none"`.

## Consequences

- The sample is not uniform over the whole Open-SWE dataset: it is uniform
  within the chosen files, and files are chosen across models. The manifest
  lists exactly which files were read; study captions must say so.
- No reasoning text means no output-token estimates for dataset LLM calls
  (they have no usage anyway). Re-download with the column added if a
  later day needs it.
- Status for SWE-agent and OpenCode trajectories is unobserved, not "ok";
  consumers must filter on `status_source` before using status as a label.
