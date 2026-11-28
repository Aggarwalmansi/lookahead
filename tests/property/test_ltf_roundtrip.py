"""Day 1 acceptance: LTF round-trip property test.

For any valid session, write -> read returns an equal session, the file
validates cleanly, and a second write is byte-identical (deterministic).
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from lookahead.ltf.io import LTFWriter, read_sessions, write_sessions
from lookahead.ltf.schema import Session
from lookahead.ltf.validate import check_session, validate_file
from tests.strategies.ltf import sessions


@given(st.lists(sessions(), max_size=3, unique_by=lambda s: s.session_id))
def test_jsonl_roundtrip(sess: list[Session]) -> None:
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "t.ltf.jsonl"
        write_sessions(p, sess)
        back = read_sessions(p)
        assert back == sess
        first = p.read_bytes()
        write_sessions(p, back)
        assert p.read_bytes() == first
        rep = validate_file(p)
        assert rep.ok, rep.errors
        assert rep.sessions == len(sess)


@given(sessions())
def test_model_json_roundtrip(s: Session) -> None:
    assert Session.model_validate_json(s.model_dump_json()) == s
    assert Session.model_validate(json.loads(s.model_dump_json())) == s


@given(sessions())
def test_generated_sessions_pass_semantic_checks(s: Session) -> None:
    assert check_session(s) == []


@given(sessions())
def test_streaming_writer_with_final_header(s: Session) -> None:
    """Live writing: header, steps, events, then an updated header at the end."""
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "live.ltf.jsonl"
        opening = s.header().model_copy(update={"ended_at": None})
        with LTFWriter(p) as w:
            w.begin(opening)
            for i, step in enumerate(s.steps):
                w.step(s.session_id, step)
                if i < len(s.events):
                    w.event(s.session_id, s.events[i])
            for ev in s.events[len(s.steps) :]:
                w.event(s.session_id, ev)
            w.end(s.header())
        (back,) = read_sessions(p)
        assert back == s
