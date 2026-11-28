"""LTF JSONL reading and writing (PRD Section 4, "Storage and privacy").

File layout: one JSON record per line, each tagged with ``"record"``:

* ``{"record": "session", ...SessionHeader}`` opens a session. A later
  ``session`` record with the same ``session_id`` replaces the header (used to
  write ``ended_at``/``outcome`` at session end without rewriting the file).
* ``{"record": "step", "session_id": ..., ...Step}`` appends a step.
* ``{"record": "event", "session_id": ..., ...Event}`` appends an event.

A file may hold several sessions, interleaved. Steps and events keep file
order. Writers are append-only and ``fsync`` when a session ends or the
writer closes.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Iterator
from pathlib import Path
from types import TracebackType
from typing import IO, Any, Self

from pydantic import BaseModel

from lookahead.ltf.schema import Event, Session, SessionHeader, Step

RECORD_SESSION = "session"
RECORD_STEP = "step"
RECORD_EVENT = "event"


class LTFReadError(ValueError):
    def __init__(self, path: str, lineno: int, message: str) -> None:
        super().__init__(f"{path}:{lineno}: {message}")
        self.path = path
        self.lineno = lineno


def _dumps(record: str, model: BaseModel, session_id: str | None = None) -> str:
    data: dict[str, Any] = {"record": record}
    if session_id is not None:
        data["session_id"] = session_id
    data.update(model.model_dump(mode="json"))
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class LTFWriter:
    """Append-only LTF writer. Use as a context manager."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh: IO[str] = self.path.open("a", encoding="utf-8")

    def _write(self, line: str) -> None:
        self._fh.write(line + "\n")

    def begin(self, header: SessionHeader) -> None:
        self._write(_dumps(RECORD_SESSION, SessionHeader.model_validate(header.model_dump())))

    def step(self, session_id: str, step: Step) -> None:
        self._write(_dumps(RECORD_STEP, step, session_id))

    def event(self, session_id: str, event: Event) -> None:
        self._write(_dumps(RECORD_EVENT, event, session_id))

    def end(self, header: SessionHeader) -> None:
        """Write the final header and fsync."""
        self.begin(header)
        self.sync()

    def session(self, session: Session) -> None:
        """Write a complete session."""
        self.begin(session.header())
        for st in session.steps:
            self.step(session.session_id, st)
        for ev in session.events:
            self.event(session.session_id, ev)

    def sync(self) -> None:
        self._fh.flush()
        os.fsync(self._fh.fileno())

    def close(self) -> None:
        if not self._fh.closed:
            self.sync()
            self._fh.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


def write_sessions(path: str | Path, sessions: Iterable[Session]) -> None:
    """Write sessions to ``path``, replacing any existing file."""
    p = Path(path)
    if p.exists():
        p.unlink()
    with LTFWriter(p) as w:
        for s in sessions:
            w.session(s)


def iter_records(path: str | Path) -> Iterator[tuple[int, dict[str, Any]]]:
    """Yield ``(lineno, record)`` for each non-blank line. Raises on bad JSON."""
    p = str(path)
    with open(p, encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, start=1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as e:
                raise LTFReadError(p, lineno, f"invalid JSON: {e.msg}") from e
            if not isinstance(obj, dict) or "record" not in obj:
                raise LTFReadError(p, lineno, "record must be an object with a 'record' field")
            yield lineno, obj


def read_sessions(path: str | Path) -> list[Session]:
    """Read all sessions in file order. Raises :class:`LTFReadError` on error."""
    p = str(path)
    headers: dict[str, dict[str, Any]] = {}
    steps: dict[str, list[dict[str, Any]]] = {}
    events: dict[str, list[dict[str, Any]]] = {}
    order: list[str] = []
    for lineno, obj in iter_records(path):
        kind = obj.pop("record")
        if kind == RECORD_SESSION:
            sid = obj.get("session_id")
            if not isinstance(sid, str):
                raise LTFReadError(p, lineno, "session record without session_id")
            try:
                SessionHeader.model_validate(obj)
            except ValueError as e:
                raise LTFReadError(p, lineno, str(e)) from e
            if sid not in headers:
                order.append(sid)
                steps[sid] = []
                events[sid] = []
            headers[sid] = obj
        elif kind in (RECORD_STEP, RECORD_EVENT):
            sid = obj.pop("session_id", None)
            if not isinstance(sid, str) or sid not in headers:
                raise LTFReadError(p, lineno, f"{kind} record before its session header")
            (steps if kind == RECORD_STEP else events)[sid].append(obj)
        else:
            raise LTFReadError(p, lineno, f"unknown record type {kind!r}")
    out: list[Session] = []
    for sid in order:
        try:
            out.append(
                Session.model_validate({**headers[sid], "steps": steps[sid], "events": events[sid]})
            )
        except ValueError as e:
            raise LTFReadError(p, 0, f"session {sid}: {e}") from e
    return out
