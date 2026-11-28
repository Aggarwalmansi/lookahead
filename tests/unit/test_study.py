"""Measurement study (PRD 6.5): sequence statistics, study build and `make study`
end to end on a tiny data dir."""

from __future__ import annotations

import itertools
import json
import math
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

import pytest

from lookahead.cachelens.pricing import load_pricing
from lookahead.ingest import nebius_swe_agent, open_swe_traces
from lookahead.ltf.io import read_sessions, write_sessions
from lookahead.ltf.parquet import compact
from lookahead.profile.sequences import entropy_profile, row_normalised, transitions
from lookahead.profile.study import build_study, load_parquet_source, render
from tests.dataset_rows import nebius_row, open_swe_row, write_parquet

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "tests" / "fixtures"
SCAFFOLDS = ["sweagent", "openhands", "claudecode", "opencode", "minisweagent"]


def test_entropy_known_values() -> None:
    # deterministic alternation: 1 bit marginal, 0 bits given the previous tool
    pts = entropy_profile([["a", "b"] * 50], ks=(0, 1, 2))
    assert pts[0].bits == pytest.approx(1.0)
    assert pts[1].bits == pytest.approx(0.0, abs=0.03)  # only the first call is uncertain
    assert pts[0].events == 100
    assert pts[1].bits_miller_madow >= pts[1].bits
    # four equiprobable tools, independent: 2 bits at k = 0
    seq = ["a", "b", "c", "d"] * 25
    assert entropy_profile([seq], ks=(0,))[0].bits == pytest.approx(2.0)
    assert entropy_profile([], ks=(0, 1))[1].bits == 0.0


def test_entropy_never_increases_with_k_plugin() -> None:
    import random

    rng = random.Random(0)
    seqs = [[rng.choice("abcde") for _ in range(rng.randint(1, 40))] for _ in range(200)]
    bits = [p.bits for p in entropy_profile(seqs)]
    assert all(b2 <= b1 + 1e-12 for b1, b2 in itertools.pairwise(bits))
    assert bits[0] <= math.log2(5) + 1e-9


def test_transitions_and_rows() -> None:
    c = transitions([["a", "b", "a"], ["b", "b"]])
    assert c == Counter({("a", "b"): 1, ("b", "a"): 1, ("b", "b"): 1})
    m = row_normalised(c, ["a", "b", "z"])
    assert m == [[0.0, 1.0, 0.0], [0.5, 0.5, 0.0], [0.0, 0.0, 0.0]]


def make_data_dir(tmp: Path) -> Path:
    """A miniature `make data` result: dataset LTF + manifest, no network."""
    data = tmp / "data"
    raw = tmp / "raw"
    nb = write_parquet(
        [nebius_row(row=i, instance_id=f"o{i % 3}__r-{i}") for i in range(6)], raw / "nb.parquet"
    )
    nebius_swe_agent.ingest([nb], data / "ltf" / "nebius_swe_agent.ltf.jsonl")
    paths = [
        write_parquet(
            [open_swe_row(sc, repo=f"o/r{j}", row=j) for j in range(3)], raw / f"{sc}.parquet"
        )
        for sc in SCAFFOLDS
    ]
    open_swe_traces.ingest(paths, data / "ltf" / "open_swe_traces.ltf.jsonl")
    write_sessions(
        data / "ltf" / "claude_code.ltf.jsonl", read_sessions(FIX / "ltf" / "exact.ltf.jsonl")
    )
    (data / "MANIFEST.json").write_text('{"datasets": {}}\n')
    return data


def test_build_and_render(tmp_path: Path) -> None:
    data = make_data_dir(tmp_path)
    pq_dir = data / "ltf" / "parquet"
    for f in ("nebius_swe_agent", "open_swe_traces"):
        compact(data / "ltf" / f"{f}.ltf.jsonl", pq_dir)
    ds = [
        load_parquet_source("nebius", pq_dir / "nebius_swe_agent"),
        load_parquet_source("open-swe", pq_dir / "open_swe_traces"),
    ]
    timed = read_sessions(data / "ltf" / "claude_code.ltf.jsonl")
    res = build_study(timed, "cc", ds, load_pricing(), {"generated_at": "t"})
    assert [r.source for r in res.t1] == ["cc", "nebius", "open-swe"]
    assert res.t1[1].sessions == 6
    assert res.t1[1].timing == {"none": 6}
    assert res.t1[1].licence == "CC-BY-4.0"
    assert res.t1[2].sessions == 15
    assert {f"open-swe: {sc}" for sc in SCAFFOLDS} <= set(res.f4)
    assert set(res.f5) == {"cc", "nebius", "open-swe"}
    assert res.f1["cc"]["sessions"] == 4  # the subagent is excluded
    assert res.f3["n"] == 4
    assert res.f6["sessions"] >= 1
    # sequences come from Parquet in call order
    calls = sum(len(s) for s in ds[0].sequences.values())
    assert calls == res.t1[1].tool_calls
    md = render(res, "cc", tmp_path / "docs" / "figures")
    for h in ["## T1", "## F1", "## F2", "## F3", "## F4", "## F5", "## F6"]:
        assert h in md
    svgs = sorted((tmp_path / "docs" / "figures").glob("*.svg"))
    assert len(svgs) == 8
    for f in svgs:
        root = ET.fromstring(f.read_text())
        assert root.tag.endswith("svg")
        assert "<style>" in f.read_text()  # standalone colours
        assert f"figures/{f.name}" in md
    json.dumps(res.to_json())  # serialisable


def test_make_study_from_scratch(tmp_path: Path) -> None:
    """Acceptance: the study builds from data on disk with one command, starting
    without Parquet, figures or results (the script compacts what it needs)."""
    data = make_data_dir(tmp_path)
    docs = tmp_path / "docs" / "study"
    cmd = [sys.executable, str(ROOT / "scripts" / "build_study.py"), "--data-dir", str(data),
           "--docs-dir", str(docs)]  # fmt: skip
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert (docs / "study.md").exists()
    assert (data / "results" / "study.json").read_text() == (docs / "study.json").read_text()
    assert (data / "ltf" / "parquet" / "open_swe_traces" / "tool_calls.parquet").exists()
    assert len(list((docs / "figures").glob("*.svg"))) == 8
    # missing data fails with a clear message
    (data / "ltf" / "nebius_swe_agent.ltf.jsonl").unlink()
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, cwd=tmp_path)
    assert proc.returncode != 0
    assert "make data" in proc.stderr
