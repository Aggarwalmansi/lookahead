"""Effect classification of one tool call (PRD 7.2, ADR 0018).

Sources, in order:

1. A **user override** in config (``agent:tool`` or ``mcp:<server name>:<tool>``,
   or ``mcp:<server name>:*``) is final: it is the only way to loosen a class,
   and ``lookahead doctor`` lists every override.
2. The **static registry** gives the base class. Shell tools are classified
   by :mod:`lookahead.effects.shell`. MCP servers match only by package
   identity (from the gateway's upstream command, or the user's
   ``effects.servers`` map), never by the name a user gave them.
3. **MCP annotations** that are present can only raise the class
   (:func:`~lookahead.effects.annotations.hint_floor`). For a server in
   ``effects.trust_annotations`` that the registry does not know, the
   annotations themselves give the class.
4. Anything else is ``UNKNOWN``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from lookahead.effects.annotations import hint_floor, trusted_class
from lookahead.effects.config import EffectsConfig
from lookahead.effects.lattice import join
from lookahead.effects.registry import Entry, Registry, load_registry
from lookahead.effects.shell import ShellVerdict, classify_shell
from lookahead.ltf.schema import Effect

__all__ = ["Classification", "Classifier", "ServerRef", "split_mcp_name"]


@dataclass(frozen=True, slots=True)
class ServerRef:
    name: str  # the user's name for the server
    package: str | None = None  # package identity, e.g. "mcp-server-git"


@dataclass(frozen=True, slots=True)
class Classification:
    effect: Effect
    source: str  # override | registry | shell | annotations | default
    reason: str
    key: str
    hosts: tuple[str, ...] = ()
    shell: ShellVerdict | None = None


_DEFAULT_SHELLS = frozenset({"", "bash", "sh", "zsh", "/bin/bash", "/bin/sh", "/bin/zsh"})


def split_mcp_name(tool_raw: str) -> tuple[str, str] | None:
    """``mcp__<server>__<tool>`` -> ``(server, tool)``."""
    if not tool_raw.startswith("mcp__"):
        return None
    server, sep, tool = tool_raw[len("mcp__") :].partition("__")
    return (server, tool) if sep and server and tool else None


class Classifier:
    def __init__(
        self, config: EffectsConfig | None = None, registry: Registry | None = None
    ) -> None:
        self.config = config or EffectsConfig()
        self.registry = registry or load_registry()

    # -- helpers ---------------------------------------------------------

    def _override(self, *keys: str) -> Effect | None:
        for k in keys:
            if k in self.config.overrides:
                return self.config.overrides[k]
        return None

    def _shell(self, entry: Entry, args: object, key: str) -> Classification:
        cmd = args.get(entry.shell or "") if isinstance(args, Mapping) else None
        if not isinstance(cmd, str):
            return Classification(Effect.UNKNOWN, "shell", "no command string", key)
        if isinstance(args, Mapping):
            if args.get("run_in_background") is True:
                return Classification(Effect.UNKNOWN, "shell", "background command", key)
            if args.get("tty") is True:
                return Classification(Effect.UNKNOWN, "shell", "interactive tty", key)
            sh = args.get("shell")
            if sh is not None and (not isinstance(sh, str) or sh not in _DEFAULT_SHELLS):
                return Classification(Effect.UNKNOWN, "shell", "non-default shell", key)
        v = classify_shell(cmd)
        return Classification(v.effect, "shell", v.reason, key, shell=v)

    # -- entry points ----------------------------------------------------

    def builtin(self, agent: str, tool: str, args: object = None) -> Classification:
        key = f"{agent}:{tool}"
        o = self._override(key)
        if o is not None:
            return Classification(o, "override", "user override in config", key)
        entry = self.registry.agent_tool(agent, tool)
        if entry is None:
            return Classification(Effect.UNKNOWN, "default", "not in the registry", key)
        if entry.shell is not None:
            return self._shell(entry, args, key)
        assert entry.effect is not None
        return Classification(entry.effect, "registry", entry.note or entry.source, key)

    def mcp(
        self,
        server: ServerRef,
        tool: str,
        args: object = None,
        annotations: Mapping[str, object] | None = None,
    ) -> Classification:
        key = f"mcp:{server.name}:{tool}"
        o = self._override(key, f"mcp:{server.name}:*")
        if o is not None:
            return Classification(o, "override", "user override in config", key)
        package = server.package or self.config.servers.get(server.name)
        srv = self.registry.server_for(package)
        entry = srv.tools.get(tool) if srv else None
        if srv is None or entry is None:
            if server.name in self.config.trust_annotations:
                eff = trusted_class(annotations)
                return Classification(eff, "annotations", "annotations of a trusted server", key)
            why = "package not in the registry" if srv is None else "tool not in the registry"
            return Classification(Effect.UNKNOWN, "default", why, key)
        assert entry.effect is not None
        floor = hint_floor(annotations, entry.effect)
        eff = join(entry.effect, floor)
        v: ShellVerdict | None = None  # kept on every result: the secret check needs the words
        if entry.shell_arg is not None and isinstance(args, Mapping) and entry.shell_arg in args:
            cmd = args[entry.shell_arg]
            v = classify_shell(cmd) if isinstance(cmd, str) else None
            if entry.effect is Effect.HERMETIC_COMPUTE and v is not None and v.effect is not eff:
                # It would run in a sandbox copy, where a plain read can differ (ADR 0034).
                why = "not a test runner" if v.effect is Effect.LOCAL_READ else v.reason
                why = f"{entry.shell_arg}: {why}"
                return Classification(Effect.UNKNOWN, "shell", why, key, (), v)
            eff = join(eff, v.effect if v is not None else Effect.UNKNOWN)
            if eff is not entry.effect:
                why = v.reason if v is not None else "command is not a string"
                return Classification(eff, "shell", f"{entry.shell_arg}: {why}", key, (), v)
        hosts = srv.hosts.get(package or "", ()) if eff is Effect.NET_READ_TRUSTED else ()
        if eff is not entry.effect:
            return Classification(eff, "annotations", "annotations raised the class", key, hosts, v)
        return Classification(eff, "registry", entry.note or srv.source, key, hosts, v)

    def claude_code(
        self, tool_raw: str, args: object = None, annotations: Mapping[str, object] | None = None
    ) -> Classification:
        """Classify a tool name as recorded by Claude Code (``mcp__s__t`` included)."""
        split = split_mcp_name(tool_raw)
        if split is not None:
            return self.mcp(ServerRef(split[0]), split[1], args, annotations)
        return self.builtin("claude-code", tool_raw, args)
