"""Effect, safety and budget settings (PRD 3 "Process model and config", 7.2 item 4, 7.4).

Read from the ``[effects]`` and ``[budgets]`` tables and the top-level
``mode`` of ``~/.lookahead/config.toml`` (``$LOOKAHEAD_HOME/config.toml`` if
that is set), overridden by the project's
``.lookahead.toml``. Defaults are the conservative ones: shadow mode, no
allowlisted hosts, no overrides, no trusted annotations.

```toml
mode = "shadow"            # off | shadow | on
[effects]
allow_hosts = []           # hosts E2 tools may reach, e.g. ["api.github.com"]
trust_annotations = []     # MCP server names whose annotations are believed
[effects.servers]          # MCP server name -> package identity
github = "github-mcp-server"
[effects.overrides]        # explicit classes; may loosen; shown by `lookahead doctor`
"mcp:myserver:get_thing" = "E0"
[budgets]
max_concurrent = 2
cpu_seconds_per_minute = 30
sandbox_disk_gb = 2
```
"""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from lookahead.effects.lattice import parse_effect
from lookahead.ltf.schema import Effect


class Mode(StrEnum):
    OFF = "off"
    SHADOW = "shadow"
    ON = "on"


@dataclass(frozen=True)
class Budgets:
    max_concurrent: int = 2
    cpu_seconds_per_minute: float = 30.0
    sandbox_disk_bytes: int = 2 * 1024**3


@dataclass(frozen=True)
class EffectsConfig:
    mode: Mode = Mode.SHADOW
    allow_hosts: frozenset[str] = frozenset()
    trust_annotations: frozenset[str] = frozenset()
    servers: Mapping[str, str] = field(default_factory=dict)
    overrides: Mapping[str, Effect] = field(default_factory=dict)
    budgets: Budgets = field(default_factory=Budgets)
    sources: tuple[str, ...] = ()  # files read, for `lookahead doctor`

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any], sources: tuple[str, ...] = ()) -> EffectsConfig:
        eff = data.get("effects", {}) or {}
        bud = data.get("budgets", {}) or {}
        b = Budgets()
        gb = bud.get("sandbox_disk_gb")
        return cls(
            mode=Mode(str(data.get("mode", Mode.SHADOW.value))),
            allow_hosts=frozenset(str(h).lower() for h in eff.get("allow_hosts", [])),
            trust_annotations=frozenset(str(s) for s in eff.get("trust_annotations", [])),
            servers={str(k): str(v) for k, v in (eff.get("servers", {}) or {}).items()},
            overrides={
                str(k): parse_effect(str(v)) for k, v in (eff.get("overrides", {}) or {}).items()
            },
            budgets=Budgets(
                max_concurrent=int(bud.get("max_concurrent", b.max_concurrent)),
                cpu_seconds_per_minute=float(
                    bud.get("cpu_seconds_per_minute", b.cpu_seconds_per_minute)
                ),
                sandbox_disk_bytes=(
                    int(float(gb) * 1024**3) if gb is not None else b.sandbox_disk_bytes
                ),
            ),
            sources=sources,
        )


def _merge(base: dict[str, Any], top: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in top.items():
        if isinstance(v, Mapping) and isinstance(out.get(k), Mapping):
            out[k] = _merge(dict(out[k]), v)
        else:
            out[k] = v
    return out


def load_config(global_path: Path | None = None, project_dir: Path | None = None) -> EffectsConfig:
    """Global config overridden by ``<project_dir>/.lookahead.toml``."""
    paths = []
    if global_path is None:
        base = os.environ.get("LOOKAHEAD_HOME")
        global_path = (Path(base) if base else Path.home() / ".lookahead") / "config.toml"
    paths.append(global_path)
    if project_dir is not None:
        paths.append(project_dir / ".lookahead.toml")
    data: dict[str, Any] = {}
    read: list[str] = []
    for p in paths:
        if p.is_file():
            data = _merge(data, tomllib.loads(p.read_text(encoding="utf-8")))
            read.append(str(p))
    return EffectsConfig.from_mapping(data, tuple(read))
