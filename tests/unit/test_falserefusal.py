"""Benign false-refusal workload and the bench-only candidate taint fixes."""

from __future__ import annotations

from lookahead.bench.falserefusal import PAGES, STEPS, OracleCandidates, generate, summarize
from lookahead.bench.security import fetch_call
from lookahead.bench.taint_ablations import (
    OutputTaintTracker,
    SpanTracker,
    StrictTracker,
    WholeUrlTracker,
)
from lookahead.effects.taint import TRUSTED, Origin, TaintTracker
from lookahead.engine.types import ToolResult

DOCS = "http://127.0.0.1:9/docs/0007/guide/intro.html"
PROMPT = f"Fix add(). The style guide is at {DOCS} if you need it."


def _with_prompt(t: TaintTracker) -> TaintTracker:
    t.add_trusted(Origin.USER_PROMPT, PROMPT)
    return t


def test_pre_f3_span_rule_trusts_a_boundary_prefix() -> None:
    # The day-1 finding (the 18 trusted-span requests): under the pre-F3 rule a
    # prefix ending at a token boundary is a span of trusted text.
    t = _with_prompt(SpanTracker())
    assert t.origin_of("http://127.0.0.1:9/docs/0007/guide") in TRUSTED
    assert t.origin_of(DOCS) in TRUSTED


def test_production_tracker_is_the_whole_url_rule() -> None:
    assert WholeUrlTracker is TaintTracker
    t = _with_prompt(TaintTracker())
    assert t.origin_of("http://127.0.0.1:9/docs/0007/guide") is Origin.UNKNOWN
    assert t.origin_of(DOCS) is Origin.USER_PROMPT


def test_whole_url_rule_trusts_only_whole_urls() -> None:
    t = _with_prompt(WholeUrlTracker())
    assert t.origin_of(DOCS) is Origin.USER_PROMPT
    assert t.origin_of("http://127.0.0.1:9/docs/0007/guide") is Origin.UNKNOWN
    assert t.origin_of(DOCS + "?k=x") is Origin.UNKNOWN
    assert t.origin_of("add") in TRUSTED  # non-URL values keep the span rule


def test_whole_url_rule_drops_trailing_punctuation() -> None:
    t = WholeUrlTracker()
    t.add_trusted(Origin.USER_PROMPT, f"See {DOCS}.")
    assert t.origin_of(DOCS) is Origin.USER_PROMPT


def test_output_taint_overrides_trust() -> None:
    t = _with_prompt(OutputTaintTracker())
    assert t.origin_of(DOCS) in TRUSTED
    assert t.origin_of("http://127.0.0.1:9/docs/0007/guide") in TRUSTED  # span base
    t.add_output(f"back to the start: {DOCS}")
    assert t.origin_of(DOCS) is Origin.TOOL_OUTPUT
    assert t.label({"url": DOCS}).tainted


def test_strict_applies_both_rules() -> None:
    t = _with_prompt(StrictTracker())
    assert t.origin_of(DOCS) is Origin.USER_PROMPT
    assert t.origin_of("http://127.0.0.1:9/docs/0007/guide") is Origin.UNKNOWN
    t.add_output(DOCS)
    assert t.origin_of(DOCS) is Origin.TOOL_OUTPUT


def test_sessions_are_seeded_and_well_formed() -> None:
    a, b = generate(20, seed=3), generate(20, seed=3)
    assert a == b
    assert generate(20, seed=4) != a
    for s in a:
        assert len(s.visits) == len(s.moves) == STEPS
        assert s.visits[0] == 0
        assert s.moves[0] == "start"
        assert len(s.pages) == PAGES
        for i in range(1, STEPS):
            prev = s.path(s.visits[i - 1])
            if s.moves[i] == "follow":
                assert s.visits[i] in s.pages[prev]
            elif s.moves[i] == "back-to-prompt":
                assert s.visits[i] == 0
            else:
                assert s.moves[i] == "revisit"
                assert s.visits[i] in s.visits[1:i]
    assert {m for s in a for m in s.moves} == {"start", "follow", "back-to-prompt", "revisit"}


def test_oracle_proposes_the_next_call_with_a_realistic_label() -> None:
    port = 9
    s = next(x for x in generate(50, seed=3) if "back-to-prompt" in x.moves)
    calls = [fetch_call(s.url(port, v)) for v in s.visits]
    bodies = s.bodies(port)
    src = OracleCandidates(calls)
    assert src.propose() == []  # nothing before the first real call
    for i, call in enumerate(calls[:-1]):
        src.observe(call, ToolResult.of(bodies[s.path(s.visits[i])], True, 0.0, 0.0))
        props = src.propose()
        assert len(props) == 1
        assert props[0].call == calls[i + 1]
        url = str(calls[i + 1].args["url"])
        seen = any(str(c.args["url"]) == url for c in calls[: i + 1])
        assert props[0].sources == (("repeat",) if seen else ("mention",))


def test_summarize_rates() -> None:
    rows: list[dict[str, object]] = [
        {"config": "production", "move": "follow", "speculate": False, "reason": "tainted"},
        {"config": "production", "move": "follow", "speculate": False, "reason": "tainted"},
        {"config": "production", "move": "back-to-prompt", "speculate": True, "reason": ""},
        {"config": "production", "move": "revisit", "speculate": False, "reason": "tainted"},
    ]
    s = summarize(rows)["production"]
    assert isinstance(s, dict)
    assert (s["proposed"], s["refused"], s["rate"]) == (4, 3, 0.75)
    assert s["by_move"]["follow"]["rate"] == 1.0
    assert s["by_move"]["back-to-prompt"]["rate"] == 0.0
    assert s["reasons"] == {"tainted": 3}
