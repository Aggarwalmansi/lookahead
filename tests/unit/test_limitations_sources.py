"""The hand-written source table of docs/LIMITATIONS_AND_ROADMAP.md matches the data."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from lookahead.reproduce import RegistryError, resolve

ROOT = Path(__file__).resolve().parents[2]
PAGE = (ROOT / "docs/LIMITATIONS_AND_ROADMAP.md").read_text(encoding="utf-8")
NUMBERS = json.loads((ROOT / "docs/reproduce/numbers.json").read_text(encoding="utf-8"))["numbers"]
ROWS = [
    [c.strip() for c in line.strip("|").split("|")]
    for line in PAGE.split("## Sources")[1].splitlines()
    if re.match(r"\| \d+ \|", line)
]


def numeric(text: str) -> tuple[float, int]:
    """Value and decimal places of a displayed number such as ``1.0054x`` or ``4.2%``."""
    m = re.match(r"[\d,]*\.?\d+", text)
    assert m, text
    raw = m.group(0).replace(",", "")
    return float(raw), len(raw.partition(".")[2])


@pytest.mark.parametrize("row", ROWS, ids=lambda r: f"ref{r[0]}")
def test_row_matches_its_source(row: list[str]) -> None:
    ref, value, file, field, key = row
    checked = False
    keys = re.findall(r"`([^`]+)`", key)
    if len(keys) == 1:
        assert numeric(NUMBERS[keys[0]]["text"]) == numeric(value)
        checked = True
    fields = re.findall(r"`([^`]+)`", field)
    if len(fields) == 1:
        try:
            got = resolve(
                json.loads((ROOT / "docs/results" / file.strip("`")).read_text()), fields[0]
            )
        except RegistryError:
            got = None  # a filter or aggregate described in words
        if isinstance(got, int | float) and not isinstance(got, bool):
            want, places = numeric(value)
            assert round(got, places) == pytest.approx(want), ref
            checked = True
    if not checked:
        assert ref in BY_HAND, f"row {ref} is not checked"


#: Aggregates described in words, checked by ``test_aggregates``.
BY_HAND = {"5", "10", "21", "26", "35", "45", "46"}


def test_aggregates() -> None:
    b1 = json.loads((ROOT / "docs/results/bench/b1.json").read_text())
    value = {r[0]: r[1] for r in ROWS}

    def median(xs: list[float]) -> float:
        return sorted(xs)[len(xs) // 2]

    for ref, name in (("45", "ceiling_naive"), ("46", "ceiling_policy")):
        assert f"{median([c[name] for c in b1['ceilings'].values()]):.4f}x" == value[ref]
    off = [r for r in b1["per_task"] if r["config"] == "off"]
    assert f"{sum(bool(r['resolved']) for r in off)} of {len(off)}" == value["35"]
    scale = json.loads((ROOT / "docs/results/sim/summary.json").read_text())
    assert f"{scale['scale']['issued']:,}; {scale['scale']['served']:,}" == value["21"]
    for k in ("ev-risk0.25", "ev-risk4"):
        assert f"{scale['s2'][k]['speedup_aggregate']:.4f}x" == value["26"]
    for ref, cfg in (("5", "on"), ("10", "oracle")):
        lo, hi = (NUMBERS[f"b1.{cfg}.{e}"]["text"] for e in ("lo", "hi"))
        assert f"{lo}, {hi}" == value[ref]


def test_every_cited_reference_exists() -> None:
    cited = {int(n) for n in re.findall(r"\[(\d+)\]", PAGE.split("## Sources")[0])}
    assert cited == {int(r[0]) for r in ROWS}
