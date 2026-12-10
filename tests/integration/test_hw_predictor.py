"""M4-HW RTL vs golden model (PRD 15; skipped without Icarus Verilog)."""

from __future__ import annotations

import random
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lookahead.predict import hw_perceptron as hw

ROOT = Path(__file__).resolve().parents[2]
HW = ROOT / "hw"

pytestmark = pytest.mark.skipif(
    shutil.which("iverilog") is None or shutil.which("vvp") is None,
    reason="Icarus Verilog not installed",
)


def _simulate(tmp: Path, records: list[hw.Record], w: hw.Weights) -> tuple[list[str], list[str]]:
    (tmp / "trace.hex").write_text("".join(hw.record_hex(r) + "\n" for r in records))
    (tmp / "init.hex").write_text(w.to_hex())
    vvp = tmp / "tb.vvp"
    subprocess.run(
        ["iverilog", "-g2012", "-o", str(vvp), f'-Ptb_predictor.INIT_FILE="{tmp / "init.hex"}"',
         str(HW / "rtl" / "predictor.v"), str(HW / "tb" / "tb_predictor.v")],
        check=True, capture_output=True,
    )  # fmt: skip
    r = subprocess.run(
        ["vvp", "-n", str(vvp), f"+trace={tmp / 'trace.hex'}", f"+n={len(records)}",
         f"+out={tmp / 'out.hex'}", f"+weights_out={tmp / 'w_out.hex'}"],
        check=True, capture_output=True, text=True, cwd=tmp,
    )  # fmt: skip
    assert "first output 3 cycles after the first input" in r.stdout
    return (tmp / "out.hex").read_text().split(), (tmp / "w_out.hex").read_text().split()


def _records(n: int, seed: int) -> list[hw.Record]:
    rng = random.Random(seed)
    groups: list[int] = []
    out = []
    for _ in range(n):
        g = rng.choice([0, 0, 3, 4, 4, 6, 14, rng.randrange(16)])
        out.append(hw.Record(hw.history_bits(groups, rng.random() < 0.2), g, rng.random() < 0.9))
        groups.append(g)
    return out


@pytest.mark.parametrize("init", ["zero", "random"])
def test_rtl_is_bit_exact_with_the_golden_model(tmp_path: Path, init: str) -> None:
    rng = random.Random(7)
    w = hw.Weights()
    if init == "random":  # near the rails, so saturation is exercised
        w = hw.Weights(
            [[rng.choice([-128, -127, 126, 127, rng.randint(-128, 127)]) for _ in range(33)]
             for _ in range(16)],
            [rng.randint(-128, 127) for _ in range(16)],
        )  # fmt: skip
    records = _records(1500, seed=3)
    out, w_out = _simulate(tmp_path, records, w)
    golden = hw.Weights.from_hex(w.to_hex())
    want = [hw.output_hex(o) for o in hw.run(records, golden)]
    assert out == want
    assert w_out == golden.to_hex().split()


def test_check_fails_on_a_single_flipped_output(tmp_path: Path) -> None:
    records = _records(200, seed=4)
    data, build = tmp_path / "data", tmp_path / "build"
    data.mkdir()
    build.mkdir()
    (data / "trace.hex").write_text("".join(hw.record_hex(r) + "\n" for r in records))
    (data / "weights_init.hex").write_text(hw.Weights().to_hex())
    args = [sys.executable, str(HW / "golden.py")]
    common = ["--out", str(data), "--build", str(build)]
    subprocess.run([*args, "expect", *common], check=True, capture_output=True)
    shutil.copy(build / "golden.hex", build / "out.hex")
    shutil.copy(build / "golden_weights.hex", build / "weights_out.hex")
    assert subprocess.run([*args, "check", *common], capture_output=True).returncode == 0
    lines = (build / "out.hex").read_text().split()
    lines[57] = f"{int(lines[57], 16) ^ 1:04x}"
    (build / "out.hex").write_text("\n".join(lines) + "\n")
    r = subprocess.run([*args, "check", *common], capture_output=True, text=True)
    assert r.returncode == 1
    assert '"first_mismatch": 57' in r.stdout
