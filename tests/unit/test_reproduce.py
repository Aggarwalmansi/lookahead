"""Number registry: path resolution, expressions, formats, templates (PRD 16.4)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from lookahead.reproduce import (
    AGGS,
    RegistryError,
    Value,
    bare_numbers,
    compare,
    eval_expr,
    evaluate,
    load_registry,
    render,
    resolve,
    snapshot_path,
)

DOC: dict[str, Any] = {
    "a": {"b c": 1.5, "list": [10, 20]},
    "rows": [
        {"name": "x", "kind": "naive", "n": 1, "s": ["k1"]},
        {"name": "y", "kind": "policy", "n": 0, "s": []},
        {"name": "z", "kind": "naive", "n": 2, "s": ["k2", "k3"]},
    ],
}


def test_resolve_paths() -> None:
    assert resolve(DOC, "a/b c") == 1.5
    assert resolve(DOC, "a/list/1") == 20
    assert resolve(DOC, "rows[name=y]/n") == 0
    assert resolve(DOC, "rows/?kind=naive/n") == [1, 2]
    assert resolve(DOC["rows"], "?kind=policy/name") == ["y"]  # a list at the root
    assert resolve(DOC, "rows/*/name") == ["x", "y", "z"]
    assert resolve(DOC, "a/*") == [1.5, [10, 20]]


@pytest.mark.parametrize("path", ["a/missing", "rows[name=q]/n", "?kind=naive", "a/list/9"])
def test_resolve_errors(path: str) -> None:
    doc = DOC if path != "?kind=naive" else {"rows": 1}
    with pytest.raises(RegistryError):
        resolve(doc, path if path != "?kind=naive" else "rows/?kind=naive")


def test_eval_expr() -> None:
    env = {"x.a": 3.0, "y": 4}
    assert eval_expr("x.a + y * 2", env) == 11.0
    assert eval_expr("-(x.a - y) / 2", env) == 0.5
    with pytest.raises(RegistryError):
        eval_expr("z + 1", env)
    with pytest.raises(RegistryError):
        eval_expr("__import__('os')", env)


def write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "numbers.yaml"
    p.write_text(text)
    return p


@pytest.mark.parametrize(
    "text",
    [
        "k:\n  kind: guess\n  source: f.json\n  path: a\n",
        "k:\n  source: f.json\n",  # no path, no expr
        "k:\n  source: f.json\n  path: a\n  expr: '1'\n",  # both
        "k:\n  kind: snapshot\n  source: f.json\n  path: a\n",  # snapshot without reason
        "k:\n  source: f.json\n  path: a\n  agg: mode\n",
        "bad key:\n  expr: '1'\n",
    ],
)
def test_registry_rejects(tmp_path: Path, text: str) -> None:
    with pytest.raises(RegistryError):
        load_registry(write(tmp_path, text))


def test_evaluate_formats_and_aggregates(tmp_path: Path) -> None:
    reg = write(
        tmp_path,
        """
top:
  source: f.json
  path: a/b c
  fmt: "{v:.1%}"
hits:
  source: f.json
  path: "rows/?kind=naive/n"
  agg: count_nonzero
  fmt: "{v:.0f}"
leaked:
  source: f.json
  path: "rows/?kind=naive/s"
  agg: total_len
  fmt: "{v:.0f}"
both:
  expr: hits + leaked
  fmt: "{v:,.0f}"
""",
    )
    loads: list[tuple[str, str]] = []

    def load(source: str, kind: str) -> Any:
        loads.append((source, kind))
        return DOC

    vals = evaluate(load_registry(reg), load)
    assert {k: v.text for k, v in vals.items()} == {
        "top": "150.0%",
        "hits": "2",
        "leaked": "3",
        "both": "5",
    }
    assert loads == [("f.json", "exact")]  # one read per source


def test_non_scalar_is_an_error(tmp_path: Path) -> None:
    reg = write(tmp_path, "k:\n  source: f.json\n  path: a/list\n")
    with pytest.raises(RegistryError):
        evaluate(load_registry(reg), lambda s, k: DOC)


def v(key: str, text: str, kind: str = "exact") -> Value:
    return Value(key, 0, text, kind, "f.json", "a", None, "")


def test_compare() -> None:
    new = {"a": v("a", "1"), "b": v("b", "2"), "c": v("c", "3"), "t": v("t", "9", "timing")}
    old = {"a": {"text": "1"}, "b": {"text": "2.5"}, "t": {"text": "8"}}
    assert compare(new, old) == {"a": "match", "b": "differs", "c": "new", "t": "not compared"}


def test_render() -> None:
    nums = {"x.y": {"text": "0.572"}}
    assert render("top-1 {{ x.y }} and {{x.y}}", nums) == "top-1 0.572 and 0.572"
    with pytest.raises(RegistryError):
        render("{{ nope }}", nums)


def test_bare_numbers() -> None:
    text = """<!-- spec-numbers: 16, 33 -->
E1 and M4 reach {{ pred.top1 }} in Section 7.4 of PRD 15.1, ADR 0011, v0.1.0, Python 3.11.
16 groups, 33 bits, `make -C hw check 100`, [link](https://x.org/2603.18897), gemma3.
```bash
pipx install lookahead==0.1.0 && echo 99
```
But 42.9% and 1,217 calls were typed by hand.
"""
    assert bare_numbers(text) == ["42.9%", "1,217"]


def test_snapshot_path() -> None:
    assert snapshot_path("data/results/sim/summary.json") == Path("docs/results/sim/summary.json")
    assert snapshot_path("hw/build/check.json") == Path("docs/results/hw/build/check.json")


def test_median_agg() -> None:
    assert AGGS["median"]([3, 1, 10]) == 3.0
