"""Predictor (PRD 8): sequences, M0/M1/M2, argument candidates, ranker,
causal evaluation with repo-bootstrap CIs, bundles and latency."""

from __future__ import annotations

import copy
import json
import random
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from lookahead.ltf.canonical import short_hash
from lookahead.predict.args import candidates, labels
from lookahead.predict.evaluate import Metric, ece, non_overlapping, run, summarise
from lookahead.predict.events import CLASSES, END, seq_from_records, stream_seqs
from lookahead.predict.features import FEATURE_NAMES, SessionState
from lookahead.predict.ngram import FrequencyModel, KneserNey
from lookahead.predict.runtime import (
    M0,
    M1,
    M2,
    _m1_from_json,
    _m1_to_json,
    load_bundle,
    save_bundle,
)
from lookahead.predict.train import first_pass, fit_all, second_pass

FIX = Path(__file__).resolve().parents[1] / "fixtures"


# -- synthetic sessions as LTF records -------------------------------------------------


def call(
    tool: str,
    raw: str,
    args: dict[str, Any],
    mentions: Sequence[str] = (),
    status: str = "ok",
    test_failed: bool = False,
    traceback: bool = False,
    batch: int = 0,
) -> dict[str, Any]:
    return {
        "tool": tool,
        "tool_raw": raw,
        "args_canonical": args,
        "status": status,
        "batch_idx": batch,
        "output_features": {
            "paths_mentioned_hashes": [short_hash(m) for m in mentions],
            "test_failed": test_failed,
            "has_traceback": traceback,
        },
    }


def session(sid: str, repo: str, steps: list[list[dict[str, Any]] | None], agent: str = "a") -> Any:
    header = {"session_id": sid, "source": "simulated", "agent": agent, "repo_id": repo, "meta": {}}
    recs = []
    for i, calls in enumerate(steps):
        recs.append({"step_idx": i, "llm_call": {"step_idx": i}, "tool_calls": calls or []})
    return seq_from_records(header, recs)


def loop_session(sid: str, repo: str, rng: random.Random) -> Any:
    """edit -> test -> (failure names a file) -> read that file -> edit ..."""
    files = [f"src/m{rng.randint(0, 50)}.py" for _ in range(3)]
    steps: list[list[dict[str, Any]] | None] = [
        [call("read_file", "Read", {"file_path": files[0]})],
    ]
    for _ in range(rng.randint(2, 5)):
        bad = rng.choice(files)
        steps.append(
            [
                call(
                    "edit_file",
                    "Edit",
                    {"file_path": bad, "new_string": {"sha256": "0" * 64, "bytes": 3}},
                )
            ]
        )
        steps.append(
            [
                call(
                    "run_tests",
                    "Bash",
                    {"command": "pytest -q tests/"},
                    mentions=[bad],
                    test_failed=True,
                    traceback=True,
                )
            ]
        )
        steps.append([call("read_file", "Read", {"file_path": bad})])
    steps.append(None)  # end_turn
    return session(sid, repo, steps)


def corpus(n: int, seed: int) -> list[Any]:
    rng = random.Random(seed)
    return [loop_session(f"s{seed}-{i:04d}", f"repo{i % 40}", rng) for i in range(n)]


# -- events -------------------------------------------------------------------------------


def test_mention_candidate_signature_equals_real_call() -> None:
    """The core invariant: a read built from a hashed mention == the real read."""
    s = session(
        "x",
        "r",
        [
            [call("read_file", "Read", {"file_path": "src/a.py"})],
            [call("run_tests", "Bash", {"command": "pytest"}, mentions=["src/b.py"])],
            [call("read_file", "Read", {"file_path": "src/b.py"})],
        ],
    )
    state = SessionState()
    for c in s.events[:2]:
        state.update(c)
    cands = candidates(state, "read_file", "a", {})
    target = s.events[2]
    assert target.sig in {c.sig for c in cands}
    m = next(c for c in cands if c.sig == target.sig)
    assert "mention" in m.srcs
    assert labels(cands, [target]).count(1) == 1


def test_targets_and_end_events() -> None:
    s = session(
        "x",
        "r",
        [
            [
                call("read_file", "Read", {"file_path": "a"}),
                call("search_text", "Grep", {"pattern": "x"}, batch=0),
            ],
            None,
            [call("run_tests", "Bash", {"command": "pytest"})],
        ],
    )
    assert [c.tool for c in s.events] == ["read_file", "search_text", END, "run_tests"]
    tg = list(s.targets())
    assert [(i, [c.tool for c in evs]) for i, evs in tg] == [
        (0, ["read_file", "search_text"]),
        (2, [END]),
        (3, ["run_tests"]),
    ]


def test_stream_seqs_reads_ltf(tmp_path: Path) -> None:
    seqs = list(stream_seqs(FIX / "ltf" / "exact.ltf.jsonl"))
    assert [s.session_id for s in seqs][:3] == ["seq", "par", "overlap"]
    assert seqs[1].events[2].tool == "edit_file"
    assert not seqs[1].events[1].first_in_step  # p2 ran in the same step as p1
    bad = tmp_path / "bad.jsonl"
    lines = (FIX / "ltf" / "exact.ltf.jsonl").read_text().splitlines()
    bad.write_text("\n".join([*lines, lines[1]]) + "\n")  # a 'seq' step after other sessions
    with pytest.raises(ValueError, match="outside its session block"):
        list(stream_seqs(bad))


# -- name models -----------------------------------------------------------------------------


def test_kneser_ney_is_a_distribution_and_learns() -> None:
    m = KneserNey(order=2)
    m.fit([["read_file", "edit_file", "run_tests"] * 20])
    for hist in ([], ["read_file"], ["edit_file"], ["never_seen_tool"]):
        p = m.predict(hist)
        assert sum(p) == pytest.approx(1.0)
        assert min(p) > 0
    p = m.predict(["read_file", "edit_file"])
    assert CLASSES[int(np.argmax(p))] == "run_tests"
    before = m.predict(["git_read"])[CLASSES.index("submit")]
    for _ in range(5):
        m.update_seq(["git_read"], "submit")
    assert m.predict(["git_read"])[CLASSES.index("submit")] > before
    with pytest.raises(ValueError, match="order"):
        KneserNey(order=0)


def test_kneser_ney_continuation_counts() -> None:
    """Unigram level uses continuation counts: 'b' follows 2 distinct tokens."""
    m = KneserNey(order=1)
    m.fit([["a", "b"], ["c", "b"], ["a", "a", "a"]])
    t1 = m.tables[1]
    assert t1[("b",)] == 2  # preceded by a and c
    assert t1[("a",)] == 2  # preceded by <s> and a


def test_frequency_model() -> None:
    m = FrequencyModel()
    m.fit([["read_file", "read_file", END]])
    p = m.predict([])
    assert p[CLASSES.index("read_file")] > p[CLASSES.index(END)] > p[CLASSES.index("submit")]
    assert sum(p) == pytest.approx(1.0)


def test_features_are_causal() -> None:
    s = corpus(1, 3)[0]
    a, b = SessionState(), SessionState()
    for c in s.events[:4]:
        a.update(c)
        b.update(c)
    f = a.name_features()
    for c in s.events[4:]:
        b.update(c)
    assert a.name_features() == f
    assert len(f) == len(FEATURE_NAMES)


# -- training + evaluation end to end ---------------------------------------------------------


@pytest.fixture(scope="module")
def trained() -> Any:
    train, val, test = corpus(300, 1), corpus(80, 2), corpus(120, 3)
    split = {s.session_id: "train" for s in train}
    split |= {s.session_id: "validation" for s in val}
    split |= {s.session_id: "test" for s in test}

    def split_of(s: Any) -> str | None:
        return split.get(s.session_id)

    fp = first_pass([*train, *val, *test], split_of, keep={"test"})
    rows = second_pass([*train, *val], split_of, fp.popular(), fp.agent_codes(), 0, 1.0, 1.0)
    return fit_all(fp, rows, seed=0), fp


def test_edit_test_loop_is_learned(trained: Any) -> None:
    t, fp = trained
    assert len(fp.kept) == 120
    assert fp.sessions_by_split == {"train": 300, "validation": 80, "test": 120}
    assert t.args.recall["run_tests"] == pytest.approx(1.0, abs=0.02)
    rec = run(fp.kept, [M0(t.m0), M1(copy.deepcopy(t.m1)), M2(t.m2)], t.args)
    out = summarise(rec, resamples=200)
    for name in ("M0", "M1", "M2"):
        assert out[name]["points"] == len(rec.repo)
        assert out[name]["repos"] == 40
    # tool after edit is always run_tests, read after a failing test names the file
    assert out["M2"]["name_top1"].value > 0.85
    assert out["M1"]["name_top1"].value > 0.85
    assert out["M2"]["exact_top1"].value > out["M0"]["exact_top1"].value
    m = out["M2"]["exact_top1"]
    assert m.lo <= m.value <= m.hi
    assert out["M2"]["latency_ms_p99"] > 0


def test_bundle_round_trip(tmp_path: Path, trained: Any) -> None:
    t, fp = trained
    path = save_bundle(tmp_path, t.m2, t.ranker, t.m1, t.m0, t.args, {"train_hash": "x"})
    again = save_bundle(tmp_path, t.m2, t.ranker, t.m1, t.m0, t.args, {"train_hash": "x"})
    assert again == path  # content-addressed
    b = load_bundle(path)
    assert b.meta["train_hash"] == "x"
    seq = fp.kept[0]
    for model in ("M0", "M1", "M2"):
        p1, p2 = b.predictor(model), copy.deepcopy(b).predictor(model)
        s1, s2 = p1.start(seq.agent), p2.start(seq.agent)
        for c in seq.events[:3]:
            p1.update(s1, c)
            p2.update(s2, c)
        d1, c1 = p1.predict(s1, seq.agent)
        d2, c2 = p2.predict(s2, seq.agent)
        assert d1 == pytest.approx(d2)
        assert [c.sig for c in c1] == [c.sig for c in c2]
        assert all(0 <= c.p <= 1 for c in c1)
    orig = M1(t.m1).dist(SessionState(tokens=["edit_file"]))
    assert b.predictor("M1").names.dist(SessionState(tokens=["edit_file"])) == pytest.approx(orig)


def test_ece_and_ci_helpers() -> None:
    p = np.array([0.9] * 10 + [0.1] * 10)
    y = np.array([1] * 9 + [0] + [0] * 9 + [1], dtype=float)
    assert ece(p, y, bins=2) == pytest.approx(0.0)
    assert ece(np.array([1.0, 1.0]), np.array([0.0, 0.0])) == pytest.approx(1.0)
    assert non_overlapping(Metric(0.5, 0.45, 0.55), Metric(0.3, 0.2, 0.4))
    assert not non_overlapping(Metric(0.5, 0.35, 0.55), Metric(0.3, 0.2, 0.4))


def test_agent_id_normalises_scaffold() -> None:
    from lookahead.predict.events import agent_id

    assert agent_id({"agent": "claude-code", "meta": {"scaffold": "claudecode"}}) == "claude-code"
    assert agent_id({"agent": "claude-code", "meta": {}}) == "claude-code"
    assert (
        agent_id({"agent": "openhands", "meta": {"scaffold": "sweagent"}}) == "openhands/sweagent"
    )


def test_args_ceiling_reported(trained: Any) -> None:
    t, fp = trained
    out = summarise(run(fp.kept[:30], [M1(copy.deepcopy(t.m1))], t.args), resamples=50)
    c = out["M1"]["args_ceiling"]
    assert out["M1"]["exact_top3"].value <= c.value <= 1.0


def test_loaded_ngram_tokens_are_shared() -> None:
    """One string object per token, however often the JSON repeats it (memory)."""
    m = KneserNey(order=2)
    m.fit([["read_file", "run_tests", "read_file"], ["run_tests", "read_file"]])
    loaded = _m1_from_json(json.loads(json.dumps(_m1_to_json(m))))
    assert loaded.tables == m.tables
    assert loaded.ctx_total == m.ctx_total
    assert loaded.ctx_types == m.ctx_types
    tokens = [t for table in loaded.tables for gram in table for t in gram]
    assert len({id(t) for t in tokens}) == len(set(tokens))
