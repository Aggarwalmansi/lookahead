"""Upstream MCP servers of the gateway (PRD 10.1, 10.2).

Upstreams are stored in ``~/.lookahead/upstreams.toml`` (mode 0600, since
``env`` may hold tokens), one table per wrapped project::

    [projects."/abs/project".servers.github]
    command = "docker"
    args = ["run", "-i", "--rm", "ghcr.io/github/github-mcp-server"]
    env = { GITHUB_PERSONAL_ACCESS_TOKEN = "${GITHUB_TOKEN}" }

Only stdio upstreams are proxied in v0.1 (the owner's decision on day 10:
no network egress from Lookahead). HTTP/SSE servers stay configured in
the agent, untouched.

``${VAR}`` and ``${VAR:-default}`` in ``command``, ``args`` and ``env`` are
expanded at launch, as Claude Code does for ``.mcp.json``. An unset
variable with no default stays literal. Values are never logged.
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lookahead.effects.registry import Registry, load_registry

_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def home() -> Path:
    return Path(os.environ.get("LOOKAHEAD_HOME") or Path.home() / ".lookahead")


def upstreams_file() -> Path:
    return home() / "upstreams.toml"


def expand(value: str, env: Mapping[str, str]) -> str:
    def sub(m: re.Match[str]) -> str:
        name, default = m.group(1), m.group(2)
        if name in env:
            return env[name]
        return default if default is not None else m.group(0)

    return _VAR.sub(sub, value)


def _strip_version(token: str) -> str:
    t = token
    if t.startswith("@"):  # @scope/name@1.2.3
        head, _, rest = t[1:].partition("/")
        name = rest.split("@", 1)[0]
        return f"@{head}/{name}" if rest else t
    for sep in ("==", "@", ":"):
        if sep == ":" and "/" in t:  # docker image ghcr.io/x/y:tag
            t = t.rsplit(":", 1)[0] if t.count(":") and not t.endswith("/") else t
            continue
        t = t.split(sep, 1)[0]
    return t


def package_identity(command: str, args: list[str], registry: Registry | None = None) -> str | None:
    """The registry package an upstream launch command runs, if any.

    ``npx -y @modelcontextprotocol/server-filesystem /dir`` ->
    ``@modelcontextprotocol/server-filesystem``; ``uvx mcp-server-git`` ->
    ``mcp-server-git``; ``docker run -i ghcr.io/github/github-mcp-server`` ->
    the image. Only packages the effect registry knows can match.
    """
    reg = registry or load_registry()
    for tok in [command, *args]:
        for cand in (tok, os.path.basename(tok), _strip_version(tok)):
            if cand in reg.by_package:
                return cand
    return None


@dataclass(frozen=True)
class UpstreamSpec:
    name: str
    command: str
    args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)
    cwd: str | None = None

    def resolved(self, base_env: Mapping[str, str] | None = None) -> UpstreamSpec:
        env = dict(base_env if base_env is not None else os.environ)
        return UpstreamSpec(
            self.name,
            expand(self.command, env),
            tuple(expand(a, env) for a in self.args),
            {k: expand(v, env) for k, v in self.env.items()},
            self.cwd,
        )

    def package(self, registry: Registry | None = None) -> str | None:
        return package_identity(self.command, list(self.args), registry)

    def to_mapping(self) -> dict[str, Any]:
        d: dict[str, Any] = {"command": self.command, "args": list(self.args)}
        if self.env:
            d["env"] = dict(self.env)
        if self.cwd:
            d["cwd"] = self.cwd
        return d

    @classmethod
    def from_mapping(cls, name: str, d: Mapping[str, Any]) -> UpstreamSpec:
        return cls(
            name,
            str(d["command"]),
            tuple(str(a) for a in d.get("args", [])),
            {str(k): str(v) for k, v in (d.get("env") or {}).items()},
            str(d["cwd"]) if d.get("cwd") else None,
        )


def is_stdio(entry: Mapping[str, Any]) -> bool:
    t = entry.get("type")
    return (t is None or t == "stdio") and isinstance(entry.get("command"), str)


# -- a minimal TOML writer (the stdlib only reads TOML) ---------------------------


def _q(s: str) -> str:
    out = s.replace("\\", "\\\\").replace('"', '\\"')
    out = "".join(c if c >= " " or c == "\t" else f"\\u{ord(c):04x}" for c in out)
    return f'"{out}"'


def _val(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int | float):
        return repr(v)
    if isinstance(v, str):
        return _q(v)
    if isinstance(v, list):
        return "[" + ", ".join(_val(x) for x in v) + "]"
    if isinstance(v, Mapping):
        return "{ " + ", ".join(f"{_q(str(k))} = {_val(x)}" for k, x in v.items()) + " }"
    raise TypeError(f"cannot write {type(v).__name__} to TOML")


def dump_toml(data: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> str:
    """``{project: {server: {key: value}}}`` as ``[projects."p".servers."s"]`` tables."""
    lines = ["# Written by `lookahead gateway wrap`. Holds MCP server definitions moved out",
             "# of agent configs; `lookahead gateway unwrap` restores them.", ""]  # fmt: skip
    for project, servers in sorted(data.items()):
        for name, spec in sorted(servers.items()):
            lines.append(f"[projects.{_q(project)}.servers.{_q(name)}]")
            for k, v in spec.items():
                lines.append(f"{_q(k)} = {_val(v)}")
            lines.append("")
    return "\n".join(lines)


def load_all(path: Path | None = None) -> dict[str, dict[str, dict[str, Any]]]:
    p = path or upstreams_file()
    if not p.is_file():
        return {}
    data = tomllib.loads(p.read_text(encoding="utf-8"))
    return {proj: dict(t.get("servers", {})) for proj, t in (data.get("projects") or {}).items()}


def save_all(data: Mapping[str, Mapping[str, Mapping[str, Any]]], path: Path | None = None) -> None:
    p = path or upstreams_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(dump_toml(data))
    os.replace(tmp, p)
    os.chmod(p, 0o600)


def load_project(project: Path, path: Path | None = None) -> list[UpstreamSpec]:
    servers = load_all(path).get(str(Path(project).resolve()), {})
    return [UpstreamSpec.from_mapping(n, d) for n, d in sorted(servers.items())]
