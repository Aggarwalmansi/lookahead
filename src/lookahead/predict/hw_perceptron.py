"""M4-HW: the hardware perceptron tool predictor's bit-exact model (PRD 15; ADR 0011).

This is the reference ("golden") model for ``hw/rtl/predictor.v``. It uses
the same integer arithmetic and the same pipeline timing, so its outputs
must equal the RTL's bit for bit.

**Classes.** The 22 predictor classes fold into :data:`N_GROUPS` = 16
groups, so a class id fits in 4 bits (:data:`GROUP_OF`).

**Input.** A 33-bit history vector (:func:`history_bits`):
- bits ``[4j+3:4j]`` hold the group of the ``(j+1)``-th most recent call,
  for ``j = 0..7``;
- bit 32 is set when the most recent call failed.

At the start of a session the history is all zeros. Each bit enters the
dot product as ``x_i = +1`` (bit set) or ``-1`` (bit clear), as in Jiménez
and Lin's perceptron branch predictor.

**Score.** ``score[c] = bias[c] + sum_i w[c][i] * x_i``. Weights and biases
are saturating signed 8-bit values, so a score fits in 14 bits signed.

**Prediction.** The prediction is ``argmax(score)``; ties go to the lowest
index. The margin is ``top - second``, saturated to 12 bits.

**Training** (when ``update`` is set):
- the rival is the best class other than ``actual`` (lowest index on ties);
- if ``pred != actual`` or ``score[actual] - score[rival] <= THETA``, then
  ``w[actual] += x``, ``w[rival] -= x``, ``bias[actual] += 1`` and
  ``bias[rival] -= 1``, all saturating;
- ``THETA = floor(1.93 * 33 + 14) = 77``.

**Pipeline (delayed update).** The RTL has three stages:
1. register the inputs;
2. compute the scores;
3. take the argmax, the margin and the update.

With one record per cycle, the scores of record ``k`` see the updates of
records ``<= k - 2`` only. The update of record ``k`` is applied on top of
the update of ``k - 1``. :func:`run` reproduces this exactly;
``lag=0`` gives the immediate-update (software) variant.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from lookahead.predict.events import CLASSES

N_GROUPS = 16
H = 8
N_BITS = 4 * H + 1  # 33
THETA = int(1.93 * N_BITS + 14)  # 77
WMIN, WMAX = -128, 127
MARGIN_MAX = (1 << 12) - 1
PIPELINE_LAG = 2

#: 4-bit group of each predictor class (PRD 15.1: 16 canonical tool groups).
GROUP_NAMES: tuple[str, ...] = (
    "read_file", "list_dir", "search", "edit", "run_tests", "run_build_lint",
    "run_shell_read", "run_shell_write", "git_read", "git_write", "web", "mcp",
    "todo", "subagent", "end", "other",
)  # fmt: skip
_FOLD = {
    "search_text": "search",
    "search_files": "search",
    "edit_file": "edit",
    "write_file": "edit",
    "run_build": "run_build_lint",
    "run_lint": "run_build_lint",
    "web_fetch": "web",
    "web_search": "web",
    "mcp_read": "mcp",
    "mcp_write": "mcp",
    "submit": "end",
    "<end>": "end",
}
GROUP_OF: tuple[int, ...] = tuple(GROUP_NAMES.index(_FOLD.get(c, c)) for c in CLASSES)


def _sat(v: int) -> int:
    return WMIN if v < WMIN else WMAX if v > WMAX else v


def history_bits(groups: Sequence[int], last_failed: bool) -> int:
    """The 33-bit history: ``groups`` is the session so far, oldest first."""
    h = 0
    for j in range(H):
        g = groups[-1 - j] if j < len(groups) else 0
        h |= (g & 0xF) << (4 * j)
    return h | (int(last_failed) << 32)


@dataclass(frozen=True)
class Record:
    hist: int  # 33 bits
    actual: int  # 4 bits
    update: bool = True


@dataclass(frozen=True)
class Output:
    pred: int  # 4 bits
    margin: int  # 12 bits


@dataclass
class Weights:
    #: ``w[c][i]`` for class ``c``, history bit ``i``; ``bias[c]``.
    w: list[list[int]] = field(default_factory=lambda: [[0] * N_BITS for _ in range(N_GROUPS)])
    bias: list[int] = field(default_factory=lambda: [0] * N_GROUPS)

    def copy(self) -> Weights:
        return Weights([row[:] for row in self.w], self.bias[:])

    def scores(self, hist: int) -> list[int]:
        x = [1 if (hist >> i) & 1 else -1 for i in range(N_BITS)]
        return [self.bias[c] + sum(wi * xi for wi, xi in zip(self.w[c], x, strict=True))
                for c in range(N_GROUPS)]  # fmt: skip

    def apply(self, hist: int, target: int, rival: int) -> None:
        for i in range(N_BITS):
            x = 1 if (hist >> i) & 1 else -1
            self.w[target][i] = _sat(self.w[target][i] + x)
            self.w[rival][i] = _sat(self.w[rival][i] - x)
        self.bias[target] = _sat(self.bias[target] + 1)
        self.bias[rival] = _sat(self.bias[rival] - 1)

    # -- hex image, the RTL's $readmemh layout ---------------------------------------
    def to_hex(self) -> str:
        """One byte per line: class 0 bias, class 0 w[0..32], class 1 bias, ..."""
        out = []
        for c in range(N_GROUPS):
            out.append(f"{self.bias[c] & 0xFF:02x}")
            out.extend(f"{v & 0xFF:02x}" for v in self.w[c])
        return "\n".join(out) + "\n"

    @classmethod
    def from_hex(cls, text: str) -> Weights:
        vals = [int(t, 16) for t in text.split()]
        if len(vals) != N_GROUPS * (N_BITS + 1):
            raise ValueError(f"expected {N_GROUPS * (N_BITS + 1)} bytes, got {len(vals)}")
        s = [v - 256 if v > 127 else v for v in vals]
        k = N_BITS + 1
        return cls([s[c * k + 1 : (c + 1) * k] for c in range(N_GROUPS)],
                   [s[c * k] for c in range(N_GROUPS)])  # fmt: skip


def _argmax(s: Sequence[int], skip: int = -1) -> int:
    best = -1
    for c, v in enumerate(s):
        if c != skip and (best < 0 or v > s[best]):
            best = c
    return best


def decide(s: Sequence[int], actual: int) -> tuple[Output, int, bool]:
    """(output, rival, train?) from the scores of one record."""
    pred = _argmax(s)
    second = max(v for c, v in enumerate(s) if c != pred)
    margin = min(s[pred] - second, MARGIN_MAX)
    rival = _argmax(s, skip=actual)
    train = pred != actual or s[actual] - s[rival] <= THETA
    return Output(pred, margin), rival, train


def run(records: Iterable[Record], weights: Weights, lag: int = PIPELINE_LAG) -> list[Output]:
    """Outputs for back-to-back records; ``weights`` is updated in place.

    The scores of record ``k`` use the updates of records ``<= k - lag``.
    Updates are applied in record order."""
    pending: list[tuple[int, int, int] | None] = []
    out = []
    for rec in records:
        while len(pending) > lag - 1 and pending:
            p = pending.pop(0)
            if p is not None:
                weights.apply(*p)
        o, rival, train = decide(weights.scores(rec.hist), rec.actual)
        out.append(o)
        pending.append((rec.hist, rec.actual, rival) if rec.update and train else None)
        if lag == 0:
            p = pending.pop(0)
            if p is not None:
                weights.apply(*p)
    for p in pending:
        if p is not None:
            weights.apply(*p)
    return out


# -- trace files (hw/tb) -------------------------------------------------------------
def record_hex(r: Record) -> str:
    """38-bit word, 10 hex digits: ``{update, actual[3:0], hist[32:0]}``."""
    return f"{(int(r.update) << 37) | ((r.actual & 0xF) << 33) | r.hist:010x}"


def parse_record(word: str) -> Record:
    v = int(word, 16)
    return Record(v & ((1 << 33) - 1), (v >> 33) & 0xF, bool((v >> 37) & 1))


def output_hex(o: Output) -> str:
    """16-bit word, 4 hex digits: ``{pred[3:0], margin[11:0]}``."""
    return f"{(o.pred << 12) | o.margin:04x}"


def session_records(
    tools: Sequence[str], failed: Sequence[bool], update: bool = True
) -> list[Record]:
    """One record per call: the history before it, and its group."""
    groups: list[int] = []
    out = []
    for t, f_prev in zip(tools, [False, *failed[:-1]], strict=True):
        g = GROUP_OF[CLASSES.index(t)]
        out.append(Record(history_bits(groups, f_prev), g, update))
        groups.append(g)
    return out
