"""Repo-level data splits (PRD 5.5, ADR 0008).

Trajectories are split by ``repo_id``, never individually: 70 / 15 / 15 % of
*repos* go to train / validation / test, so no repo appears in two splits.
The assignment is a pure function of the set of repo ids and the seed: repos
are ranked by ``sha256(seed:repo_id)`` and cut at the fractions, so input
order does not matter.

Because every source derives ``repo_id`` from ``github:<owner>/<repo>``
(:func:`lookahead.ingest.dataset_common.github_repo_id`), a repo present in
both datasets lands in one split for both.

Extra held-out axes are recorded alongside, to be intersected with the repo
split by consumers (so cross-model / cross-scaffold evaluation stays
repo-disjoint too):

* by model: a seeded ~30 % of models are held out;
* by scaffold: train on SWE-agent, test on every other scaffold (OpenHands,
  Claude Code, OpenCode, mini-swe-agent, and real local Claude Code logs).
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lookahead.ltf.schema import SessionHeader

SPLITS = ("train", "validation", "test")
DEFAULT_FRACTIONS = (0.70, 0.15, 0.15)
TRAIN_SCAFFOLDS = ("swe-agent",)
_SESSION_PREFIX = '{"record":"session"'


def _rank(seed: int, key: str) -> str:
    return hashlib.sha256(f"{seed}:{key}".encode()).hexdigest()


def assign_repos(
    repo_ids: Iterable[str],
    seed: int,
    fractions: tuple[float, float, float] = DEFAULT_FRACTIONS,
) -> dict[str, str]:
    """``repo_id -> split``. Deterministic in (set of repos, seed)."""
    if (
        len(fractions) != 3
        or any(f < 0 for f in fractions)
        or not math.isclose(sum(fractions), 1.0)
    ):
        raise ValueError(f"fractions must be 3 non-negative numbers summing to 1: {fractions}")
    repos = sorted(set(repo_ids), key=lambda r: (_rank(seed, r), r))
    n = len(repos)
    n_train = round(n * fractions[0])
    n_val = round(n * fractions[1])
    n_train = min(n_train, n)
    n_val = min(n_val, n - n_train)
    out: dict[str, str] = {}
    for i, r in enumerate(repos):
        out[r] = "train" if i < n_train else "validation" if i < n_train + n_val else "test"
    return out


def held_out_models(models: Iterable[str], seed: int, fraction: float = 0.3) -> list[str]:
    ms = sorted(set(models), key=lambda m: (_rank(seed, "model:" + m), m))
    k = max(1, round(len(ms) * fraction)) if len(ms) > 1 else 0
    return sorted(ms[:k])


@dataclass
class SessionKey:
    session_id: str
    source: str
    agent: str
    model: str | None
    repo_id: str


@dataclass
class SplitCheck:
    ok: bool
    overlapping_repos: list[str] = field(default_factory=list)
    unassigned_sessions: int = 0


def load_session_keys(paths: Iterable[str | Path]) -> list[SessionKey]:
    """Session headers from LTF files (last header record wins)."""
    keys: dict[str, SessionKey] = {}
    for p in paths:
        with Path(p).open(encoding="utf-8") as f:
            for line in f:
                # LTFWriter puts "record" first; skip step/event lines unparsed.
                if not line.startswith(_SESSION_PREFIX):
                    continue
                rec = json.loads(line)
                h = SessionHeader.model_validate({k: v for k, v in rec.items() if k != "record"})
                keys[h.session_id] = SessionKey(
                    h.session_id, h.source.value, h.agent, h.model, h.repo_id
                )
    return list(keys.values())


def check(assignment: dict[str, str], sessions: Iterable[SessionKey]) -> SplitCheck:
    """Zero-overlap check: every session's repo is assigned, and the splits'
    repo sets are pairwise disjoint *as observed through the sessions*."""
    seen: dict[str, set[str]] = {}
    missing = 0
    for s in sessions:
        sp = assignment.get(s.repo_id)
        if sp is None:
            missing += 1
            continue
        seen.setdefault(s.repo_id, set()).add(sp)
    overlap = sorted(r for r, sps in seen.items() if len(sps) > 1)
    by_split: dict[str, set[str]] = {k: set() for k in SPLITS}
    for r, sp in assignment.items():
        by_split.setdefault(sp, set()).add(r)
    pair_overlap = (
        (by_split["train"] & by_split["validation"])
        | (by_split["train"] & by_split["test"])
        | (by_split["validation"] & by_split["test"])
    )
    overlap = sorted(set(overlap) | pair_overlap)
    return SplitCheck(
        ok=not overlap and missing == 0, overlapping_repos=overlap, unassigned_sessions=missing
    )


def _shared_repos(sessions: list[SessionKey]) -> int:
    """Repos that occur in more than one source (they still get one split)."""
    sources: dict[str, set[str]] = {}
    for s in sessions:
        sources.setdefault(s.repo_id, set()).add(s.source)
    return sum(1 for v in sources.values() if len(v) > 1)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def make_splits(
    ltf_paths: list[str | Path],
    out_dir: str | Path,
    seed: int,
    fractions: tuple[float, float, float] = DEFAULT_FRACTIONS,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build and save ``repo.json``, ``model.json``, ``scaffold.json`` and
    ``sessions.json`` under ``out_dir``; returns the summary."""
    sessions = load_session_keys(ltf_paths)
    assignment = assign_repos((s.repo_id for s in sessions), seed, fractions)
    res = check(assignment, sessions)
    if not res.ok:  # pragma: no cover - impossible by construction; guarded by tests
        raise AssertionError(f"split overlap: {res}")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    created = (now or datetime.now(UTC)).isoformat(timespec="seconds")
    inputs = [{"path": str(p), "sha256": _sha256_file(Path(p))} for p in ltf_paths]
    per_split: dict[str, Counter[str]] = {k: Counter() for k in SPLITS}
    repos_per_split = Counter(assignment.values())
    session_split: dict[str, str] = {}
    for s in sessions:
        sp = assignment[s.repo_id]
        per_split[sp][s.source] += 1
        session_split[s.session_id] = sp
    summary: dict[str, Any] = {
        "seed": seed,
        "fractions": dict(zip(SPLITS, fractions, strict=True)),
        "created_at": created,
        "inputs": inputs,
        "n_repos": len(assignment),
        "n_sessions": len(sessions),
        "repos_per_split": {k: repos_per_split.get(k, 0) for k in SPLITS},
        "sessions_per_split": {k: dict(sorted(per_split[k].items())) for k in SPLITS},
        "overlapping_repos": res.overlapping_repos,
        "repos_shared_between_sources": _shared_repos(sessions),
    }
    models = sorted({s.model for s in sessions if s.model})
    held = held_out_models(models, seed)
    agents = sorted({s.agent for s in sessions})
    files: dict[str, dict[str, Any]] = {
        "repo.json": {**summary, "assignment": dict(sorted(assignment.items()))},
        "sessions.json": {
            "seed": seed,
            "created_at": created,
            "split": dict(sorted(session_split.items())),
        },
        "model.json": {
            "seed": seed,
            "created_at": created,
            "rule": "intersect with repo.json: train on train repos of the other models, "
            "test on test repos of held-out models",
            "models": models,
            "held_out": held,
        },
        "scaffold.json": {
            "created_at": created,
            "rule": "intersect with repo.json: train on train repos of train_agents, "
            "test on test repos of test_agents",
            "train_agents": [a for a in agents if a in TRAIN_SCAFFOLDS],
            "test_agents": [a for a in agents if a not in TRAIN_SCAFFOLDS],
        },
    }
    for name, data in files.items():
        (out / name).write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
    return summary


def check_saved(split_dir: str | Path, ltf_paths: list[str | Path]) -> SplitCheck:
    data = json.loads((Path(split_dir) / "repo.json").read_text())
    return check(data["assignment"], load_session_keys(ltf_paths))
