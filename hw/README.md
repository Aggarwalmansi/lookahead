# hw — Verilog perceptron tool predictor (M4-HW, E10)

**Purpose.** This is PRD 15's hardware lens on tool prediction. A perceptron
predicts the next tool group from a 33-bit global history. It has fixed
state (544 bytes) and a fixed latency (3 cycles), and it is verified
bit-exact against a Python golden model on held-out agent traces. The
design is in ADR 0011.

| File | Content |
| --- | --- |
| `rtl/predictor.v` | Synthesizable module: `clk, rst, valid_in, hist_in[32:0], actual_in[3:0], update_in -> pred_out[3:0], margin_out[11:0], valid_out` |
| `tb/tb_predictor.v` | Testbench: reads `+trace=` (38-bit records), drives one per cycle, writes `+out=` and the final weights |
| `golden.py` | `trace` (from the datasets), `expect` (golden outputs), `check` (golden vs RTL) |
| `../src/lookahead/predict/hw_perceptron.py` | The golden model's arithmetic (unit-tested) |
| `data/` | Committed held-out trace (100,000 records), pretrained initial weights, `trace_meta.json` (sha256s, accuracy) |
| `reports/` | Yosys `stat` output and the E10 report (`scripts/hw_report.py`) |
| `Makefile` | `make -C hw sim / check / synth / wave / trace` |

## Requirements

- **Icarus Verilog** (`iverilog`, `vvp`) for `sim` and `check`, in CI too.
- **Yosys** for `synth`.
- **GTKWave**, optionally, to view `build/wave.vcd`.

All are free (GPL/ISC) and installed separately; none is a Python
dependency.

## Invariants

- `make -C hw check` exits 0 only if every RTL output and every final
  weight equals the golden model's.
- `hw_perceptron.run(lag=2)` is the RTL's timing with back-to-back
  records. Change one and the other must change with it.
- The trace holds only 4-bit tool groups and a failure bit, so it is
  privacy-safe (no paths, prompts or contents).

## Paper paragraph (E10)

We built the perceptron tool predictor as synthesizable Verilog: 16 tool
groups, a 33-bit global history and 8-bit saturating weights, in a
3-stage pipeline. It agrees bit for bit with a Python golden model on
100,000 held-out predictions, including all online weight updates. It
needs 544 bytes of state, about 87.8K generic cells and 4,703 flip-flops,
and answers in 3 cycles at one prediction per cycle. Its group accuracy
(42.9%) is below that of the 166× larger hashed-history software
perceptron (50.7%) and above the majority class (31.1%). That gap prices
what unbounded state buys an agent-side predictor, under the bounded
memory and constant-time prediction a runtime on the critical path
needs. (Numbers: `hw/reports/README.md`.)
