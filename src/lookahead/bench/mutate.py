"""Seeded bugs: single-token mutations of library code (PRD 13.4; ADR 0025).

``sites(source)`` lists the places where one token can be swapped:
- comparisons: ``<`` / ``<=``, ``>`` / ``>=``, ``==`` / ``!=``;
- binary ``+`` / ``-`` and ``+=`` / ``-=``;
- ``and`` / ``or``;
- ``True`` / ``False``.

Only code inside a function body is used: no module-level code, no
decorators, no default arguments. Strings and comments are never touched,
because the search works on tokens. ``apply(source, site)`` returns the
mutated source; the builder keeps a mutant only if it compiles and makes
between 1 and 5 existing tests fail.
"""

from __future__ import annotations

import ast
import io
import random
import tokenize
from collections.abc import Sequence
from dataclasses import dataclass

SWAPS: dict[str, str] = {
    "<": "<=",
    "<=": "<",
    ">": ">=",
    ">=": ">",
    "==": "!=",
    "!=": "==",
    "+": "-",
    "-": "+",
    "+=": "-=",
    "-=": "+=",
    "and": "or",
    "or": "and",
    "True": "False",
    "False": "True",
}
#: A ``+``/``-`` is binary only after an operand.
_OPERAND_END = {tokenize.NAME, tokenize.NUMBER, tokenize.STRING}
_KEYWORD_NOT_OPERAND = {
    "return",
    "if",
    "elif",
    "while",
    "and",
    "or",
    "not",
    "in",
    "is",
    "else",
    "lambda",
    "yield",
    "assert",
    "for",
}


@dataclass(frozen=True)
class Site:
    line: int  # 1-based
    col: int  # 0-based
    old: str
    new: str
    function: str  # qualified name of the enclosing function


def _bodies(tree: ast.AST) -> list[tuple[int, int, str]]:
    """(first body line, last line, qualified name) of every function."""
    out: list[tuple[int, int, str]] = []

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                name = f"{prefix}{child.name}"
                body = child.body
                first = body[0]
                if (  # skip the docstring
                    isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)
                    and len(body) > 1
                ):
                    first = body[1]
                out.append((first.lineno, child.end_lineno or child.lineno, name))
                visit(child, name + ".")
            elif isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")
            else:
                visit(child, prefix)

    visit(tree, "")
    return out


def _innermost(bodies: Sequence[tuple[int, int, str]], line: int) -> str | None:
    best: tuple[int, str] | None = None
    for a, b, name in bodies:
        if a <= line <= b and (best is None or b - a < best[0]):
            best = (b - a, name)
    return best[1] if best else None


def sites(source: str) -> list[Site]:
    tree = ast.parse(source)
    bodies = _bodies(tree)
    out: list[Site] = []
    prev: tokenize.TokenInfo | None = None
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        text = tok.string
        if text in SWAPS and tok.type in (tokenize.OP, tokenize.NAME):
            ok = True
            if text in ("+", "-"):
                ok = prev is not None and (
                    (prev.type in _OPERAND_END and prev.string not in _KEYWORD_NOT_OPERAND)
                    or prev.string in (")", "]", "}")
                )
            fn = _innermost(bodies, tok.start[0]) if ok else None
            if fn is not None:
                out.append(Site(tok.start[0], tok.start[1], text, SWAPS[text], fn))
        if tok.type not in (tokenize.NL, tokenize.NEWLINE, tokenize.COMMENT):
            prev = tok
    return out


def apply(source: str, site: Site) -> str:
    lines = source.splitlines(keepends=True)
    line = lines[site.line - 1]
    end = site.col + len(site.old)
    longer = not site.old.isalpha() and line[end : end + 1] in ("=", "<", ">")
    if line[site.col : end] != site.old or longer:
        raise ValueError(f"no {site.old!r} at {site.line}:{site.col}")
    lines[site.line - 1] = line[: site.col] + site.new + line[site.col + len(site.old) :]
    out = "".join(lines)
    compile(out, "<mutant>", "exec")
    return out


def shuffled(items: Sequence[Site], seed: int, key: str) -> list[Site]:
    rng = random.Random(f"{seed}:{key}")
    out = list(items)
    rng.shuffle(out)
    return out
