"""``lookahead gateway wrap / unwrap`` for Claude Code project configs (PRD 10.2).

**wrap** reads ``<project>/.mcp.json`` (Claude Code's project scope), then:

* moves every **stdio** server into ``~/.lookahead/upstreams.toml``;
* replaces them with a single ``lookahead`` stdio server that runs
  ``lookahead gateway run --project <project>``;
* leaves HTTP, SSE and WebSocket servers where they are, because only stdio
  is proxied in v0.1.

It keeps the original bytes in ``~/.lookahead/backups/<project hash>/``
(or the fact that there was no file), and ``--dry-run`` shows a diff.

**unwrap** restores the original bytes exactly, but only if ``.mcp.json``
is still what ``wrap`` wrote. If someone has edited it since, unwrap
refuses and shows the diff (``--force`` overrides). The project's upstream
definitions are then removed from ``upstreams.toml``.

Tools seen by the agent change name: ``mcp__github__issue_read`` becomes
``mcp__lookahead__github__issue_read``. Permission rules naming the old
tools no longer match, and ``wrap`` prints this. Claude Code also asks the
user to approve the new ``lookahead`` project server once.

Only Claude Code's project scope is supported. Cursor's and Codex's MCP
config locations could not be verified on day 10 (CORRECTIONS 43), and
Claude Code's ``~/.claude.json`` is rewritten by Claude Code itself, so a
byte-exact restore of it cannot be promised.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lookahead.gateway.config import (
    UpstreamSpec,
    home,
    is_stdio,
    load_all,
    save_all,
)

SERVER_NAME = "lookahead"
SUPPORTED_AGENTS = ("claude-code",)
UNVERIFIED_AGENTS = ("cursor", "codex", "cline")


class WrapError(RuntimeError):
    pass


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def backup_dir(project: Path) -> Path:
    key = _sha(str(project.resolve()).encode())[:16]
    return home() / "backups" / key


def gateway_command(
    project: Path, bundle: Path | None = None, test_command: str | None = None
) -> dict[str, Any]:
    exe = shutil.which("lookahead")
    cmd, args = (exe, []) if exe else (sys.executable, ["-m", "lookahead.ui.cli"])
    args = [*args, "gateway", "run", "--project", str(project.resolve())]
    if bundle is not None:
        args += ["--bundle", str(bundle.resolve())]
    if test_command is not None:
        args += ["--test-command", test_command]
    return {"type": "stdio", "command": cmd, "args": args}


@dataclass(frozen=True)
class Plan:
    project: Path
    path: Path
    original: bytes | None
    wrapped: bytes
    moved: dict[str, dict[str, Any]]
    kept: list[str]

    def diff(self) -> str:
        a = (self.original or b"").decode("utf-8", "replace").splitlines(keepends=True)
        b = self.wrapped.decode("utf-8").splitlines(keepends=True)
        return "".join(difflib.unified_diff(a, b, str(self.path), str(self.path) + " (wrapped)"))


def plan_wrap(
    project: Path,
    bundle: Path | None = None,
    agent: str = "claude-code",
    test_command: str | None = None,
) -> Plan:
    if agent in UNVERIFIED_AGENTS:
        raise WrapError(
            f"--agent {agent}: its MCP config location could not be verified "
            "(docs/CORRECTIONS.md 43); not supported in v0.1"
        )
    if agent not in SUPPORTED_AGENTS:
        raise WrapError(f"unknown agent {agent!r}")
    project = project.resolve()
    path = project / ".mcp.json"
    original = path.read_bytes() if path.exists() else None
    data: dict[str, Any] = json.loads(original) if original else {}
    if not isinstance(data, dict):
        raise WrapError(f"{path}: not a JSON object")
    servers = data.get("mcpServers", {})
    if not isinstance(servers, dict):
        raise WrapError(f"{path}: mcpServers is not an object")
    if SERVER_NAME in servers:
        raise WrapError(f"{path} already has a {SERVER_NAME!r} server (already wrapped?)")
    if (backup_dir(project) / "meta.json").exists():
        raise WrapError(f"{project} is already wrapped; run `lookahead gateway unwrap` first")
    moved = {n: e for n, e in servers.items() if isinstance(e, dict) and is_stdio(e)}
    kept = {n: e for n, e in servers.items() if n not in moved}
    new = dict(data)
    new["mcpServers"] = {**kept, SERVER_NAME: gateway_command(project, bundle, test_command)}
    wrapped = (json.dumps(new, indent=2) + "\n").encode()
    return Plan(project, path, original, wrapped, moved, sorted(kept))


def apply_wrap(plan: Plan) -> None:
    bdir = backup_dir(plan.project)
    bdir.mkdir(parents=True, exist_ok=True)
    if plan.original is not None:
        (bdir / "mcp.json.orig").write_bytes(plan.original)
    upstreams = load_all()
    upstreams[str(plan.project)] = {
        n: UpstreamSpec.from_mapping(n, e).to_mapping() for n, e in plan.moved.items()
    }
    save_all(upstreams)
    tmp = plan.path.with_suffix(".json.lookahead-tmp")
    tmp.write_bytes(plan.wrapped)
    tmp.replace(plan.path)
    meta = {
        "project": str(plan.project),
        "had_file": plan.original is not None,
        "original_sha256": _sha(plan.original) if plan.original is not None else None,
        "wrapped_sha256": _sha(plan.wrapped),
        "moved": sorted(plan.moved),
    }
    (bdir / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")


def unwrap(project: Path, force: bool = False, dry_run: bool = False) -> str:
    """Restore ``.mcp.json``; returns a description of what was (or would be) done."""
    project = project.resolve()
    bdir = backup_dir(project)
    meta_p = bdir / "meta.json"
    if not meta_p.exists():
        raise WrapError(f"{project} is not wrapped (no backup in {bdir})")
    meta = json.loads(meta_p.read_text())
    path = project / ".mcp.json"
    current = path.read_bytes() if path.exists() else None
    if current is None or _sha(current) != meta["wrapped_sha256"]:
        cur = (current or b"").decode("utf-8", "replace").splitlines(keepends=True)
        orig_p = bdir / "mcp.json.orig"
        orig = orig_p.read_bytes() if orig_p.exists() else b""
        d = "".join(difflib.unified_diff(cur, orig.decode().splitlines(keepends=True),
                                         str(path), "restored"))  # fmt: skip
        if not force:
            raise WrapError(f"{path} changed since wrap; not restoring (use --force)\n{d}")
    if dry_run:
        return f"would restore {path} ({'original bytes' if meta['had_file'] else 'remove it'})"
    if meta["had_file"]:
        orig = (bdir / "mcp.json.orig").read_bytes()
        if _sha(orig) != meta["original_sha256"]:
            raise WrapError(f"backup {bdir / 'mcp.json.orig'} is corrupt")
        tmp = path.with_suffix(".json.lookahead-tmp")
        tmp.write_bytes(orig)
        tmp.replace(path)
    elif path.exists():
        path.unlink()
    upstreams = load_all()
    upstreams.pop(str(project), None)
    save_all(upstreams)
    shutil.rmtree(bdir)
    return f"restored {path}" if meta["had_file"] else f"removed {path} (there was none before)"


def status(project: Path) -> dict[str, Any]:
    project = project.resolve()
    meta_p = backup_dir(project) / "meta.json"
    path = project / ".mcp.json"
    if not meta_p.exists():
        return {"project": str(project), "wrapped": False}
    meta = json.loads(meta_p.read_text())
    cur = path.read_bytes() if path.exists() else None
    return {
        "project": str(project),
        "wrapped": True,
        "upstreams": meta["moved"],
        "config_unchanged_since_wrap": cur is not None and _sha(cur) == meta["wrapped_sha256"],
    }
