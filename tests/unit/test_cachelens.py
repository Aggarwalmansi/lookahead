"""Prompt-cache analyzer (PRD 11): pricing, radix tree, provider policies,
planted breakers and the usage-level audit."""

from __future__ import annotations

import random
import re
from datetime import date
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lookahead.cachelens.breakers import (
    Breaker,
    PromptRecord,
    audit_prompts,
    classify,
    is_volatile_change,
)
from lookahead.cachelens.pricing import call_cost, load_pricing
from lookahead.cachelens.providers import AnthropicPolicy, gemini_policy, openai_policy
from lookahead.cachelens.radix import RadixTree, Segment, approx_tokens, blockify
from lookahead.cachelens.usage import audit_session, audit_sessions
from lookahead.ingest.claude_code_logs import ingest_dir
from lookahead.ltf.schema import (
    Event,
    EventKind,
    LLMCall,
    SegmentKind,
    Session,
    Source,
    Step,
    TimingQuality,
)

K = SegmentKind
FIX = Path(__file__).resolve().parents[1] / "fixtures"
PRICING = load_pricing()

# -- pricing ------------------------------------------------------------------


def test_every_price_is_sourced_and_dated() -> None:
    assert PRICING.models
    for name, m in PRICING.models.items():
        assert m.source_url.startswith("https://"), name
        assert date.fromisoformat(m.verified_on) <= date(2026, 12, 31), name
        assert m.base.input > 0
        assert m.base.output > 0
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}\+[0-9a-f]{8}", PRICING.label)


def test_prices_match_official_pages() -> None:
    """Values as quoted on the providers' pages on 2026-12-24 (first read: CORRECTIONS 20)."""
    opus = PRICING.models["claude-opus-5-5"].base
    assert (opus.input, opus.cache_write, opus.cache_read, opus.output) == (
        4.0,
        {"5m": 5.0, "1h": 8.0},
        0.20,
        20.0,
    )
    haiku = PRICING.models["claude-haiku-5-5"]
    assert haiku.prices(100_000).input == 0.10
    assert haiku.prices(100_001).input == 0.50
    carbon = PRICING.models["gemini-4-carbon"]
    assert carbon.prices(on=date(2026, 11, 30)).input == 2.0
    assert carbon.prices(on=date(2026, 12, 1)).input == 4.0
    assert carbon.prices(on=date(2027, 1, 11)).write_price("5m") == 4.0
    assert carbon.prices(on=date(2027, 1, 12)).write_price("5m") == 5.0
    sol = PRICING.models["gpt-6.2-sol"]
    assert sol.prices(272_000).write_price("30m") == 2.50
    assert sol.prices(272_001).write_price("30m") == 5.0


def test_lookup_prefix_and_unknown() -> None:
    assert PRICING.lookup("claude-opus-5-5-20261101") is PRICING.models["claude-opus-5-5"]
    assert PRICING.lookup("claude-opus-5") is PRICING.models["claude-opus-5"]
    assert PRICING.lookup("mystery-model") is None
    assert PRICING.lookup("claude-opus-5-6") is PRICING.models["claude-opus-5-6"]
    # A newer version is another model, not a dated snapshot of an older one.
    assert PRICING.lookup("claude-opus-5-99") is None
    assert PRICING.lookup("claude-opus-5-99-20270101") is None
    assert PRICING.lookup(None) is None


def test_call_cost_by_hand() -> None:
    lc = LLMCall(
        step_idx=0,
        model="claude-opus-5-5",
        input_tokens=1_000,
        cache_read_tokens=100_000,
        cache_write_tokens=10_000,
        cache_write_1h_tokens=4_000,
        output_tokens=2_000,
    )
    want = (1_000 * 4 + 100_000 * 0.2 + 6_000 * 5 + 4_000 * 8 + 2_000 * 20) / 1e6
    assert call_cost(lc, PRICING) == pytest.approx(want)
    assert call_cost(lc.model_copy(update={"model": "unknown"}), PRICING) is None
    assert call_cost(lc.model_copy(update={"input_tokens": None}), PRICING) is None
    # OpenAI has no 5m/1h write keys: writes fall back to its cheapest write price
    oa = lc.model_copy(update={"model": "gpt-6.2-astra", "cache_write_1h_tokens": None})
    assert call_cost(oa, PRICING) == pytest.approx(
        (1_000 * 8 + 100_000 * 0.4 + 10_000 * 10 + 2_000 * 40) / 1e6
    )


def test_1h_writes_cannot_exceed_total() -> None:
    with pytest.raises(ValueError, match="cache_write_1h_tokens"):
        LLMCall(step_idx=0, cache_write_tokens=1, cache_write_1h_tokens=2)


# -- radix tree ------------------------------------------------------------------


def words(rng: random.Random, n: int) -> str:
    return " ".join(
        rng.choice(["alpha", "beta", "gamma", "delta", "pytest", "src"]) for _ in range(n)
    )


def test_blocks_are_chained() -> None:
    rng = random.Random(1)
    sys_ = Segment(K.SYSTEM, words(rng, 100))
    a = blockify([sys_, Segment(K.USER, words(rng, 200))])
    b = blockify([sys_, Segment(K.USER, words(rng, 200))])
    n_sys = a.segment_end_blocks[0]
    assert a.hashes[:n_sys] == b.hashes[:n_sys]
    assert a.hashes[n_sys] != b.hashes[n_sys]
    assert a.n_tokens == sum(a.block_tokens) == len(approx_tokens(sys_.text)) + 399
    # an identical later block after a divergence still hashes differently (chained)
    c = blockify([Segment(K.SYSTEM, "x"), Segment(K.USER, "same")])
    d = blockify([Segment(K.SYSTEM, "y"), Segment(K.USER, "same")])
    assert c.hashes[1] != d.hashes[1]


def test_radix_expiry_and_refresh() -> None:
    p = blockify([Segment(K.SYSTEM, words(random.Random(2), 300))])
    t = RadixTree()
    assert t.longest(p, 0) == 0
    t.insert(p, 3, now=0, ttl_s=10)
    assert t.longest(p, 5) == 3
    assert t.longest(p, 10) == 0  # expired at exactly t + ttl
    t.refresh(p, 3, now=9, ttl_s=10)
    assert t.longest(p, 15) == 3
    assert len(t) == 1
    t.insert(p, 0, now=0, ttl_s=10)  # no-op
    assert len(t) == 1


# -- provider policies -------------------------------------------------------------


def test_anthropic_breakpoints_min_and_ttl() -> None:
    rng = random.Random(3)
    sys_ = Segment(K.SYSTEM, words(rng, 600))
    p1 = blockify([sys_, Segment(K.USER, words(rng, 50))])
    pol = AnthropicPolicy(breakpoint_segments=(0, -1), ttl_s=300, min_tokens=512)
    assert pol.lookup(p1, 0) == 0
    pol.insert(p1, 0)
    p2 = blockify([sys_, Segment(K.USER, words(rng, 50))])  # same system, new message
    assert pol.lookup(p2, 100) == p1.tokens_upto(p1.segment_end_blocks[0])
    assert pol.lookup(p1, 200) == p1.n_tokens  # whole prompt was a breakpoint
    assert pol.lookup(p1, 200 + 300) == 0  # the hit at 200 refreshed, then expired
    small = AnthropicPolicy(min_tokens=10_000)
    small.insert(p1, 0)
    assert small.lookup(p1, 1) == 0
    with pytest.raises(ValueError, match="1 to 4"):
        AnthropicPolicy(breakpoint_segments=(0, 1, 2, 3, -1))


def test_automatic_policies() -> None:
    rng = random.Random(4)
    p = blockify([Segment(K.SYSTEM, words(rng, 700)), Segment(K.USER, words(rng, 700))])
    oa = openai_policy(legacy=True)
    oa.insert(p, 0)
    got = oa.lookup(p, 60)
    assert got % 128 == 0
    assert p.n_tokens - 128 < got <= p.n_tokens
    assert oa.lookup(p, 60 + 1800) == 0
    gm = gemini_policy(ttl_s=60)
    gm.insert(p, 0)
    assert gm.lookup(p, 1) == 0  # below Gemini 4's 4,096 minimum
    tiny = blockify([Segment(K.USER, "hi")])
    oa.insert(tiny, 0)
    assert oa.lookup(tiny, 1) == 0


# -- planted breakers (acceptance: 5 types, 100% detection, 0 false breaks) ---------

TTL = 300.0
PLANTS = [
    Breaker.VOLATILE_SYSTEM,
    Breaker.TOOLS_CHANGED,
    Breaker.HISTORY_REWRITTEN,
    Breaker.TTL_EXPIRY,
    Breaker.MODEL_SWITCH,
]


def _stamp(rng: random.Random) -> str:
    kind = rng.randrange(3)
    if kind == 0:
        mo, d, h, mi = (
            rng.randint(1, 12),
            rng.randint(1, 28),
            rng.randint(0, 23),
            rng.randint(0, 59),
        )
        return f"2026-{mo:02d}-{d:02d}T{h:02d}:{mi:02d}:00Z"
    if kind == 1:
        h = f"{rng.getrandbits(128):032x}"
        return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"
    return "".join(
        rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789") for _ in range(16)
    )


def conversation(seed: int, turns: int, plant: Breaker | None, at: int) -> list[PromptRecord]:
    rng = random.Random(seed)
    stamp = _stamp(rng)
    base_sys = "You are a careful coding agent. " + words(rng, rng.randint(50, 200))
    tools = [f"tool_{i}: {words(rng, 20)}" for i in range(rng.randint(3, 12))]
    model = "claude-opus-5-5"
    history: list[Segment] = []
    out: list[PromptRecord] = []
    t = 0.0
    for turn in range(turns):
        gap = rng.uniform(1.0, TTL / 2)
        if turn == at and plant is not None:
            if plant == Breaker.VOLATILE_SYSTEM:
                old = stamp
                while stamp == old:
                    stamp = _stamp(rng)
            elif plant == Breaker.TOOLS_CHANGED:
                if rng.random() < 0.5 and len(tools) > 1:
                    i = rng.randrange(len(tools) - 1)
                    tools[i], tools[i + 1] = tools[i + 1], tools[i]
                else:
                    tools.append(f"tool_new: {words(rng, 20)}")
            elif plant == Breaker.HISTORY_REWRITTEN:
                if rng.random() < 0.5:
                    keep = rng.randrange(len(history))
                    history = [*history[:keep], Segment(K.HISTORY, "summary " + words(rng, 30))]
                else:
                    i = rng.randrange(len(history))
                    old_seg = history[i]
                    history[i] = Segment(old_seg.kind, old_seg.text + " edited")
            elif plant == Breaker.TTL_EXPIRY:
                gap = TTL + rng.uniform(1, 10_000)
            elif plant == Breaker.MODEL_SWITCH:
                model = "claude-sonnet-5-5"
        t += gap
        history = [
            *history,
            Segment(K.USER, words(rng, rng.randint(5, 80))),
            Segment(K.ASSISTANT, words(rng, rng.randint(5, 80))),
            Segment(K.TOOL_RESULT, words(rng, rng.randint(5, 200))),
        ]
        segs = (
            Segment(K.TOOLS, "\n".join(tools)),
            Segment(K.SYSTEM, f"{base_sys} Session {stamp}."),
            *history,
        )
        out.append(PromptRecord(t=t, model=model, segments=segs))
    return out


@given(seed=st.integers(0, 2**32), turns=st.integers(2, 12))
def test_stable_conversations_have_zero_breaks(seed: int, turns: int) -> None:
    prompts = conversation(seed, turns, None, -1)
    assert audit_prompts(prompts, TTL) == []
    # the provider simulation agrees: every call after the first reads the whole
    # previous prompt from cache
    pol = AnthropicPolicy(breakpoint_segments=(-1,), ttl_s=TTL, min_tokens=0)
    for i, p in enumerate(prompts):
        blocks = blockify(p.segments)
        cached = pol.lookup(blocks, p.t)
        if i:
            assert cached == blockify(prompts[i - 1].segments).n_tokens
        pol.insert(blocks, p.t)


@given(
    seed=st.integers(0, 2**32),
    turns=st.integers(3, 10),
    plant=st.sampled_from(PLANTS),
    data=st.data(),
)
def test_planted_breakers_detected(
    seed: int, turns: int, plant: Breaker, data: st.DataObject
) -> None:
    at = data.draw(st.integers(1, turns - 1))
    prompts = conversation(seed, turns, plant, at)
    found = audit_prompts(prompts, TTL, PRICING.models["claude-opus-5-5"])
    assert [(f.index, f.kind) for f in found] == [(at, plant)]
    f = found[0]
    assert f.tokens_lost > 0
    assert f.usd_lost is not None
    assert f.usd_lost > 0
    assert f.fix


def test_planted_detection_rate_table() -> None:
    """Deterministic 5 x 200 sweep reported in PROGRESS: 100% per type."""
    for plant in PLANTS:
        hits = 0
        for seed in range(200):
            at = 1 + seed % 5
            found = audit_prompts(conversation(seed, 7, plant, at), TTL)
            hits += [(f.index, f.kind) for f in found] == [(at, plant)]
        assert hits == 200, plant


def test_system_edit_is_not_volatile() -> None:
    a = PromptRecord(0, "m", (Segment(K.SYSTEM, "You are a helpful agent. Be brief."),))
    b = PromptRecord(1, "m", (Segment(K.SYSTEM, "You are a helpful agent. Be thorough."),))
    f = classify(a, b, 1)
    assert f is not None
    assert f.kind == Breaker.SYSTEM_EDITED
    assert is_volatile_change("now 2026-01-01T10:00:00Z ok", "now 2026-01-01T10:05:00Z ok")
    assert is_volatile_change(
        "id 3f2a9c81-aaaa-4bbb-8ccc-0123456789ab", "id 0a1b2c3d-1111-4222-8333-444455556666"
    )
    assert not is_volatile_change("same", "same")
    assert not is_volatile_change("run tests", "run the tests")


def test_truncated_history_is_rewrite() -> None:
    s, u1, u2 = Segment(K.SYSTEM, "s"), Segment(K.USER, "a"), Segment(K.USER, "b")
    f = classify(PromptRecord(0, "m", (s, u1, u2)), PromptRecord(1, "m", (s, u1)), 1)
    assert f is not None
    assert f.kind == Breaker.HISTORY_REWRITTEN


# -- usage level ----------------------------------------------------------------------


def _llm(i: int, t: float, read: int, write: int, model: str = "claude-opus-5-5") -> Step:
    return Step(
        step_idx=i,
        llm_call=LLMCall(
            step_idx=i,
            t_request=t,
            t_end=t + 1,
            model=model,
            input_tokens=10,
            cache_read_tokens=read,
            cache_write_tokens=write,
            cache_write_1h_tokens=0,
            output_tokens=5,
        ),
    )


def usage_session() -> Session:
    steps = [
        _llm(0, 0, 0, 5_000),  # first call: writes
        _llm(1, 10, 5_000, 200),  # hit
        _llm(2, 20, 0, 5_300, "claude-sonnet-5-5"),  # model switch
        _llm(3, 30, 5_300, 100),  # hit
        _llm(4, 100, 0, 5_500),  # compaction at 50 -> history rewritten
        _llm(5, 1000, 0, 5_600),  # gap 899 s > 5 min -> ttl expiry
        _llm(6, 1010, 100, 5_600),  # unknown
    ]
    return Session(
        session_id="u",
        source=Source.CLAUDE_CODE_LOG,
        agent="claude-code",
        repo_id="r",
        timing_quality=TimingQuality.APPROXIMATE,
        steps=steps,
        events=[Event(kind=EventKind.COMPACTION, t=50.0)],
    )


def test_usage_breaks_classified() -> None:
    a = audit_session(usage_session(), PRICING)
    assert a.calls == 7
    assert [(b.step_idx, b.kind) for b in a.breaks] == [
        (2, "model_switch"),
        (4, "history_rewritten"),
        (5, "ttl_expiry"),
        (6, "unknown"),
    ]
    sw = a.breaks[0]
    assert sw.expected_tokens == 10 + 5_000 + 200
    assert sw.missing_tokens == sw.expected_tokens
    assert sw.usd_lost == pytest.approx(sw.missing_tokens * (2.50 - 0.10) / 1e6)  # sonnet prices
    assert set(a.by_kind()) == {"model_switch", "history_rewritten", "ttl_expiry", "unknown"}
    assert a.hit_rate == pytest.approx(a.cache_read_tokens / a.prompt_tokens)


def test_usage_ttl_uses_1h_after_1h_writes() -> None:
    s = usage_session()
    steps = [
        st_.model_copy(
            update={
                "llm_call": st_.llm_call.model_copy(
                    update={"cache_write_1h_tokens": st_.llm_call.cache_write_tokens}
                )
            }
        )
        for st_ in s.steps
        if st_.llm_call is not None
    ]
    a = audit_session(s.model_copy(update={"steps": steps}), PRICING)
    assert dict(a.by_kind())["unknown"]["breaks"] == 2  # 899 s gap is inside a 1-hour TTL


def test_usage_level_runs_on_claude_code_fixtures() -> None:
    """Acceptance: usage-level analysis runs on the redacted real fixtures."""
    sessions = [r.session for r in ingest_dir(FIX / "claude_code" / "projects")]
    a = audit_sessions(sessions, PRICING)
    assert a.calls > 100
    assert a.hit_rate is not None
    assert 0 < a.hit_rate <= 1
    for b in a.breaks:
        assert b.cache_read_tokens < 0.5 * b.expected_tokens
        assert b.usd_lost is not None
        assert b.usd_lost >= 0
    assert any(
        lc.cache_write_1h_tokens for s in sessions for st_ in s.steps if (lc := st_.llm_call)
    )


def test_ttl_split_kept_by_redactor_and_ingester() -> None:
    from lookahead.ingest.claude_code_logs import _cache_1h
    from lookahead.ingest.redact import _usage

    u = {
        "input_tokens": 1,
        "cache_creation_input_tokens": 10,
        "cache_creation": {
            "ephemeral_1h_input_tokens": 7,
            "ephemeral_5m_input_tokens": 3,
            "x": "s",
        },
    }
    assert _usage(u)["cache_creation"] == {
        "ephemeral_1h_input_tokens": 7,
        "ephemeral_5m_input_tokens": 3,
    }
    assert "cache_creation" not in _usage({"cache_creation": {"x": "secret"}})
    assert _cache_1h(u) == 7
    assert (
        _cache_1h(
            {"cache_creation_input_tokens": 1, "cache_creation": {"ephemeral_1h_input_tokens": 9}}
        )
        == 1
    )
    assert _cache_1h({"cache_creation_input_tokens": 1}) is None
    assert _cache_1h({"cache_creation": {}}) is None
