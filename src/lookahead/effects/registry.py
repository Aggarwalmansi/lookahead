"""Loader for the static effect registry ``registry.yaml`` (PRD 7.2 item 1)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from lookahead.effects.lattice import parse_effect
from lookahead.ltf.schema import Effect

REGISTRY_FILE = Path(__file__).resolve().parent / "registry.yaml"


@dataclass(frozen=True)
class Entry:
    group: str  # agent or MCP server key
    tool: str
    source: str
    effect: Effect | None = None  # None when ``shell`` is set
    shell: str | None = None  # argument holding a shell command string
    #: Optional argument holding a shell command that overrides the tool's default
    #: action; when present, the class is joined with the shell classifier's.
    shell_arg: str | None = None
    note: str = ""

    @property
    def key(self) -> str:
        return f"{self.group}:{self.tool}"


@dataclass(frozen=True)
class Server:
    key: str
    source: str
    packages: tuple[str, ...]
    hosts: Mapping[str, tuple[str, ...]]
    tools: Mapping[str, Entry]


@dataclass(frozen=True)
class Registry:
    version: int
    checked: str
    agents: Mapping[str, Mapping[str, Entry]]
    servers: Mapping[str, Server]
    by_package: Mapping[str, str] = field(default_factory=dict)

    def entries(self) -> list[Entry]:
        out = [e for tools in self.agents.values() for e in tools.values()]
        out += [e for s in self.servers.values() for e in s.tools.values()]
        return out

    def agent_tool(self, agent: str, tool: str) -> Entry | None:
        for group in (agent, f"{agent}-legacy"):
            e = self.agents.get(group, {}).get(tool)
            if e is not None:
                return e
        return None

    def server_for(self, package: str | None) -> Server | None:
        if not package:
            return None
        key = self.by_package.get(package)
        return self.servers[key] if key else None


def _entries(group: str, source: str, tools: Mapping[str, Any]) -> dict[str, Entry]:
    out: dict[str, Entry] = {}
    for name, spec in (tools or {}).items():
        spec = spec or {}
        shell = spec.get("shell")
        eff = spec.get("effect")
        if (shell is None) == (eff is None):
            raise ValueError(f"{group}:{name}: give exactly one of effect or shell")
        out[str(name)] = Entry(
            group=group,
            tool=str(name),
            source=str(spec.get("source", source)),
            effect=parse_effect(str(eff)) if eff is not None else None,
            shell=str(shell) if shell is not None else None,
            shell_arg=str(spec["shell_arg"]) if spec.get("shell_arg") else None,
            note=str(spec.get("note", "")),
        )
    return out


def parse_registry(data: Mapping[str, Any]) -> Registry:
    agents = {
        str(k): _entries(str(k), str(v["source"]), v.get("tools", {}))
        for k, v in data.get("agents", {}).items()
    }
    servers: dict[str, Server] = {}
    by_package: dict[str, str] = {}
    for k, v in data.get("mcp_servers", {}).items():
        pkgs = tuple(str(p) for p in v.get("packages", []))
        if not pkgs:
            raise ValueError(f"MCP server {k}: no package identity")
        hosts = {str(p): tuple(str(h) for h in hs) for p, hs in (v.get("hosts") or {}).items()}
        servers[str(k)] = Server(
            str(k), str(v["source"]), pkgs, hosts, _entries(str(k), str(v["source"]), v["tools"])
        )
        for p in pkgs:
            if p in by_package:
                raise ValueError(f"package {p} claimed by {by_package[p]} and {k}")
            by_package[p] = str(k)
    return Registry(int(data["version"]), str(data.get("checked", "")), agents, servers, by_package)


@lru_cache(maxsize=4)
def load_registry(path: Path = REGISTRY_FILE) -> Registry:
    return parse_registry(yaml.safe_load(path.read_text(encoding="utf-8")))
