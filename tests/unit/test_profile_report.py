"""Profile report model (PRD 6.4) and the offline HTML report (PRD 14.3)."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from lookahead.clock import VirtualClock
from lookahead.ingest.claude_code_logs import ingest_dir
from lookahead.ltf.io import read_sessions
from lookahead.ltf.schema import Session, TimingQuality
from lookahead.profile.report import ProfileReport, build_report, share_text
from lookahead.ui.html_report import render_html, write_report

FIX = Path(__file__).resolve().parents[1] / "fixtures"
EXACT = FIX / "ltf" / "exact.ltf.jsonl"
NOW = 1_800_000_000.0


def exact() -> list[Session]:
    return read_sessions(EXACT)


def report(sessions: list[Session] | None = None) -> ProfileReport:
    return build_report(
        exact() if sessions is None else sessions, VirtualClock(wall_origin=NOW), source="test"
    )


def test_headline_excludes_subagents_from_totals() -> None:
    r = report()
    assert r.inputs.sessions == 5
    assert r.inputs.subagent_sessions == 1
    assert r.inputs.by_timing == {"exact": 5}
    top = [d for d in r.sessions if not d.is_subagent]
    assert len(top) == 4
    h = r.headline
    assert h.wall_s == pytest.approx(sum(d.wall_s for d in top))
    parts = h.llm_s + h.tool_stall_s + h.human_s + h.overhead_s
    assert parts == pytest.approx(h.wall_s, abs=1e-3)
    assert h.pct_tool == pytest.approx(100 * h.tool_stall_s / h.wall_s)
    assert h.active_s == pytest.approx(h.wall_s - h.human_s)


def test_cache_hit_rate_and_tokens() -> None:
    r = report()
    t = r.headline.tokens
    assert t.input + t.cache_read + t.cache_write > 0
    want = t.cache_read / (t.input + t.cache_read + t.cache_write)
    assert r.headline.cache_hit_rate == pytest.approx(want)
    assert r.headline.spend_usd is None  # no price table given
    assert r.methodology.pricing_version is None
    assert r.cache is not None
    assert r.cache.calls == r.headline.tokens.llm_calls_with_usage


def test_spend_priced_from_table() -> None:
    from lookahead.cachelens.pricing import call_cost, load_pricing

    pricing = load_pricing()
    r = build_report(exact(), VirtualClock(wall_origin=NOW), pricing=pricing, inr_per_usd=90.0)
    calls = [st.llm_call for s in exact() for st in s.steps if st.llm_call]
    priced = [c for c in calls if call_cost(c, pricing) is not None]
    assert r.headline.priced_calls == len(priced) > 0
    assert r.headline.unpriced_calls == len(calls) - len(priced)  # "fixture-model" is unknown
    want = sum(call_cost(c, pricing) or 0 for c in priced)
    assert r.headline.spend_usd == pytest.approx(want)
    assert r.headline.spend_inr == pytest.approx(want * 90.0)
    assert r.methodology.pricing_version == pricing.label
    assert any("90 INR per USD" in n for n in r.methodology.notes)


def test_amdahl_and_distribution() -> None:
    r = report()
    assert r.headline.amdahl.s_max >= 1.0
    q = r.amdahl_distribution
    assert q is not None
    assert q.p50 <= q.p90 <= q.max
    assert q.n == 4


def test_opportunities_ranked_and_concrete() -> None:
    r = report()
    assert r.opportunities, "fixtures contain tests, reads and a permission wait"
    secs = [o.seconds for o in r.opportunities]
    assert secs == sorted(secs, reverse=True)
    assert len(r.opportunities) <= 5
    kinds = {o.kind for o in r.opportunities}
    assert "permission_waits" in kinds
    for o in r.opportunities:
        assert o.seconds > 0
        assert o.title
        assert o.fix


def test_next_step_suggests_hooks_without_exact_timing() -> None:
    approx = [x.session for x in ingest_dir(FIX / "claude_code" / "projects")]
    r = report(approx)
    assert r.inputs.by_timing == {"approximate": 3}
    assert "lookahead hooks install" in r.next_step
    assert any("approximate" in n for n in r.methodology.notes)
    assert "lookahead hooks install" not in report().next_step


def test_empty_input() -> None:
    r = report([])
    assert r.inputs.sessions == 0
    assert r.headline.wall_s == 0
    assert r.amdahl_distribution is None
    assert r.opportunities == []
    assert "No Claude Code sessions" in r.next_step
    render_html(r)  # still renders


def test_untimed_sessions_counted_not_decomposed() -> None:
    s = exact()[0].model_copy(update={"timing_quality": TimingQuality.NONE})
    r = report([s])
    assert r.inputs.untimed_sessions == 1
    assert r.sessions == []


def test_json_round_trip() -> None:
    r = report()
    again = ProfileReport.model_validate_json(r.model_dump_json())
    assert again == r
    assert r.generated_at.timestamp() == NOW


def test_overhead_warning() -> None:
    r = report()
    over = [d for d in r.sessions if d.overhead_frac > 0.05]
    assert over  # 'overlap' has a 3 s tail without end_turn
    assert any("overhead" in w for w in r.warnings)


def test_share_text_is_anonymous() -> None:
    r = report()
    txt = share_text(r)
    assert "Amdahl" in txt
    for d in r.sessions:
        if len(d.session_id) > 10:  # real uuids, not the hand-built fixture names
            assert d.session_id not in txt
    assert "fixture-repo" not in txt


# -- HTML ---------------------------------------------------------------------


class _Collect(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[str] = []
        self.attrs: list[tuple[str, str | None]] = []
        self.ids: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        self.attrs.extend(attrs)
        self.ids.update(v for k, v in attrs if k == "id" and v)


def test_report_renders_offline(tmp_path: Path) -> None:
    """Day 4 acceptance: self-contained, no scripts, no external resources."""
    html = render_html(report())
    p = _Collect()
    p.feed(html)
    assert "script" not in p.tags
    assert "link" not in p.tags
    assert "iframe" not in p.tags
    for k, v in p.attrs:
        if k in {"src", "href", "action", "srcset"} and v:
            assert v.startswith("#"), (k, v)
    assert not re.search(r"url\(\s*['\"]?(https?:|//)", html)
    assert "@import" not in html
    # the only http(s) strings allowed are XML namespaces of inline SVG
    for m in re.finditer(r"https?://[^\s\"'<>]+", html):
        assert m.group(0) == "http://www.w3.org/2000/svg", m.group(0)
    assert p.tags.count("svg") >= 3
    for section in ["headline", "breakdown", "opportunities", "tools", "amdahl", "timeline"]:
        assert section in p.ids, section
    for section in ["cache", "speculation", "methodology"]:
        assert section in p.ids, section
    out = write_report(report(), tmp_path / "sub" / "report.html")
    assert out.read_text(encoding="utf-8") == html


def test_html_escapes_untrusted_strings() -> None:
    r = report()
    r.sessions[0].model = "<img src=x onerror=alert(1)>"
    html = render_html(r)
    assert "<img src=x" not in html
    assert "&lt;img" in html
