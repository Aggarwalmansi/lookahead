"""Repo-level splits: the day-3 "zero repo overlap" acceptance test."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lookahead.ingest import nebius_swe_agent, open_swe_traces
from lookahead.ingest.dataset_common import DatasetIngestStats, github_repo_id
from lookahead.ingest.splits import (
    SPLITS,
    SessionKey,
    assign_repos,
    check,
    check_saved,
    held_out_models,
    load_session_keys,
    make_splits,
)
from lookahead.ltf.io import write_sessions
from tests.dataset_rows import nebius_row, open_swe_row


def test_fractions_by_repo_count() -> None:
    a = assign_repos([f"r{i}" for i in range(100)], seed=0)
    assert Counter(a.values()) == {"train": 70, "validation": 15, "test": 15}


def test_deterministic_and_order_independent() -> None:
    repos = [f"r{i}" for i in range(50)]
    assert assign_repos(repos, 1) == assign_repos(list(reversed(repos)) + repos, 1)
    assert assign_repos(repos, 1) != assign_repos(repos, 2)


def test_bad_fractions() -> None:
    with pytest.raises(ValueError, match="fractions"):
        assign_repos(["a"], 0, (0.5, 0.5, 0.5))
    with pytest.raises(ValueError, match="fractions"):
        assign_repos(["a"], 0, (1.2, -0.1, -0.1))


def test_tiny_inputs() -> None:
    assert assign_repos([], 0) == {}
    assert set(assign_repos(["only"], 0).values()) <= set(SPLITS)


sessions_st = st.lists(
    st.tuples(st.integers(0, 40), st.sampled_from(["nebius", "open_swe", "cc"])),
    min_size=1,
    max_size=300,
)


@given(sessions=sessions_st, seed=st.integers(0, 2**32))
def test_zero_repo_overlap_property(sessions: list[tuple[int, str]], seed: int) -> None:
    keys = [SessionKey(f"s{i}", src, "a", None, f"repo{r}") for i, (r, src) in enumerate(sessions)]
    a = assign_repos((k.repo_id for k in keys), seed)
    res = check(a, keys)
    assert res.ok
    assert res.overlapping_repos == []
    assert res.unassigned_sessions == 0
    # every trajectory of a repo is in that repo's single split
    by_repo: dict[str, set[str]] = {}
    for k in keys:
        by_repo.setdefault(k.repo_id, set()).add(a[k.repo_id])
    assert all(len(v) == 1 for v in by_repo.values())


def test_check_detects_problems() -> None:
    keys = [SessionKey("s1", "x", "a", None, "r1"), SessionKey("s2", "x", "a", None, "r2")]
    res = check({"r1": "train"}, keys)
    assert not res.ok
    assert res.unassigned_sessions == 1


def test_same_github_repo_across_datasets_shares_split() -> None:
    st_ = DatasetIngestStats()
    a = nebius_swe_agent.parse_row(nebius_row(instance_id="Owner__Repo-1"), st_)
    b = open_swe_traces.parse_row(open_swe_row(repo="owner/repo"), st_)
    assert a.repo_id == b.repo_id == github_repo_id("OWNER/Repo")


def test_held_out_models() -> None:
    ms = [f"m{i}" for i in range(10)]
    held = held_out_models(ms, 0)
    assert len(held) == 3
    assert held == held_out_models(reversed(ms), 0)
    assert held_out_models(["one"], 0) == []


def test_make_and_check_saved(tmp_path: Path) -> None:
    st_ = DatasetIngestStats()
    neb = [
        nebius_swe_agent.parse_row(nebius_row(instance_id=f"o__r{i % 9}-{i}", row=i), st_)
        for i in range(40)
    ]
    ost = [
        open_swe_traces.parse_row(open_swe_row(sc, repo=f"o/r{i % 13}", row=i), st_)
        for i, sc in enumerate(open_swe_traces.SCAFFOLDS * 6)
    ]
    p1, p2 = tmp_path / "n.jsonl", tmp_path / "o.jsonl"
    write_sessions(p1, neb)
    write_sessions(p2, ost)
    assert len(load_session_keys([p1, p2])) == 70
    out = tmp_path / "splits"
    summary = make_splits([p1, p2], out, seed=0)
    assert summary["n_sessions"] == 70
    assert summary["n_repos"] == 13
    assert summary["overlapping_repos"] == []
    assert sum(summary["repos_per_split"].values()) == 13
    assert summary["repos_shared_between_sources"] == 9
    files = sorted(p.name for p in out.iterdir())
    assert files == ["model.json", "repo.json", "scaffold.json", "sessions.json"]
    scaff = json.loads((out / "scaffold.json").read_text())
    assert scaff["train_agents"] == ["swe-agent"]
    assert "claude-code" in scaff["test_agents"]
    sessions = json.loads((out / "sessions.json").read_text())["split"]
    assert len(sessions) == 70
    assert set(sessions.values()) <= set(SPLITS)
    assert check_saved(out, [p1, p2]).ok
    # re-running gives identical assignments
    again = make_splits([p1, p2], tmp_path / "again", seed=0)
    assert (
        json.loads((out / "repo.json").read_text())["assignment"]
        == json.loads((tmp_path / "again" / "repo.json").read_text())["assignment"]
    )
    assert again["repos_per_split"] == summary["repos_per_split"]
