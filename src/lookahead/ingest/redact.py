"""Redact a Claude Code session log into a shareable test fixture.

Allowlist approach: only the fields the ingester reads survive, and every
piece of user content is replaced.

* Free text (prompts, assistant text, thinking, tool outputs, system text)
  becomes ``"x" * n`` where ``n`` is its UTF-8 length, capped at
  ``max_text`` bytes, so sizes stay realistic but nothing readable remains.
* Tool-input strings become keyed stand-ins (``r_<hmac>``) so that equal
  inputs stay equal and different ones stay different (``args_key`` equality
  is preserved). Paths keep their extension and in-repo/external status.
  Bash commands are replaced by a representative command of the same
  vocabulary class (``pytest t_<hmac>.py``, ``git log <hmac>``, ...).
* ``cwd`` becomes ``/redacted/project``; timestamps are shifted so the file
  starts at ``2026-01-01T00:00:00Z`` (relative timing is kept).
* Record types the ingester does not read keep only ``type`` and
  ``sessionId``; ``api-request`` keeps only its id and timestamp.

The HMAC key is random per run unless given, so stand-ins cannot be
reversed by hashing guessed paths.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import posixpath
import secrets
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from lookahead.ltf.schema import CanonicalTool as T
from lookahead.ltf.vocab import classify_shell

REDACTED_CWD = "/redacted/project"
TIME_ORIGIN = datetime(2026, 1, 1, tzinfo=UTC)
PATH_KEYS = frozenset({"file_path", "path", "notebook_path", "cwd", "directory", "dir"})
USAGE_KEYS = (
    "input_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "output_tokens",
)
#: Integer sub-fields of ``usage.cache_creation`` kept (TTL split, day 5).
CACHE_CREATION_KEYS = ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")


def _usage(usage: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {k: usage[k] for k in USAGE_KEYS if k in usage}
    cc = usage.get("cache_creation")
    if isinstance(cc, dict):
        kept = {
            k: cc[k]
            for k in CACHE_CREATION_KEYS
            if isinstance(cc.get(k), int) and not isinstance(cc.get(k), bool)
        }
        if kept:
            out["cache_creation"] = kept
    return out


_COMMON_KEYS = (
    "type",
    "uuid",
    "parentUuid",
    "logicalParentUuid",
    "sessionId",
    "isSidechain",
    "isMeta",
    "isCompactSummary",
    "agentId",
    "version",
    "promptSource",
    "requestRef",
    "subtype",
    "toolDenialKind",
    "toolUseID",
)

_SHELL_SURROGATE = {
    T.RUN_TESTS: "pytest t_{h}.py",
    T.RUN_BUILD: "make b_{h}",
    T.RUN_LINT: "ruff check l_{h}",
    T.GIT_READ: "git log {h}",
    T.GIT_WRITE: "git commit -m {h}",
    T.RUN_SHELL_READ: "ls d_{h}",
    T.RUN_SHELL_WRITE: "touch w_{h}",
}


class Redactor:
    def __init__(self, key: bytes | None = None, max_text: int = 4096) -> None:
        self.key = key if key is not None else secrets.token_bytes(32)
        self.max_text = max_text
        self.cwd: str | None = None
        self.shift: timedelta | None = None

    # -- primitives ---------------------------------------------------------
    def h(self, value: str) -> str:
        return hmac.new(self.key, value.encode("utf-8"), hashlib.sha256).hexdigest()[:10]

    def text(self, value: str) -> str:
        return "x" * min(len(value.encode("utf-8")), self.max_text)

    def ts(self, value: str) -> str:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if self.shift is None:
            self.shift = t - TIME_ORIGIN
        out = (t - self.shift).astimezone(UTC)
        return out.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def path(self, value: str) -> str:
        ext = posixpath.splitext(value)[1][:8]
        stem = "f_" + self.h(value)
        if value.startswith("/"):
            if self.cwd and (value == self.cwd or value.startswith(self.cwd.rstrip("/") + "/")):
                return f"{REDACTED_CWD}/{stem}{ext}"
            return f"/redacted/external/{stem}{ext}"
        return f"{stem}{ext}"

    def command(self, value: str) -> str:
        cls = classify_shell(value).tool
        out = _SHELL_SURROGATE[cls].format(h=self.h(value))
        if classify_shell(out).tool != cls:  # pragma: no cover - guarded by tests
            raise AssertionError(f"surrogate changed class for {cls}")
        return out

    def value(self, key: str | None, v: Any, tool: str) -> Any:
        if isinstance(v, str):
            if key in PATH_KEYS:
                return self.path(v)
            if key == "command" and tool == "Bash":
                return self.command(v)
            if key == "description":
                return self.text(v)
            return "r_" + self.h(v)
        if isinstance(v, dict):
            return {k: self.value(k, x, tool) for k, x in v.items()}
        if isinstance(v, list):
            return [self.value(key, x, tool) for x in v]
        return v

    # -- records ------------------------------------------------------------
    def _common(self, r: dict[str, Any]) -> dict[str, Any]:
        out = {k: r[k] for k in _COMMON_KEYS if k in r}
        if "timestamp" in r and isinstance(r["timestamp"], str):
            out["timestamp"] = self.ts(r["timestamp"])
        if "cwd" in r:
            out["cwd"] = REDACTED_CWD
        pd = r.get("permissionDecision")
        if isinstance(pd, dict):
            out["permissionDecision"] = {k: pd[k] for k in ("decision", "source") if k in pd}
        return out

    def _content_text(self, c: Any) -> Any:
        if isinstance(c, str):
            return self.text(c)
        if isinstance(c, list):
            blocks = []
            for b in c:
                if isinstance(b, dict) and b.get("type") == "text":
                    blocks.append({"type": "text", "text": self.text(str(b.get("text", "")))})
                elif isinstance(b, dict) and b.get("type") == "image":
                    blocks.append({"type": "image"})
            return blocks
        return ""

    def record(self, r: dict[str, Any]) -> dict[str, Any] | None:
        t = r.get("type")
        if self.cwd is None and isinstance(r.get("cwd"), str):
            self.cwd = r["cwd"]
        if t == "assistant":
            return self._assistant(r)
        if t == "user":
            return self._user(r)
        if t == "system":
            return self._common(r)
        if t == "attachment":
            return self._common(r)
        if t == "api-request":
            out: dict[str, Any] = {
                k: r[k] for k in ("type", "id", "sessionId", "agentId") if k in r
            }
            if isinstance(r.get("timestamp"), str):
                out["timestamp"] = self.ts(r["timestamp"])
            return out
        if isinstance(t, str):
            return {"type": t, **({"sessionId": r["sessionId"]} if "sessionId" in r else {})}
        return None

    def _assistant(self, r: dict[str, Any]) -> dict[str, Any]:
        out = self._common(r)
        m = r.get("message") or {}
        usage = m.get("usage") or {}
        blocks = []
        for b in m.get("content") or []:
            bt = b.get("type")
            if bt == "text":
                blocks.append({"type": "text", "text": self.text(b.get("text", ""))})
            elif bt == "thinking":
                blocks.append({"type": "thinking", "thinking": self.text(b.get("thinking", ""))})
            elif bt == "tool_use":
                name = b.get("name", "")
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": b.get("id"),
                        "name": name,
                        "input": self.value(None, b.get("input", {}), name),
                    }
                )
        out["message"] = {
            "id": m.get("id"),
            "type": "message",
            "role": "assistant",
            "model": m.get("model"),
            "stop_reason": m.get("stop_reason"),
            "usage": _usage(usage),
            "content": blocks,
        }
        return out

    def _user(self, r: dict[str, Any]) -> dict[str, Any]:
        out = self._common(r)
        m = r.get("message") or {}
        c = m.get("content")
        if isinstance(c, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in c
        ):
            blocks = []
            for b in c:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    nb: dict[str, Any] = {
                        "type": "tool_result",
                        "tool_use_id": b.get("tool_use_id"),
                        "content": self._content_text(b.get("content", "")),
                    }
                    if "is_error" in b:
                        nb["is_error"] = b["is_error"]
                    blocks.append(nb)
            out["message"] = {"role": "user", "content": blocks}
        else:
            out["message"] = {"role": "user", "content": self._content_text(c)}
        tur = r.get("toolUseResult")
        if isinstance(tur, dict):
            keep = {k: tur[k] for k in ("interrupted", "agentId") if k in tur}
            if keep:
                out["toolUseResult"] = keep
        return out


def redact_lines(lines: Iterator[str], redactor: Redactor) -> Iterator[str]:
    for line in lines:
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(r, dict):
            continue
        out = redactor.record(r)
        if out is not None:
            yield json.dumps(out, ensure_ascii=False, separators=(",", ":"))


def redact_file(src: Path, dst: Path, key: bytes | None = None, max_text: int = 4096) -> int:
    """Redact ``src`` into ``dst``. Returns the number of records written."""
    red = Redactor(key=key, max_text=max_text)
    dst.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with src.open(encoding="utf-8", errors="replace") as fin, dst.open("w") as fout:
        for line in redact_lines(fin, red):
            fout.write(line + "\n")
            n += 1
    return n
