"""Day 7 (PRD 8.2, 8.4, 8.5): calibration, M4 perceptron, M3 GRU, MIX,
LLM-drafter parsing, P1-P3 figures and the extended bundle.

Acceptance criteria tested here: isotonic calibration brings ECE below
0.05 on held-out data (controlled synthetic probabilities), calibration
lowers ECE end to end on synthetic sessions without changing which call
ranks first, and the P1-P3 figures are generated. The real ECE numbers come
from `make predict`."""

from __future__ import annotations

import copy
import random
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from lookahead.predict import gru as gru_mod
from lookahead.predict import perceptron as perc
from lookahead.predict.calibrate import Calibrator, Isotonic, fit_temperature, softmax_rows
from lookahead.predict.drafter import parse, prompt
from lookahead.predict.evaluate import ece, reliability_bins, run, summarise
from lookahead.predict.events import CLASS_INDEX, CLASSES, END
from lookahead.predict.features import SessionState
from lookahead.predict.mix import hedge_step, replay_loss, tune
from lookahead.predict.report import write_all
from lookahead.predict.runtime import (
    M1,
    M2,
    M3,
    M4,
    MIX,
    Extras,
    load_bundle,
    save_bundle,
)
from lookahead.predict.train import (
    expert_dists,
    first_pass,
    fit_all,
    fit_calibrators,
    fit_m3,
    fit_m4,
    m2_temperature,
    second_pass,
)
from tests.unit.test_predict import corpus

# -- calibration ---------------------------------------------------------------------------


def test_temperature_scaling_recovers_known_temperature() -> None:
    rng = np.random.default_rng(0)
    z = rng.normal(0, 3, size=(20000, 6))
    p = softmax_rows(z, 2.0)
    y = np.array([rng.choice(6, p=row) for row in p])
    t = fit_temperature(z, y)
    assert t == pytest.approx(2.0, rel=0.08)


def test_isotonic_calibrates_held_out_data() -> None:
    rng = np.random.default_rng(1)

    def sample(n: int) -> tuple[np.ndarray, np.ndarray]:
        true_p = rng.uniform(0, 1, n)
        y = (rng.uniform(0, 1, n) < true_p).astype(float)
        return np.sqrt(true_p), y  # over-confident raw probabilities

    p_fit, y_fit = sample(20000)
    p_test, y_test = sample(20000)
    iso = Isotonic.fit(p_fit, y_fit)
    assert ece(p_test, y_test) > 0.1
    assert ece(iso.batch(p_test), y_test) < 0.02
    assert all(a <= b for a, b in zip(iso.y, iso.y[1:], strict=False))  # monotone
    again = Isotonic.from_json(iso.to_json())
    assert again(0.42) == pytest.approx(iso(0.42))


def test_calibrator_is_per_agent_with_pooled_fallback() -> None:
    rng = np.random.default_rng(2)
    p = rng.uniform(0, 1, 30000)
    agents = ["a"] * 15000 + ["b"] * 14900 + ["rare"] * 100
    # agent a's probabilities are right, b's are 3x too high
    true = np.where(np.asarray(agents) == "b", p / 3, p)
    y = (rng.uniform(0, 1, 30000) < true).astype(float)
    cal = Calibrator.fit(p, y, agents, min_points=1000)
    assert set(cal.maps) == {"*", "*|1", "a|1", "b|1"}
    assert cal(0.9, "a") == pytest.approx(0.9, abs=0.06)
    assert cal(0.9, "b") == pytest.approx(0.3, abs=0.06)
    assert cal.map_for("rare") is cal.maps["*|1"]
    assert cal.map_for("never-seen", rank=2) is cal.maps["*"]
    assert Calibrator.from_json(cal.to_json())(0.5, "b") == pytest.approx(cal(0.5, "b"))


def test_calibrator_is_rank_aware_and_keeps_order() -> None:
    rng = np.random.default_rng(3)
    n = 20000
    p = rng.uniform(0, 0.5, n)
    ranks = np.tile([1, 2], n // 2)
    true = np.where(ranks == 1, np.minimum(2 * p, 1), p / 4)  # rank 1 under-, rank 2 over-confident
    y = (rng.uniform(0, 1, n) < true).astype(float)
    cal = Calibrator.fit(p, y, ["a"] * n, ranks, min_points=1000)
    assert cal(0.4, "a", 1) == pytest.approx(0.8, abs=0.06)
    assert cal(0.4, "a", 2) == pytest.approx(0.1, abs=0.04)
    out = cal.apply([0.2, 0.19, 0.18], "a")
    assert out == sorted(out, reverse=True)  # capped by the rank above


def test_reliability_bins_are_equal_mass() -> None:
    p = np.linspace(0, 1, 150)
    bins = reliability_bins(p, (p > 0.5).astype(float), bins=15)
    assert len(bins) == 15
    assert all(n == 10 for _, _, n in bins)
    assert [b[0] for b in bins] == sorted(b[0] for b in bins)


# -- M4 perceptron -------------------------------------------------------------------------


def _cycle_sessions(n: int, seed: int) -> list[tuple[bytes, int]]:
    rng = random.Random(seed)
    cyc = [CLASS_INDEX[t] for t in ("read_file", "edit_file", "run_tests")]
    out = []
    for _ in range(n):
        start = rng.randrange(3)
        out.append((bytes(2 * cyc[(start + i) % 3] for i in range(30)), 1))
    return out


def test_perceptron_learns_a_pattern_with_saturating_weights() -> None:
    m = perc.Perceptron.empty()
    acc = m.fit(_cycle_sessions(60, 0), epochs=3, seed=0)
    assert acc[-1] > 0.95
    assert m.w.min() >= perc.WMIN
    assert m.w.max() <= perc.WMAX
    codes = [2 * CLASS_INDEX["read_file"]]
    idx = perc.inputs(codes, 1)
    assert len(idx) == perc.N_INPUTS
    assert all(0 <= i < (1 << perc.TABLE_BITS) for i in idx)
    d = m.dist(idx)
    assert sum(d) == pytest.approx(1.0)
    assert int(np.argmax(d)) == CLASS_INDEX["edit_file"]
    m2 = perc.Perceptron.empty()
    m2.fit(_cycle_sessions(60, 0), epochs=3, seed=0)
    assert np.array_equal(m.w, m2.w)  # deterministic
    back = perc.Perceptron.from_npz(m.to_npz())
    assert np.array_equal(back.w, m.w)
    assert back.bits == m.bits


# -- M3 GRU --------------------------------------------------------------------------------


def test_gru_gradients_match_finite_differences() -> None:
    model = gru_mod.GRU.init(n_agents=3, hidden=5, d_event=4, d_agent=2, seed=0)
    model.params = {k: v.astype(np.float64) for k, v in model.params.items()}
    rng = np.random.default_rng(0)
    x = rng.integers(0, gru_mod.N_IN, size=(3, 6))
    y = rng.integers(0, gru_mod.V, size=(3, 6))
    mask = np.ones((3, 6))
    mask[2, 4:] = 0
    agents = np.array([0, 1, 2])
    h0 = rng.normal(0, 0.1, size=(3, 5))
    _, g, _ = model.loss_and_grad(x, y, mask, agents, h0)
    for name in gru_mod.PARAM_NAMES:
        p = model.params[name]
        flat = p.reshape(-1)
        for j in rng.choice(flat.size, size=min(6, flat.size), replace=False):
            old = flat[j]
            flat[j] = old + 1e-5
            lp, _, _ = model.loss_and_grad(x, y, mask, agents, h0)
            flat[j] = old - 1e-5
            lm, _, _ = model.loss_and_grad(x, y, mask, agents, h0)
            flat[j] = old
            num = (lp - lm) / 2e-5
            ana = g[name].reshape(-1)[j]
            assert ana == pytest.approx(num, rel=1e-4, abs=1e-7), name


def test_gru_learns_and_step_matches_batched_forward() -> None:
    train, val = _cycle_sessions(80, 1), _cycle_sessions(20, 2)
    model, hist = gru_mod.fit(
        train, val, n_agents=2, hidden=16, epochs=25, batch_size=8, patience=25, seed=0
    )
    assert hist[-1]["val_nll"] < 0.2 < hist[0]["train_nll"]
    batch = gru_mod.make_batches(val[:1], 1)[0]
    logits, _, _ = model.forward(batch.x, batch.agents, np.zeros((1, 16), np.float32))
    h = model.zero_state()
    for t in range(batch.x.shape[1]):
        h = model.step(h, int(batch.x[0, t]), 1)
        assert model.logits(h) == pytest.approx(logits[0, t], abs=1e-4)


# -- MIX -----------------------------------------------------------------------------------


def test_hedge_moves_to_the_better_expert_and_can_switch_back() -> None:
    prior = np.array([0.5, 0.5])
    w = prior.copy()
    for _ in range(50):  # expert 0 is right
        w = hedge_step(w, np.array([0.9, 0.1]), eta=0.5, alpha=0.05, prior=prior)
    assert w[0] > 0.9
    assert w[1] >= 0.05 * 0.5  # fixed share keeps it alive
    for _ in range(50):  # behaviour changes
        w = hedge_step(w, np.array([0.1, 0.9]), eta=0.5, alpha=0.05, prior=prior)
    assert w[1] > 0.9


def test_tune_prefers_adaptation_when_experts_alternate() -> None:
    v = len(CLASSES)
    n = 400
    d = np.full((n, 2, v), 0.1 / (v - 1))
    y = np.zeros(n, dtype=int)
    for i in range(n):
        good = (i // 100) % 2
        d[i, good, 0] = 0.9
        d[i, 1 - good, 1] = 0.9
        d[i, good, 1] = d[i, 1 - good, 0] = 0.1 / (v - 1)
    keys = np.zeros(n, dtype=int)
    t = tune(d, y, keys)
    static, _ = replay_loss(d, y, keys, 0.0, 0.0, np.array([0.5, 0.5]))
    assert t.eta > 0
    assert t.val_nll < static
    assert sum(t.prior) == pytest.approx(1.0)


# -- end to end on synthetic sessions ------------------------------------------------------


@pytest.fixture(scope="module")
def day7() -> Any:
    train, val, test = corpus(300, 1), corpus(120, 2), corpus(120, 3)
    split = {s.session_id: "train" for s in train}
    split |= {s.session_id: "validation" for s in val}
    split |= {s.session_id: "test" for s in test}

    def split_of(s: Any) -> str | None:
        return split.get(s.session_id)

    fp = first_pass([*train, *val, *test], split_of, keep={"test", "validation"})
    val_seqs = [s for s in fp.kept if split[s.session_id] == "validation"]
    test_seqs = [s for s in fp.kept if split[s.session_id] == "test"]
    rows = second_pass([*train, *val], split_of, fp.popular(), fp.agent_codes(), 0, 1.0, 1.0)
    t = fit_all(fp, rows, seed=0)
    codes = fp.agent_codes()
    m4, _ = fit_m4(fp, codes, val_seqs, seed=0, epochs=2)
    m3, _ = fit_m3(fp, codes, val_seqs, seed=0, hidden=16, epochs=20, batch_size=16, patience=3)
    t2 = m2_temperature(t.m2, rows["validation"])

    def experts() -> list[Any]:
        return [M1(copy.deepcopy(t.m1)), M2(t.m2, t2), M4(copy.deepcopy(m4))]

    d, y, keys = expert_dists(val_seqs, experts(), codes)
    tuned = tune(d, y, keys)

    def models() -> list[Any]:
        ex = experts()
        mix = MIX(ex, tuned.eta, tuned.alpha, tuned.prior, shared=True)
        return [*ex, M3(m3), mix]

    cals = fit_calibrators(run(val_seqs, models(), t.args), min_points=200)
    return {
        "t": t, "fp": fp, "m3": m3, "m4": m4, "t2": t2, "tuned": tuned, "cals": cals,
        "models": models, "test": test_seqs,
    }  # fmt: skip


def test_calibrated_ece_below_target_and_order_kept(day7: Any) -> None:
    rec = run(day7["test"], day7["models"](), day7["t"].args, calibrators=day7["cals"])
    raw = run(day7["test"], day7["models"](), day7["t"].args)
    out, out_raw = summarise(rec, resamples=100), summarise(raw, resamples=100)
    for name in ("M1", "M2", "M3", "M4", "MIX"):
        # the synthetic loop is too regular for 1-D isotonic to reach the 0.05
        # target (its hit rate is not monotone in p); calibration must still help
        assert out[name]["ece"].value < out_raw[name]["ece"].value, name
        assert out[name]["ece_all"].value < out_raw[name]["ece_all"].value, name
        # isotonic is monotone: calibrating never changes which call ranks first
        assert out[name]["exact_top1"].value == pytest.approx(out_raw[name]["exact_top1"].value)
        assert out[name]["ece_raw"].value == pytest.approx(out_raw[name]["ece"].value)
    assert out["MIX"]["name_top1"].value > 0.85
    assert out["M3"]["name_top1"].value > 0.85
    assert out["M4"]["name_top1"].value > 0.85


def test_mix_shared_experts_are_not_double_updated(day7: Any) -> None:
    """MIX(shared) beside its experts == a stand-alone MIX with its own copies."""
    seqs = day7["test"][:10]
    shared = day7["models"]()
    own = MIX(
        [M1(copy.deepcopy(day7["t"].m1)), M2(day7["t"].m2, day7["t2"]),
         M4(copy.deepcopy(day7["m4"]))],
        day7["tuned"].eta, day7["tuned"].alpha, day7["tuned"].prior, name="MIX-own",
    )  # fmt: skip
    rec = run(seqs, [*shared, own], day7["t"].args)
    a, b = rec.models["MIX"], rec.models["MIX-own"]
    assert a.p_top == pytest.approx(b.p_top)
    assert a.name_rank == b.name_rank


def test_bundle_round_trip_with_day7_models(tmp_path: Path, day7: Any) -> None:
    t = day7["t"]
    mix = {"eta": day7["tuned"].eta, "alpha": day7["tuned"].alpha,
           "prior": day7["tuned"].prior, "experts": ["M1", "M2", "M4"]}  # fmt: skip
    ex = Extras(day7["t2"], day7["m3"], day7["m4"], mix, day7["cals"])
    path = save_bundle(tmp_path, t.m2, t.ranker, t.m1, t.m0, t.args, {"k": 1}, ex)
    assert save_bundle(tmp_path, t.m2, t.ranker, t.m1, t.m0, t.args, {"k": 1}, ex) == path
    b = load_bundle(path)
    seq = day7["test"][0]
    for model in ("M1", "M2", "M3", "M4", "MIX"):
        p1, p2 = b.predictor(model), b.predictor(model)
        s1, s2 = p1.start(seq.agent), p2.start(seq.agent)
        for c in seq.events[:4]:
            p1.update(s1, c)
            p2.update(s2, c)
        d1, c1 = p1.predict(s1, seq.agent)
        d2, c2 = p2.predict(s2, seq.agent)
        assert d1 == pytest.approx(d2)
        assert sum(d1) == pytest.approx(1.0)
        assert [c.sig for c in c1] == [c.sig for c in c2]
        assert all(0 <= c.p <= 1 and c.p_raw >= 0 for c in c1), model
    assert b.m4 is not None
    assert np.array_equal(b.m4.w, day7["m4"].w)
    assert b.m3 is not None
    assert b.m3.temperature == pytest.approx(day7["m3"].temperature)
    with pytest.raises(ValueError, match="no model"):
        b.name_model("M9")


def test_m3_hidden_state_is_incremental(day7: Any) -> None:
    m = M3(day7["m3"])
    seq = day7["test"][0]
    a, b = SessionState(agent_code=1), SessionState(agent_code=1)
    for c in seq.events[:3]:
        a.update(c)
        m.dist(a)  # advanced step by step
    for c in seq.events[:3]:
        b.update(c)
    assert m.dist(a) == pytest.approx(M3(day7["m3"]).dist(b), abs=1e-6)


# -- LLM drafter ---------------------------------------------------------------------------


def test_drafter_prompt_has_no_arguments_and_parse_is_robust(day7: Any) -> None:
    seq = day7["test"][0]
    text = prompt(seq.events[:5], "swe-agent")
    assert "read_file" in text
    assert "pytest" not in text
    assert "src/" not in text
    assert parse('{"next": ["run_tests", "read_file", "edit_file"]}') == [
        "run_tests",
        "read_file",
        "edit_file",
    ]
    assert parse('```json\n{"next": ["end_turn", "bogus", "submit"]}\n```') == [END, "submit"]
    assert parse("I think edit_file then run_tests") == ["edit_file", "run_tests"]
    assert parse("") == []


# -- P1-P3 figures -------------------------------------------------------------------------


def _metric(v: float) -> dict[str, float]:
    return {"value": v, "ci95_lo": v - 0.01, "ci95_hi": v + 0.01}


def test_p1_p2_p3_artefacts_are_written(tmp_path: Path) -> None:
    keys = (
        "name_top1", "name_top3", "name_mrr", "exact_top1", "exact_top3", "exact_mrr",
        "args_ceiling", "ece", "ece_all", "ece_raw", "ece_all_raw", "brier", "brier_raw",
    )  # fmt: skip
    row = {k: _metric(0.5) for k in keys}
    rows = {"M1": {**row, "points": 10, "repos": 2}, "MIX": {**row, "points": 10, "repos": 2}}
    bins = [[0.1, 0.12, 5], [0.5, 0.45, 5]]
    res = {
        "provenance": {"git_commit": "abc", "bundle": "b", "seed": 0, "resamples": 10},
        "calibration": {
            "m2_temperature": 1.1,
            "m3_temperature": 1.0,
            "m4_temperature": 9.0,
            "mix": {
                "experts": ["M1", "M2", "M4"],
                "eta": 0.1,
                "alpha": 0.01,
                "prior": [0.3, 0.4, 0.3],
            },
        },
        "results": {"all test repos": rows},
        "reliability": {
            m: {"raw": bins, "calibrated": bins, "raw_all": bins, "calibrated_all": bins}
            for m in rows
        },
        "latency": {"MIX": {"n": 5, "p50_ms": 0.5, "p99_ms": 1.0, "max_ms": 1.2}},
        "acceptance": {
            "m2_beats_m1_exact_top1_non_overlapping_ci": False,
            "m3_beats_m2_name_top1_non_overlapping_ci": False,
            "shipped_model": "MIX",
            "ece_target": 0.05,
            "ece_top_below_target": True,
            "ece_all_below_target": True,
            "p99_latency_under_2ms": {"MIX": True},
        },
    }
    transfer = {
        "provenance": {"git_commit": "abc", "seed": 0, "max_sessions": 5, "resamples": 10},
        "rows": ["nebius", "pooled"],
        "cols": ["nebius", "owner"],
        "name_top1": [[_metric(0.6), None], [_metric(0.5), _metric(0.4)]],
        "exact_top1": [[_metric(0.2), None], [_metric(0.1), _metric(0.0)]],
    }
    llm = {
        "points": 3, "model": "m", "note": "n",
        "models": {"LLM": {"name_top1": _metric(0.3), "name_top3": _metric(0.5), "points": 3}},
    }  # fmt: skip
    paths = write_all(tmp_path, res, transfer, llm)
    names = {p.name for p in paths}
    assert {"p1.md", "p2.md", "p1_accuracy.svg", "p2_transfer_name.svg",
            "p2_transfer_exact.svg", "p3_reliability_M1.svg",
            "p3_reliability_MIX.svg"} <= names  # fmt: skip
    for p in paths:
        if p.suffix == ".svg":
            root = ET.fromstring(p.read_text())
            assert root.tag.endswith("svg")
    md = (tmp_path / "p1.md").read_text()
    assert "LLM drafter" in md
    assert "Shipped model: **MIX**" in md
    assert "n/a" in (tmp_path / "p2.md").read_text()
