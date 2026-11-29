"""M3: one-layer GRU over event tokens (PRD 8.2), in NumPy.

No deep-learning framework is needed: the model is small (128 hidden
units, ~90k parameters) and the input vocabulary is 45 event codes, so a
hand-written forward and backward pass (backprop through time, checked
against finite differences in the tests) trains on CPU in minutes.

**Input** at position ``t``: an embedding of the event code (tool and
error bit; ``BOS`` at the start) concatenated with an embedding of the
agent code. **Output**: logits over the tool classes of the next event.
Equations (as PyTorch's ``nn.GRU``)::

    r = sigmoid(x Wx_r + bx_r + h Wh_r)
    z = sigmoid(x Wx_z + bx_z + h Wh_z)
    n = tanh(x Wx_n + bx_n + r * (h Wh_n + bh_n))
    h' = (1 - z) * n + z * h

**Training**: sessions are grouped by length into batches; each batch is
cut into chunks of ``chunk`` steps (truncated BPTT, hidden state carried
across chunks). Adam, gradient-norm clipping, early stopping on validation
log loss, all seeded. ``float32``.

At run time the hidden state is advanced one event at a time
(:meth:`GRU.step`), so a prediction costs one small matrix-vector product.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import numpy as np

from lookahead.predict.events import BOS_EVENT, CLASSES

N_IN = BOS_EVENT + 1
V = len(CLASSES)
PARAM_NAMES = ("E", "A", "Wx", "bx", "Wh", "bhn", "Wo", "bo")


def _sigmoid(x: np.ndarray) -> np.ndarray:
    out: np.ndarray = 0.5 * (1.0 + np.tanh(0.5 * x))
    return out


@dataclass
class GRU:
    params: dict[str, np.ndarray]
    temperature: float = 1.0

    @property
    def hidden(self) -> int:
        return int(self.params["Wh"].shape[0])

    @classmethod
    def init(
        cls, n_agents: int, hidden: int = 128, d_event: int = 32, d_agent: int = 8, seed: int = 0
    ) -> GRU:
        rng = np.random.default_rng(seed)
        d_in = d_event + d_agent
        f32 = np.float32

        def u(shape: tuple[int, ...], fan: int) -> np.ndarray:
            k = 1.0 / math.sqrt(fan)
            return rng.uniform(-k, k, size=shape).astype(f32)

        p = {
            "E": (rng.standard_normal((N_IN, d_event)) * 0.1).astype(f32),
            "A": (rng.standard_normal((n_agents, d_agent)) * 0.1).astype(f32),
            "Wx": u((d_in, 3 * hidden), hidden),
            "bx": np.zeros(3 * hidden, f32),
            "Wh": u((hidden, 3 * hidden), hidden),
            "bhn": np.zeros(hidden, f32),
            "Wo": u((hidden, V), hidden),
            "bo": np.zeros(V, f32),
        }
        return cls(p)

    # -- inference --------------------------------------------------------------------

    def zero_state(self) -> np.ndarray:
        return np.zeros(self.hidden, np.float32)

    def step(self, h: np.ndarray, code: int, agent: int) -> np.ndarray:
        p = self.params
        a = min(agent, p["A"].shape[0] - 1)
        x = np.concatenate([p["E"][code], p["A"][a]])
        hn = self.hidden
        gx = x @ p["Wx"] + p["bx"]
        gh = h @ p["Wh"]
        r = _sigmoid(gx[:hn] + gh[:hn])
        z = _sigmoid(gx[hn : 2 * hn] + gh[hn : 2 * hn])
        n = np.tanh(gx[2 * hn :] + r * (gh[2 * hn :] + p["bhn"]))
        out: np.ndarray = (1 - z) * n + z * h
        return out

    def logits(self, h: np.ndarray) -> np.ndarray:
        out: np.ndarray = h @ self.params["Wo"] + self.params["bo"]
        return out

    def dist(self, h: np.ndarray) -> list[float]:
        z = self.logits(h).astype(np.float64) / self.temperature
        z = z - np.max(z)
        e = np.exp(z)
        return [float(v) for v in e / e.sum()]

    # -- batched forward / backward ---------------------------------------------------

    def forward(
        self, x_codes: np.ndarray, agents: np.ndarray, h0: np.ndarray
    ) -> tuple[np.ndarray, list[tuple[np.ndarray, ...]], np.ndarray]:
        """``x_codes`` (B, T) -> logits (B, T, V), per-step cache, last hidden."""
        p = self.params
        hn = self.hidden
        b, t_len = x_codes.shape
        a_emb = p["A"][np.minimum(agents, p["A"].shape[0] - 1)]
        h = h0
        logits = np.empty((b, t_len, V), p["Wo"].dtype)
        cache: list[tuple[np.ndarray, ...]] = []
        for t in range(t_len):
            x = np.concatenate([p["E"][x_codes[:, t]], a_emb], axis=1)
            gx = x @ p["Wx"] + p["bx"]
            gh = h @ p["Wh"]
            ghn = gh[:, 2 * hn :] + p["bhn"]
            r = _sigmoid(gx[:, :hn] + gh[:, :hn])
            z = _sigmoid(gx[:, hn : 2 * hn] + gh[:, hn : 2 * hn])
            n = np.tanh(gx[:, 2 * hn :] + r * ghn)
            h_new = (1 - z) * n + z * h
            logits[:, t] = h_new @ p["Wo"] + p["bo"]
            cache.append((x, h, r, z, n, ghn, h_new))
            h = h_new
        return logits, cache, h

    def backward(
        self,
        x_codes: np.ndarray,
        agents: np.ndarray,
        cache: list[tuple[np.ndarray, ...]],
        dlogits: np.ndarray,
    ) -> dict[str, np.ndarray]:
        p = self.params
        hn = self.hidden
        d_event = p["E"].shape[1]
        g = {k: np.zeros_like(v) for k, v in p.items()}
        b = x_codes.shape[0]
        dt = p["Wo"].dtype
        dh_next = np.zeros((b, hn), dt)
        dx_agent = np.zeros((b, p["A"].shape[1]), dt)
        for t in reversed(range(len(cache))):
            x, h, r, z, n, ghn, h_new = cache[t]
            dl = dlogits[:, t]
            g["Wo"] += h_new.T @ dl
            g["bo"] += dl.sum(axis=0)
            dh = dl @ p["Wo"].T + dh_next
            dn = dh * (1 - z)
            dz = dh * (h - n)
            dh_prev = dh * z
            dan = dn * (1 - n * n)
            dr = dan * ghn
            dar = dr * r * (1 - r)
            daz = dz * z * (1 - z)
            dgx = np.concatenate([dar, daz, dan], axis=1)
            dgh = np.concatenate([dar, daz, dan * r], axis=1)
            g["Wx"] += x.T @ dgx
            g["bx"] += dgx.sum(axis=0)
            g["Wh"] += h.T @ dgh
            g["bhn"] += (dan * r).sum(axis=0)
            dh_prev += dgh @ p["Wh"].T
            dx = dgx @ p["Wx"].T
            np.add.at(g["E"], x_codes[:, t], dx[:, :d_event])
            dx_agent += dx[:, d_event:]
            dh_next = dh_prev
        np.add.at(g["A"], np.minimum(agents, p["A"].shape[0] - 1), dx_agent)
        return g

    def loss_and_grad(
        self,
        x_codes: np.ndarray,
        y: np.ndarray,
        mask: np.ndarray,
        agents: np.ndarray,
        h0: np.ndarray,
        n_norm: float | None = None,
    ) -> tuple[float, dict[str, np.ndarray], np.ndarray]:
        """Summed masked cross-entropy / ``n_norm`` and its gradients."""
        logits, cache, h_last = self.forward(x_codes, agents, h0)
        z = logits - logits.max(axis=2, keepdims=True)
        e = np.exp(z)
        prob = e / e.sum(axis=2, keepdims=True)
        n_norm = float(mask.sum()) if n_norm is None else n_norm
        n_norm = max(n_norm, 1.0)
        bi, ti = np.nonzero(mask)
        loss = float(-np.log(np.maximum(prob[bi, ti, y[bi, ti]], 1e-12)).sum()) / n_norm
        d = prob
        d[bi, ti, y[bi, ti]] -= 1.0
        dt = self.params["Wo"].dtype
        d *= (mask / n_norm)[:, :, None].astype(dt)
        return loss, self.backward(x_codes, agents, cache, d.astype(dt)), h_last


# -- data -------------------------------------------------------------------------------


@dataclass
class Batch:
    x: np.ndarray  # (B, T) input codes, BOS first
    y: np.ndarray  # (B, T) target class of the next event
    mask: np.ndarray  # (B, T) 1 where a target exists
    agents: np.ndarray  # (B,)


def make_batches(sessions: Sequence[tuple[Sequence[int], int]], batch_size: int) -> list[Batch]:
    """Group sessions of similar length (sorted) into padded batches."""
    order = sorted(range(len(sessions)), key=lambda i: (len(sessions[i][0]), i))
    out = []
    for k in range(0, len(order), batch_size):
        idx = [i for i in order[k : k + batch_size] if len(sessions[i][0])]
        if not idx:
            continue
        t_len = max(len(sessions[i][0]) for i in idx)
        x = np.full((len(idx), t_len), BOS_EVENT, np.int64)
        y = np.zeros((len(idx), t_len), np.int64)
        m = np.zeros((len(idx), t_len), np.float32)
        ag = np.zeros(len(idx), np.int64)
        for r, i in enumerate(idx):
            codes, agent = sessions[i]
            c = (
                np.frombuffer(codes, np.uint8).astype(np.int64)
                if isinstance(codes, bytes | bytearray)
                else np.asarray(codes, np.int64)
            )
            x[r, 1 : len(c)] = c[:-1]
            y[r, : len(c)] = c >> 1
            m[r, : len(c)] = 1.0
            ag[r] = agent
        out.append(Batch(x, y, m, ag))
    return out


@dataclass
class Adam:
    lr: float = 3e-3
    b1: float = 0.9
    b2: float = 0.999
    eps: float = 1e-8
    t: int = 0
    m: dict[str, np.ndarray] = field(default_factory=dict)
    v: dict[str, np.ndarray] = field(default_factory=dict)

    def step(self, params: dict[str, np.ndarray], grads: dict[str, np.ndarray]) -> None:
        self.t += 1
        for k, g in grads.items():
            if k not in self.m:
                self.m[k] = np.zeros_like(g)
                self.v[k] = np.zeros_like(g)
            self.m[k] = self.b1 * self.m[k] + (1 - self.b1) * g
            self.v[k] = self.b2 * self.v[k] + (1 - self.b2) * g * g
            mh = self.m[k] / (1 - self.b1**self.t)
            vh = self.v[k] / (1 - self.b2**self.t)
            params[k] -= (self.lr * mh / (np.sqrt(vh) + self.eps)).astype(params[k].dtype)


def evaluate_loss(model: GRU, batches: Sequence[Batch], chunk: int) -> float:
    total = n = 0.0
    for bt in batches:
        h = np.zeros((bt.x.shape[0], model.hidden), np.float32)
        for s in range(0, bt.x.shape[1], chunk):
            sl = slice(s, s + chunk)
            logits, _, h = model.forward(bt.x[:, sl], bt.agents, h)
            z = logits - logits.max(axis=2, keepdims=True)
            lp = z - np.log(np.exp(z).sum(axis=2, keepdims=True))
            m = bt.mask[:, sl]
            bi, ti = np.nonzero(m)
            total += float(-lp[bi, ti, bt.y[:, sl][bi, ti]].sum())
            n += float(m.sum())
    return total / max(n, 1.0)


def fit(
    train: Sequence[tuple[Sequence[int], int]],
    val: Sequence[tuple[Sequence[int], int]],
    n_agents: int,
    hidden: int = 128,
    epochs: int = 8,
    batch_size: int = 128,
    chunk: int = 64,
    lr: float = 3e-3,
    clip: float = 5.0,
    patience: int = 2,
    seed: int = 0,
    log: Callable[[str], None] | None = None,
) -> tuple[GRU, list[dict[str, float]]]:
    """Train with early stopping on validation log loss; returns the best
    model and the per-epoch history."""
    model = GRU.init(n_agents, hidden=hidden, seed=seed)
    opt = Adam(lr=lr)
    tr_b = make_batches(train, batch_size)
    va_b = make_batches(val, batch_size)
    rng = np.random.default_rng(seed)
    best = (math.inf, {k: v.copy() for k, v in model.params.items()})
    history: list[dict[str, float]] = []
    bad = 0
    for ep in range(epochs):
        tr_loss = tr_n = 0.0
        for bi in rng.permutation(len(tr_b)):
            bt = tr_b[bi]
            h = np.zeros((bt.x.shape[0], hidden), np.float32)
            for s in range(0, bt.x.shape[1], chunk):
                sl = slice(s, s + chunk)
                m = bt.mask[:, sl]
                if not m.any():
                    break
                loss, g, h = model.loss_and_grad(bt.x[:, sl], bt.y[:, sl], m, bt.agents, h)
                norm = math.sqrt(sum(float((v * v).sum()) for v in g.values()))
                if norm > clip:
                    for v in g.values():
                        v *= clip / norm
                opt.step(model.params, g)
                tr_loss += loss * float(m.sum())
                tr_n += float(m.sum())
        va = evaluate_loss(model, va_b, chunk)
        history.append({"epoch": ep + 1, "train_nll": tr_loss / max(tr_n, 1), "val_nll": va})
        if log:
            log(f"    GRU epoch {ep + 1}: train {tr_loss / max(tr_n, 1):.4f} val {va:.4f}")
        if va < best[0] - 1e-4:
            best = (va, {k: v.copy() for k, v in model.params.items()})
            bad = 0
        else:
            bad += 1
            if bad >= patience:
                break
    model.params = best[1]
    return model, history
