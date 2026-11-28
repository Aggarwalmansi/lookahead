# 0008. Repo-level data splits

- Status: accepted
- Date: 2026-11-29

## Context

The predictor (day 6) learns which tool and arguments come next. Trajectories
of the same repository share file names, test commands and layouts, so a
trajectory-level split leaks the answer from train into test and overstates
accuracy. The two public datasets also overlap: both draw tasks from GitHub
Python repositories, so the same repo can appear in nebius and in Open-SWE.

## Options

1. **Split by repository** (PRD 5.5): 70 / 15 / 15 % of repos; every
   trajectory of a repo lands in that repo's split.
2. Split by trajectory, then de-duplicate by instance id. Cheaper but still
   leaks repo-specific structure across different instances of one repo.
3. Split by time (cutoff date). Not available for most rows and does not
   stop repo leakage.

## Decision

Option 1, with these details:

- One repo identity for every source: `repo_id = make_repo_id("github:" +
  owner/repo.lower())`. nebius `instance_id` (`owner__repo-123`) and
  Open-SWE `repo` (`owner/repo`) give the same id for the same repo, so a
  shared repo gets one split across both datasets. Local Claude Code
  sessions keep their path-hash repo ids (they are never public repos).
- Assignment is a pure function of the *set* of repo ids and the seed:
  repos are ranked by `sha256(f"{seed}:{repo_id}")` and cut at the
  fractions (by repo count). Input order does not matter.
- Saved to `data/splits/`: `repo.json` (assignment + counts + input file
  hashes), `sessions.json` (session -> split), `model.json` (seeded ~30 %
  of models held out) and `scaffold.json` (train SWE-agent, test the rest).
  Model and scaffold hold-outs are applied *together with* the repo split
  so cross-model / cross-scaffold evaluation stays repo-disjoint.
- `lookahead splits check` and `tests/unit/test_splits.py` (Hypothesis
  property) verify zero repo overlap.

## Consequences

- Fractions are by repo, so trajectory counts per split are not exactly
  70 / 15 / 15; `repo.json` reports both.
- Adding repos re-ranks nothing that existed (rank is per repo), but the
  cut points move, so a few repos can change split when the input set
  changes. Splits are therefore regenerated from scratch, never patched, and
  each result file records the split file hash (PRD 16.4).
- Held-out-model sets are small (few models in the data), so model transfer
  results need wide confidence intervals.
