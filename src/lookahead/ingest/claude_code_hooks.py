"""Claude Code hooks recorder: install / uninstall / status, and spool merger.

See ADR 0012. ``install`` backs up the settings file, then adds one command
hook per event running ``python -I -S <hook_entry.py> <Event>``.
``uninstall`` restores the backup byte-for-byte if the file has not been
edited since install; otherwise it removes only Lookahead's entries (or
restores the backup anyway with ``restore_backup=True``). Every change has a
dry run that returns a unified diff.

``merge_spool`` joins spool events with an ingested log session by
``tool_use_id`` and produces exact tool timing with permission waits
separated where the hook data allows it.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import shlex
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import JsonValue

from lookahead.clock import Clock, MonotonicClock
from lookahead.ingest import hook_entry
from lookahead.ltf.schema import (
    Event,
    EventKind,
    Session,
    Source,
    TimingQuality,
    ToolCall,
    ToolStatus,
)

#: Events recorded (names verified against code.claude.com/docs/en/hooks, 2026-11-28).
HOOK_EVENTS: tuple[str, ...] = (
    "SessionStart",
    "UserPromptSubmit",
    "PreToolUse",
    "PermissionRequest",
    "PermissionDenied",
    "PostToolUse",
    "PostToolUseFailure",
    "PostToolBatch",
    "SubagentStart",
    "SubagentStop",
    "Stop",
    "SessionEnd",
)
HOOK_TIMEOUT_S = 5


class HooksError(RuntimeError):
    pass


@dataclass
class ChangeResult:
    path: Path
    changed: bool
    diff: str = ""
    restored_exactly: bool = False
    warning: str | None = None
    backup: Path | None = None


@dataclass
class HooksStatus:
    path: Path
    installed: bool
    events: list[str] = field(default_factory=list)
    backup: Path | None = None
    spool_files: int = 0
    spool_bytes: int = 0


def hook_command(event: str) -> str:
    return (
        f"{shlex.quote(sys.executable)} -I -S {shlex.quote(str(Path(hook_entry.__file__)))} {event}"
    )


def settings_path(scope: str, cwd: Path, claude_dir: Path) -> Path:
    """``user`` -> ``~/.claude/settings.json``; ``project`` -> local, uncommitted file."""
    if scope == "user":
        return claude_dir / "settings.json"
    if scope == "project":
        return cwd / ".claude" / "settings.local.json"
    raise HooksError(f"unknown scope {scope!r} (use 'user' or 'project')")


def _is_ours(handler: object) -> bool:
    cmd = handler.get("command") if isinstance(handler, dict) else None
    return isinstance(cmd, str) and "hook_entry.py" in cmd and "lookahead" in cmd


def _load(path: Path) -> tuple[bytes | None, dict[str, Any]]:
    if not path.exists():
        return None, {}
    raw = path.read_bytes()
    try:
        data = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError as e:
        raise HooksError(f"{path} is not valid JSON ({e.msg}); not touching it") from e
    if not isinstance(data, dict):
        raise HooksError(f"{path} does not hold a JSON object; not touching it")
    return raw, data


def _events_with_ours(data: dict[str, Any]) -> list[str]:
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return []
    return sorted(
        ev
        for ev, groups in hooks.items()
        if isinstance(groups, list)
        and any(_is_ours(h) for g in groups if isinstance(g, dict) for h in _handlers(g))
    )


def _handlers(group: dict[str, Any]) -> list[Any]:
    hs = group.get("hooks")
    return hs if isinstance(hs, list) else []


def _dump(data: dict[str, Any]) -> bytes:
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _diff(path: Path, old: bytes | None, new: bytes | None) -> str:
    a = (old or b"").decode("utf-8", "replace").splitlines(keepends=True)
    b = (new or b"").decode("utf-8", "replace").splitlines(keepends=True)
    return "".join(difflib.unified_diff(a, b, fromfile=str(path), tofile=f"{path} (after)"))


def _write_atomic(path: Path, data: bytes | None) -> None:
    if data is None:
        if path.exists():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".lookahead-tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _state_file(home: Path) -> Path:
    return home / "hooks" / "state.json"


def _load_state(home: Path) -> dict[str, Any]:
    p = _state_file(home)
    if not p.exists():
        return {}
    data = json.loads(p.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _save_state(home: Path, state: dict[str, Any]) -> None:
    _write_atomic(_state_file(home), (json.dumps(state, indent=2) + "\n").encode())


def _key(path: Path) -> str:
    return str(path.absolute())


def _sha(b: bytes | None) -> str | None:
    return hashlib.sha256(b).hexdigest() if b is not None else None


def install(
    path: Path, home: Path, *, dry_run: bool = False, clock: Clock | None = None
) -> ChangeResult:
    """Add Lookahead command hooks to the settings file at ``path``."""
    clock = clock or MonotonicClock()
    old, data = _load(path)
    if _events_with_ours(data):
        return ChangeResult(path=path, changed=False)
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise HooksError(f"{path}: 'hooks' is not an object; not touching it")
    for ev in HOOK_EVENTS:
        groups = hooks.setdefault(ev, [])
        if not isinstance(groups, list):
            raise HooksError(f"{path}: hooks.{ev} is not a list; not touching it")
        groups.append(
            {"hooks": [{"type": "command", "command": hook_command(ev), "timeout": HOOK_TIMEOUT_S}]}
        )
    new = _dump(data)
    diff = _diff(path, old, new)
    if dry_run:
        return ChangeResult(path=path, changed=True, diff=diff)
    backup = (
        home / "hooks" / "backups" / f"{hashlib.sha256(_key(path).encode()).hexdigest()[:12]}"
        f"-{int(clock.wall())}.json"
    )
    backup.parent.mkdir(parents=True, exist_ok=True)
    backup.write_bytes(old if old is not None else b"")
    state = _load_state(home)
    state[_key(path)] = {
        "backup": str(backup),
        "existed": old is not None,
        "installed_sha256": _sha(new),
        "installed_at": clock.wall(),
        "events": list(HOOK_EVENTS),
    }
    _save_state(home, state)
    _write_atomic(path, new)
    return ChangeResult(path=path, changed=True, diff=diff, backup=backup)


def _remove_ours(data: dict[str, Any]) -> dict[str, Any]:
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return data
    new_hooks: dict[str, Any] = {}
    for ev, groups in hooks.items():
        if not isinstance(groups, list):
            new_hooks[ev] = groups
            continue
        kept = []
        for g in groups:
            if isinstance(g, dict) and isinstance(g.get("hooks"), list):
                hs = [h for h in g["hooks"] if not _is_ours(h)]
                if not hs and len(hs) != len(g["hooks"]):
                    continue
                g = {**g, "hooks": hs}
            kept.append(g)
        if kept or not groups:
            new_hooks[ev] = kept
    out = {k: v for k, v in data.items() if k != "hooks"}
    if new_hooks:
        out["hooks"] = new_hooks
    return out


def uninstall(
    path: Path, home: Path, *, dry_run: bool = False, restore_backup: bool = False
) -> ChangeResult:
    """Remove Lookahead hooks; byte-identical restore when the file is unedited."""
    state = _load_state(home)
    entry = state.get(_key(path))
    cur = path.read_bytes() if path.exists() else None
    target: bytes | None
    exact = False
    warning = None
    if isinstance(entry, dict) and (restore_backup or _sha(cur) == entry.get("installed_sha256")):
        backup = Path(entry["backup"])
        target = backup.read_bytes() if entry.get("existed") else None
        exact = True
    else:
        _, data = _load(path)
        if not _events_with_ours(data):
            return ChangeResult(path=path, changed=False)
        target = _dump(_remove_ours(data))
        warning = (
            "settings changed since install: removed Lookahead hooks only "
            "(use --restore-backup to restore the pre-install file)"
            if entry
            else "no install record found: removed Lookahead hooks only"
        )
    diff = _diff(path, cur, target)
    if not dry_run:
        _write_atomic(path, target)
        if entry is not None:
            del state[_key(path)]
            _save_state(home, state)
    return ChangeResult(
        path=path, changed=cur != target, diff=diff, restored_exactly=exact, warning=warning
    )


def status(path: Path, home: Path) -> HooksStatus:
    _, data = _load(path)
    entry = _load_state(home).get(_key(path))
    spool = home / "spool"
    files = sorted(spool.glob("*.jsonl")) if spool.is_dir() else []
    events = _events_with_ours(data)
    return HooksStatus(
        path=path,
        installed=bool(events),
        events=events,
        backup=Path(entry["backup"]) if isinstance(entry, dict) else None,
        spool_files=len(files),
        spool_bytes=sum(f.stat().st_size for f in files),
    )


# ---------------------------------------------------------------- merger


def read_spool(spool_dir: Path, source_session_id: str) -> list[dict[str, Any]]:
    """Spool records for one Claude Code session id (bad lines skipped)."""
    p = hook_entry.spool_path(spool_dir.parent, source_session_id)
    p = spool_dir / p.name
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(r, dict) and r.get("session_id") == source_session_id:
            out.append(r)
    return out


_SESSION_EVENTS = {
    "SessionStart": (EventKind.SESSION_START, ("source", "model")),
    "SessionEnd": (EventKind.SESSION_END, ("reason",)),
    "SubagentStart": (EventKind.SUBAGENT_START, ("agent_id", "agent_type")),
    "SubagentStop": (EventKind.SUBAGENT_STOP, ("agent_id", "agent_type")),
}


def merge_spool(session: Session, records: list[dict[str, Any]]) -> Session:
    """Return ``session`` with exact tool timing from hook spool ``records``."""
    if not records or session.started_at is None:
        return session
    sid = session.meta.get("source_session_id")
    recs = [r for r in records if r.get("session_id") == sid and isinstance(r.get("wall_ns"), int)]
    t0 = session.started_at.timestamp()

    def t(r: dict[str, Any]) -> float:
        return round(float(r["wall_ns"]) / 1e9 - t0, 6)

    pre: dict[str, dict[str, Any]] = {}
    post: dict[str, dict[str, Any]] = {}
    perms: list[dict[str, Any]] = []
    for r in recs:
        ev, tid = r.get("event"), r.get("tool_use_id")
        if ev == "PreToolUse" and isinstance(tid, str):
            pre.setdefault(tid, r)
        elif ev in ("PostToolUse", "PostToolUseFailure") and isinstance(tid, str):
            post.setdefault(tid, r)
        elif ev == "PermissionRequest":
            perms.append(r)

    used_perms: set[int] = set()
    new_events: list[Event] = []
    matched = 0
    n_calls = 0
    steps = []
    for step in session.steps:
        calls: list[ToolCall] = []
        for c in step.tool_calls:
            n_calls += 1
            p, q = pre.get(c.call_id), post.get(c.call_id)
            if p is None or q is None or t(q) < t(p):
                calls.append(c)
                continue
            matched += 1
            ti, te = t(p), t(q)
            raw_dur = q.get("duration_ms")
            dur: float | None = (
                float(raw_dur)
                if isinstance(raw_dur, (int, float))
                and not isinstance(raw_dur, bool)
                and raw_dur >= 0
                else None
            )
            has_dur = dur is not None
            ts = min(te, max(ti, te - dur / 1000.0)) if dur is not None else ti
            feats: dict[str, JsonValue] = dict(c.output_features)
            wait = 0.0
            for i, pr in enumerate(perms):
                if i in used_perms or pr.get("tool_name") != c.tool_raw:
                    continue
                if p.get("tool_input_hash") and pr.get("tool_input_hash") != p["tool_input_hash"]:
                    continue
                tp = t(pr)
                if ti <= tp <= te:
                    used_perms.add(i)
                    new_events.append(
                        Event(
                            kind=EventKind.PERMISSION_REQUEST,
                            t=tp,
                            call_id=c.call_id,
                            data={"tool_name": c.tool_raw},
                        )
                    )
                    if has_dur:
                        wait = round(max(0.0, ts - tp), 6)
                    else:
                        feats["wait_human_unseparated"] = True
                    break
            status = c.status
            if q.get("event") == "PostToolUseFailure":
                if q.get("is_interrupt") is True:
                    status = ToolStatus.CANCELLED
                elif status not in (ToolStatus.DENIED, ToolStatus.CANCELLED):
                    status = ToolStatus.ERROR
            calls.append(
                ToolCall.model_validate(
                    {
                        **c.model_dump(),
                        "t_issue": ti,
                        "t_start": ts,
                        "t_end": te,
                        "wait_human_s": wait,
                        "status": status,
                        "output_features": feats,
                    }
                )
            )
        steps.append(step.model_copy(update={"tool_calls": calls}))

    if not session.meta.get("is_subagent"):
        for r in recs:
            spec = _SESSION_EVENTS.get(str(r.get("event")))
            if spec:
                kind, keys = spec
                new_events.append(Event(kind=kind, t=t(r), data={k: r[k] for k in keys if k in r}))
    events = sorted(
        [*session.events, *new_events], key=lambda e: (e.t is None, e.t if e.t is not None else 0)
    )
    all_exact = n_calls > 0 and matched == n_calls
    meta = {
        **session.meta,
        "hook_merge": {"calls": n_calls, "matched": matched, "spool_events": len(recs)},
    }
    return Session.model_validate(
        {
            **session.model_dump(exclude={"steps", "events", "meta"}),
            "source": Source.CLAUDE_CODE_HOOK if matched else session.source,
            "timing_quality": TimingQuality.EXACT if all_exact else session.timing_quality,
            "meta": meta,
            "steps": [s.model_dump() for s in steps],
            "events": [e.model_dump() for e in events],
        }
    )
