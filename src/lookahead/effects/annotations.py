"""MCP tool annotations as effect evidence (PRD 7.2 item 2, ADR 0018).

Field names and defaults are those of ``ToolAnnotations`` in the MCP schema
2025-11-25 (``Tool.annotations``): ``readOnlyHint`` (default false),
``destructiveHint`` (default true, meaningful only when not read-only),
``idempotentHint`` (default false, likewise) and ``openWorldHint`` (default
true). The spec says clients must treat annotations as untrusted unless they
come from trusted servers, so:

* :func:`hint_floor` reads only hints that are *present* and can only raise
  a class; it is joined with the registry class.
* :func:`trusted_class` applies the spec defaults and may give ``E0``; it is
  used only for servers the user lists in ``effects.trust_annotations``.
"""

from __future__ import annotations

from collections.abc import Mapping

from lookahead.effects.lattice import join
from lookahead.ltf.schema import Effect

HINTS: tuple[str, ...] = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")
DEFAULTS: dict[str, bool] = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
    "openWorldHint": True,
}


def _hints(ann: Mapping[str, object] | None) -> dict[str, bool] | None:
    """Present boolean hints; ``None`` if any present hint is not a boolean."""
    if not ann:
        return {}
    out: dict[str, bool] = {}
    for k in HINTS:
        if k in ann:
            v = ann[k]
            if not isinstance(v, bool):
                return None
            out[k] = v
    return out


def hint_floor(ann: Mapping[str, object] | None, base: Effect = Effect.LOCAL_READ) -> Effect:
    """The class the present hints force a tool up to (never down).

    * ``readOnlyHint: false`` -> at least ``E4``; with ``openWorldHint: true``
      ``E5``.
    * ``destructiveHint: true`` without ``readOnlyHint: true`` -> ``E4``.
    * ``openWorldHint: true`` -> ``E3``, unless the registry already knows
      the tool as an ``E2`` read of its own API host.
    * Contradictory (read-only and destructive) or malformed hints ->
      ``UNKNOWN``.
    """
    h = _hints(ann)
    if h is None:
        return Effect.UNKNOWN
    ro, de, ow = h.get("readOnlyHint"), h.get("destructiveHint"), h.get("openWorldHint")
    if ro is True and de is True:
        return Effect.UNKNOWN
    floor = Effect.LOCAL_READ
    if ro is False:
        floor = join(floor, Effect.EXTERNAL_EFFECT if ow is True else Effect.LOCAL_WRITE)
    if de is True and ro is not True:
        floor = join(floor, Effect.LOCAL_WRITE)
    if ow is True and base is not Effect.NET_READ_TRUSTED:
        floor = join(floor, Effect.NET_READ_UNTRUSTED)
    return floor


def trusted_class(ann: Mapping[str, object] | None) -> Effect:
    """Class from annotations with spec defaults, for a server the user trusts.

    Read-only + closed world -> ``E0``; read-only + open world -> ``E3``;
    not read-only -> ``E4`` (closed world) or ``E5`` (open world).
    No annotations at all -> ``UNKNOWN``.
    """
    h = _hints(ann)
    if h is None or not h:
        return Effect.UNKNOWN
    v = {**DEFAULTS, **h}
    if v["readOnlyHint"]:
        if h.get("destructiveHint") is True:
            return Effect.UNKNOWN
        return Effect.NET_READ_UNTRUSTED if v["openWorldHint"] else Effect.LOCAL_READ
    return Effect.EXTERNAL_EFFECT if v["openWorldHint"] else Effect.LOCAL_WRITE
