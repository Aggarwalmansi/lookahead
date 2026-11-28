from __future__ import annotations

import json
import random
from datetime import UTC, datetime
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from lookahead.ingest import nebius_swe_agent, open_swe_traces
from lookahead.ingest.dataset_common import raw_files
from lookahead.ingest.hf_download import (
    NEBIUS,
    OPEN_SWE,
    LicenceError,
    LocalRemote,
    download,
    plan_stratum,
    quotas,
    round_robin,
    update_manifest,
)
from lookahead.ltf.validate import validate_file
from tests.dataset_rows import nebius_row, open_swe_row, write_parquet

NOW = datetime(2026, 11, 29, tzinfo=UTC)


def _strip(row: dict[str, object]) -> dict[str, object]:
    return {k: v for k, v in row.items() if not k.startswith("_")}


@pytest.fixture
def remote(tmp_path: Path) -> LocalRemote:
    root = tmp_path / "hub"
    neb = root / NEBIUS.hf_id / "data"
    for f in range(3):
        rows = [_strip(nebius_row(instance_id=f"o{i % 5}__r{f}-{i}")) for i in range(30)]
        write_parquet(rows, neb / f"train-0000{f}-of-00003.parquet", row_group_size=10)
    (root / NEBIUS.hf_id / "README.md").write_text("card")
    ost = root / OPEN_SWE.hf_id / "data"
    for sc in open_swe_traces.SCAFFOLDS:
        for model in ("m1", "m2"):
            for k in range(2):
                rows = [_strip(open_swe_row(sc, repo=f"o/r{i % 7}", row=i)) for i in range(12)]
                write_parquet(rows, ost / sc / model / "src" / f"train-{k}.parquet")
    return LocalRemote(root)


def test_quotas() -> None:
    assert quotas(["b", "a", "c"], 10) == {"a": 4, "b": 3, "c": 3}
    assert quotas([], 5) == {}


def test_round_robin_visits_groups_in_turn() -> None:
    paths = [f"d/{g}/f{i}" for g in "abc" for i in range(3)]
    out = round_robin(paths, random.Random(1))
    assert sorted(out) == sorted(paths)
    assert len({p.split("/")[1] for p in out[:3]}) == 3  # one per group first
    assert out == round_robin(paths, random.Random(1))


def test_plan_stratum_quota_and_min_units() -> None:
    rgs = {"a/x": [10, 10], "b/y": [10], "c/z": [5]}
    plan = plan_stratum(list(rgs), 12, rgs.__getitem__, random.Random(0), min_units=3)
    assert len(plan.picks) == 12
    assert len(plan.units) >= 3
    assert len(set(plan.picks)) == 12
    small = plan_stratum(["c/z"], 50, rgs.__getitem__, random.Random(0))
    assert len(small.picks) == 5  # cannot exceed what exists


def test_download_nebius_sample(remote: LocalRemote, tmp_path: Path) -> None:
    out = tmp_path / "raw" / "nebius"
    e = download(NEBIUS, remote, out, n=25, seed=0, revision="abc", now=lambda: NOW)
    assert e["sample_size"] == 25
    assert e["revision"] == "abc"
    assert e["licence"] == "cc-by-4.0"
    rows = [r for p in raw_files(out) for r in pq.read_table(p).to_pylist()]
    assert len(rows) == 25
    assert set(rows[0]) == {
        "instance_id",
        "model_name",
        "target",
        "exit_status",
        "trajectory",
        "_file",
        "_row",
        "_revision",
    }
    assert set(rows[0]["trajectory"][0]) == {"role", "text"}  # projected sub-fields only
    assert len({(r["_file"], r["_row"]) for r in rows}) == 25
    # provenance row ids point at the right source rows
    src = pq.read_table(remote.root / NEBIUS.hf_id / rows[0]["_file"]).to_pylist()
    assert src[rows[0]["_row"]]["instance_id"] == rows[0]["instance_id"]
    assert e["downloaded_at"] == NOW.isoformat(timespec="seconds")


def test_download_is_deterministic(remote: LocalRemote, tmp_path: Path) -> None:
    a = download(NEBIUS, remote, tmp_path / "a", n=25, seed=7)
    b = download(NEBIUS, remote, tmp_path / "b", n=25, seed=7)
    c = download(NEBIUS, remote, tmp_path / "c", n=25, seed=8)
    assert a["rows_sha256"] == b["rows_sha256"] != c["rows_sha256"]


def test_download_open_swe_stratified(remote: LocalRemote, tmp_path: Path) -> None:
    out = tmp_path / "raw" / "open_swe"
    e = download(OPEN_SWE, remote, out, n=50, seed=0, min_units=3)
    strata = e["strata"]
    assert isinstance(strata, dict)
    assert sorted(strata) == sorted(open_swe_traces.SCAFFOLDS)
    assert all(v["rows"] == 10 and len(v["units"]) >= 3 for v in strata.values())  # type: ignore[index, arg-type]
    for v in strata.values():
        models = {u["file"].split("/")[2] for u in v["units"]}  # type: ignore[index, union-attr]
        assert models == {"m1", "m2"}  # round-robin across model groups
    assert e["sample_size"] == 50


def test_download_then_ingest(remote: LocalRemote, tmp_path: Path) -> None:
    download(NEBIUS, remote, tmp_path / "n", n=20, seed=0)
    download(OPEN_SWE, remote, tmp_path / "o", n=20, seed=0)
    s1 = nebius_swe_agent.ingest(raw_files(tmp_path / "n"), tmp_path / "n.jsonl")
    s2 = open_swe_traces.ingest(raw_files(tmp_path / "o"), tmp_path / "o.jsonl")
    assert (s1.sessions, s2.sessions, s1.rows_failed, s2.rows_failed) == (20, 20, 0, 0)
    assert validate_file(tmp_path / "n.jsonl").ok
    assert validate_file(tmp_path / "o.jsonl").ok


def test_unclear_licence_refused(tmp_path: Path, remote: LocalRemote) -> None:
    bad = LocalRemote(remote.root, licences={NEBIUS.hf_id: "other"})
    with pytest.raises(LicenceError, match="ask the project owner"):
        download(NEBIUS, bad, tmp_path / "x", n=5, seed=0)
    none = LocalRemote(remote.root, licences={})
    none.licences = {}
    assert none.licence(NEBIUS.hf_id, "r") == "cc-by-4.0"


def test_update_manifest_merges(tmp_path: Path) -> None:
    p = tmp_path / "MANIFEST.json"
    update_manifest(p, "a", {"licence": "cc-by-4.0"})
    update_manifest(p, "b", {"licence": "mit"})
    data = json.loads(p.read_text())
    assert data["manifest_version"] == 1
    assert sorted(data["datasets"]) == ["a", "b"]


def test_missing_columns_are_skipped(tmp_path: Path) -> None:
    root = tmp_path / "hub"
    rows = [{"instance_id": "a__b-1", "trajectory": [{"role": "ai", "text": "x"}]}]
    write_parquet(rows, root / NEBIUS.hf_id / "data" / "t.parquet")
    out = tmp_path / "o"
    e = download(NEBIUS, LocalRemote(root), out, n=1, seed=0)
    assert e["sample_size"] == 1
    assert set(pq.read_table(raw_files(out)[0]).column_names) == {
        "instance_id",
        "trajectory",
        "_file",
        "_row",
        "_revision",
    }
