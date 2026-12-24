"""Number registry: every number in the README, docs site and paper (PRD 16.4).

The registry (``docs/reproduce/numbers.yaml``) names each number once: the
results file it comes from, the path inside that JSON, how to format it and
what kind of number it is. ``scripts/reproduce_report.py`` evaluates it into
``numbers.json`` and ``REPRODUCE_REPORT.md``; ``scripts/render_docs.py`` fills
``{{ key }}`` placeholders in the hand-written pages from ``numbers.json``.
Hand-written pages therefore carry no measured number of their own, and
``bare_numbers`` finds any that slipped in.

Kinds:

* ``exact``: recomputed by ``make reproduce`` and expected to match the
  committed value exactly (at display precision).
* ``timing``: recomputed, but depends on the machine and its load; shown,
  never compared.
* ``snapshot``: not recomputed by ``make reproduce`` (live LLM runs, the
  owner's real sessions, 25-minute shadow replays); the value comes from the
  committed results snapshot in ``docs/results/`` and the entry says why.

Paths are ``/``-separated keys; a segment ``name[field=value]`` picks the
element of the list ``name`` whose ``field`` equals ``value``, and a bare
integer indexes a list.
"""

from __future__ import annotations

import ast
import json
import math
import operator
import re
import statistics
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

KINDS = ("exact", "timing", "snapshot")
PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z0-9_.]+)\s*\}\}")
SNAPSHOT_DIR = Path("docs/results")


class RegistryError(ValueError):
    """A registry entry is malformed or cannot be evaluated."""


@dataclass(frozen=True)
class Entry:
    key: str
    fmt: str
    kind: str
    desc: str
    source: str | None = None  # repo-relative results file
    path: str | None = None
    expr: str | None = None  # arithmetic over earlier keys, instead of source/path
    reason: str | None = None  # why a snapshot number is not recomputed
    agg: str | None = None  # reduce a list-valued path: sum, len, count_nonzero, ...


@dataclass(frozen=True)
class Value:
    key: str
    raw: float | int | str | bool
    text: str
    kind: str
    source: str | None
    path: str | None
    expr: str | None
    desc: str


def load_registry(path: Path) -> list[Entry]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RegistryError(f"{path}: expected a mapping of keys")
    out: list[Entry] = []
    for key, spec in data.items():
        if not isinstance(spec, dict):
            raise RegistryError(f"{key}: expected a mapping")
        if not re.fullmatch(r"[A-Za-z0-9_.]+", str(key)):
            raise RegistryError(f"{key}: keys use letters, digits, '_' and '.' only")
        kind = spec.get("kind", "exact")
        if kind not in KINDS:
            raise RegistryError(f"{key}: kind {kind!r} not in {KINDS}")
        has_src = "source" in spec and "path" in spec
        if has_src == ("expr" in spec):
            raise RegistryError(f"{key}: give either source+path or expr")
        if spec.get("agg") is not None and spec["agg"] not in AGGS:
            raise RegistryError(f"{key}: agg {spec['agg']!r} not in {sorted(AGGS)}")
        if kind == "snapshot" and not spec.get("reason"):
            raise RegistryError(f"{key}: a snapshot number needs a reason")
        out.append(
            Entry(
                key=str(key),
                fmt=str(spec.get("fmt", "{v}")),
                kind=kind,
                desc=str(spec.get("desc", "")),
                source=spec.get("source"),
                path=spec.get("path"),
                expr=spec.get("expr"),
                reason=spec.get("reason"),
                agg=spec.get("agg"),
            )
        )
    return out


_SEL = re.compile(r"^(?P<name>[^\[]*)\[(?P<field>[^=\]]+)=(?P<value>[^\]]*)\]$")
AGGS: dict[str, Callable[[list[Any]], float]] = {
    "sum": lambda xs: float(sum(xs)),
    "len": lambda xs: float(len(xs)),
    "count_nonzero": lambda xs: float(sum(1 for x in xs if x)),
    "total_len": lambda xs: float(sum(len(x) for x in xs)),
    "max": lambda xs: float(max(xs)),
    "min": lambda xs: float(min(xs)),
    "median": lambda xs: float(statistics.median(xs)),
}


def resolve(doc: Any, path: str) -> Any:
    """Follow a ``/``-separated path into decoded JSON.

    ``name[field=value]`` picks the one list element whose field equals value;
    ``?field=value`` keeps every matching element and ``*`` every element (or
    dict value), after which the rest of the path applies to each and a list
    comes back (reduce it with an entry's ``agg``).
    """
    cur: list[Any] = [doc]
    many = False
    for seg in path.split("/"):
        if seg.startswith("?"):
            field, _, value = seg[1:].partition("=")
            nxt: list[Any] = []
            for c in cur:
                if not isinstance(c, list):
                    raise RegistryError(f"{path}: {seg} filters a non-list")
                nxt += [x for x in c if isinstance(x, dict) and str(x.get(field)) == value]
            cur, many = nxt, True
        elif seg == "*":
            nxt = []
            for c in cur:
                nxt += list(c.values()) if isinstance(c, dict) else list(c)
            cur, many = nxt, True
        else:
            cur = [_select(c, seg, path) for c in cur]
    return cur if many else cur[0]


def _select(cur: Any, seg: str, path: str) -> Any:
    m = _SEL.match(seg)
    if not m:
        return _step(cur, seg, path)
    if m["name"]:
        cur = _step(cur, m["name"], path)
    if not isinstance(cur, list):
        raise RegistryError(f"{path}: {seg} selects from a non-list")
    hits = [x for x in cur if isinstance(x, dict) and str(x.get(m["field"])) == m["value"]]
    if len(hits) != 1:
        raise RegistryError(f"{path}: {seg} matched {len(hits)} elements")
    return hits[0]


def _step(cur: Any, seg: str, path: str) -> Any:
    if isinstance(cur, list):
        try:
            return cur[int(seg)]
        except (ValueError, IndexError) as e:
            raise RegistryError(f"{path}: bad list index {seg!r}") from e
    if isinstance(cur, dict):
        if seg not in cur:
            raise RegistryError(f"{path}: no key {seg!r}")
        return cur[seg]
    raise RegistryError(f"{path}: cannot step into {type(cur).__name__} with {seg!r}")


_OPS: dict[type[ast.AST], Callable[..., Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.USub: operator.neg,
}


def eval_expr(expr: str, env: Mapping[str, Any]) -> float:
    """Evaluate ``+ - * /`` arithmetic over registry keys (dots allowed in names)."""
    names: dict[str, str] = {}

    def sub(m: re.Match[str]) -> str:
        alias = f"_k{len(names)}"
        names[alias] = m.group(0)
        return alias

    src = re.sub(r"[A-Za-z_][A-Za-z0-9_.]*", sub, expr)

    def ev(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
            return float(node.value)
        if isinstance(node, ast.Name):
            key = names[node.id]
            if key not in env:
                raise RegistryError(f"expr {expr!r}: unknown or later key {key!r}")
            return float(env[key])
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            return float(_OPS[type(node.op)](ev(node.left), ev(node.right)))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return float(_OPS[type(node.op)](ev(node.operand)))
        raise RegistryError(f"expr {expr!r}: only + - * / over keys and numbers")

    return ev(ast.parse(src, mode="eval"))


def format_value(raw: Any, fmt: str) -> str:
    if isinstance(raw, float) and not math.isfinite(raw):
        raise RegistryError(f"non-finite value {raw!r}")
    return fmt.format(v=raw)


def snapshot_path(source: str) -> Path:
    """Where the committed copy of a results file lives."""
    p = Path(source)
    if p.parts[:2] == ("data", "results"):
        return SNAPSHOT_DIR / Path(*p.parts[2:])
    return SNAPSHOT_DIR / p


def evaluate(entries: list[Entry], load: Callable[[str, str], Any]) -> dict[str, Value]:
    """Evaluate every entry; ``load(source, kind)`` returns the decoded JSON."""
    raw_env: dict[str, Any] = {}
    out: dict[str, Value] = {}
    cache: dict[tuple[str, str], Any] = {}
    for e in entries:
        if e.expr is not None:
            raw: Any = eval_expr(e.expr, raw_env)
        else:
            assert e.source is not None
            assert e.path is not None
            ck = (e.source, e.kind)
            if ck not in cache:
                cache[ck] = load(e.source, e.kind)
            raw = resolve(cache[ck], e.path)
            if e.agg is not None:
                if not isinstance(raw, list):
                    raise RegistryError(f"{e.key}: agg {e.agg} needs a list-valued path")
                raw = AGGS[e.agg](raw)
        if not isinstance(raw, int | float | str | bool):
            raise RegistryError(f"{e.key}: {e.path} is a {type(raw).__name__}, not a scalar")
        raw_env[e.key] = raw
        out[e.key] = Value(
            key=e.key,
            raw=raw,
            text=format_value(raw, e.fmt),
            kind=e.kind,
            source=e.source,
            path=e.path,
            expr=e.expr,
            desc=e.desc,
        )
    return out


def to_json(values: Mapping[str, Value]) -> dict[str, Any]:
    return {
        k: {
            "text": v.text,
            "raw": v.raw,
            "kind": v.kind,
            "source": v.source,
            "path": v.path,
            "expr": v.expr,
            "desc": v.desc,
        }
        for k, v in values.items()
    }


def compare(new: Mapping[str, Value], committed: Mapping[str, Any]) -> dict[str, str]:
    """Per key: ``match``, ``differs``, ``new`` or ``not compared`` (timing/snapshot)."""
    status: dict[str, str] = {}
    for k, v in new.items():
        if v.kind != "exact":
            status[k] = "not compared"
        elif k not in committed:
            status[k] = "new"
        else:
            status[k] = "match" if committed[k]["text"] == v.text else "differs"
    return status


def render(template: str, numbers: Mapping[str, Any]) -> str:
    """Fill ``{{ key }}`` placeholders from ``numbers.json`` entries."""

    def sub(m: re.Match[str]) -> str:
        key = m.group(1)
        if key not in numbers:
            raise RegistryError(f"unknown number {key!r}")
        return str(numbers[key]["text"])

    return PLACEHOLDER.sub(sub, template)


# Tokens that are names, not measurements: E1, M4, RQ3, F1-F6, ADR numbers, versions,
# section references, dates. Anything else with a digit must come from a placeholder
# or be declared in the page's ``spec-numbers`` comment (design constants, targets).
_NAME_LIKE = [
    r"\b(?:RQ|[A-Z])\d+(?:\.\d+)?\b",  # E1, M4, RQ1, F1, P1, S1, N1, G1, PRD 15.1-style ids
    r"\bADR\s+\d{4}\b",
    r"\b\d{4}-[a-z0-9-]+\.md\b",  # ADR file names
    r"\bv?\d+\.\d+\.\d+(?:a\d+)?\b",  # versions
    r"\b(?:Python|python)\s*3\.\d+\b",
    r"\b(?:Section|section|PRD|PRD Section)\s+\d+(?:\.\d+)*\b",
    r"\b20\d\d-\d\d-\d\d\b",  # dates
    r"\b[A-Za-z_]+\d+[A-Za-z_\d]*\b",  # identifiers with digits: gemma3, utf8, x86_64
]
_SPEC = re.compile(r"<!--\s*spec-numbers:(.*?)-->", re.S)
_NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?%?")


def bare_numbers(template: str) -> list[str]:
    """Numbers in a template that are neither placeholders, names nor declared specs."""
    spec: set[str] = set()
    for m in _SPEC.finditer(template):
        spec |= {s.strip() for s in m.group(1).split(",") if s.strip()}
    text = _SPEC.sub(" ", template)
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.S)
    text = re.sub(r"```.*?```", " ", text, flags=re.S)  # code blocks: commands, not numbers
    text = re.sub(r"`[^`\n]*`", " ", text)
    text = PLACEHOLDER.sub(" ", text)
    text = re.sub(r"\]\([^)]*\)", "]", text)  # link targets
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"!\[[^\]]*\]", " ", text)
    text = re.sub(r"(?m)^\s*\d+\.\s", " ", text)  # numbered list items
    text = re.sub(r"(?m)^#+\s+[\d.]+\s", " ", text)  # numbered headings
    text = re.sub(r"\b[A-Za-z]+(?:-[A-Za-z]+)*-\d+(?:\.\d+)*\b", " ", text)  # Apache-2.0
    for pat in _NAME_LIKE:
        text = re.sub(pat, " ", text)
    found = [m.group(0).rstrip(",") for m in _NUMBER.finditer(text)]
    return [n for n in found if n not in spec]


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))
