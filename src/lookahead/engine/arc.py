"""Byte-bounded result caches: ARC (default), LRU and LFU (PRD 9.6, ADR 0007).

Committed E0 results are kept here, keyed by ``args_key``; the engine
validates every hit with the same coherence snoop as the SRB. All three
share one interface (``get``, ``put``, ``discard``, ``clear``, ``nbytes``),
so the ablation in Section 17 can swap them.

ARC follows Megiddo and Modha (FAST 2003), with sizes in bytes. There are
two resident lists, T1 (seen once) and T2 (seen at least twice), and two
ghost lists, B1 and B2, which hold keys only. The adaptive target ``p``
for T1 grows on a B1 ghost hit and shrinks on a B2 ghost hit. Each ghost
list is capped at ``capacity`` bytes of (remembered) size.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Generic, Protocol, TypeVar

V = TypeVar("V")


class ResultCache(Protocol[V]):
    capacity: int

    def get(self, key: str) -> V | None: ...
    def put(self, key: str, value: V, nbytes: int) -> None: ...
    def discard(self, key: str) -> None: ...
    def clear(self) -> None: ...
    @property
    def nbytes(self) -> int: ...


class LRUCache(Generic[V]):
    def __init__(self, capacity: int = 128 * 1024**2) -> None:
        self.capacity = capacity
        self._d: OrderedDict[str, tuple[V, int]] = OrderedDict()
        self._bytes = 0

    def get(self, key: str) -> V | None:
        if key not in self._d:
            return None
        self._d.move_to_end(key)
        return self._d[key][0]

    def put(self, key: str, value: V, nbytes: int) -> None:
        self.discard(key)
        if nbytes > self.capacity:
            return
        self._d[key] = (value, nbytes)
        self._bytes += nbytes
        while self._bytes > self.capacity:
            _, (_, n) = self._d.popitem(last=False)
            self._bytes -= n

    def discard(self, key: str) -> None:
        if key in self._d:
            self._bytes -= self._d.pop(key)[1]

    def clear(self) -> None:
        self._d.clear()
        self._bytes = 0

    @property
    def nbytes(self) -> int:
        return self._bytes


class LFUCache(Generic[V]):
    """Least frequently used; ties broken by least recently used."""

    def __init__(self, capacity: int = 128 * 1024**2) -> None:
        self.capacity = capacity
        self._d: dict[str, tuple[V, int]] = {}
        self._freq: dict[str, int] = {}
        self._tick: dict[str, int] = {}
        self._t = 0
        self._bytes = 0

    def _touch(self, key: str) -> None:
        self._t += 1
        self._freq[key] = self._freq.get(key, 0) + 1
        self._tick[key] = self._t

    def get(self, key: str) -> V | None:
        if key not in self._d:
            return None
        self._touch(key)
        return self._d[key][0]

    def put(self, key: str, value: V, nbytes: int) -> None:
        self.discard(key)
        if nbytes > self.capacity:
            return
        while self._bytes + nbytes > self.capacity and self._d:
            victim = min(self._d, key=lambda k: (self._freq[k], self._tick[k]))
            self.discard(victim)
        self._d[key] = (value, nbytes)
        self._bytes += nbytes
        self._touch(key)

    def discard(self, key: str) -> None:
        if key in self._d:
            self._bytes -= self._d.pop(key)[1]
            self._freq.pop(key, None)
            self._tick.pop(key, None)

    def clear(self) -> None:
        self._d.clear()
        self._freq.clear()
        self._tick.clear()
        self._bytes = 0

    @property
    def nbytes(self) -> int:
        return self._bytes


class ARCCache(Generic[V]):
    def __init__(self, capacity: int = 128 * 1024**2) -> None:
        self.capacity = capacity
        self.p = 0.0
        self.t1: OrderedDict[str, tuple[V, int]] = OrderedDict()
        self.t2: OrderedDict[str, tuple[V, int]] = OrderedDict()
        self.b1: OrderedDict[str, int] = OrderedDict()
        self.b2: OrderedDict[str, int] = OrderedDict()
        self._n = {"t1": 0, "t2": 0, "b1": 0, "b2": 0}  # bytes per list

    @property
    def nbytes(self) -> int:
        return self._n["t1"] + self._n["t2"]

    def _pop_t(self, name: str, key: str | None = None) -> tuple[str, tuple[V, int]]:
        d = self.t1 if name == "t1" else self.t2
        if key is None:
            k, v = d.popitem(last=False)
        else:
            k, v = key, d.pop(key)
        self._n[name] -= v[1]
        return k, v

    def _push_t(self, name: str, key: str, v: tuple[V, int]) -> None:
        (self.t1 if name == "t1" else self.t2)[key] = v
        self._n[name] += v[1]

    def _push_b(self, name: str, key: str, n: int) -> None:
        d = self.b1 if name == "b1" else self.b2
        if key in d:
            self._n[name] -= d.pop(key)
        d[key] = n
        self._n[name] += n
        while self._n[name] > self.capacity and d:
            _, m = d.popitem(last=False)
            self._n[name] -= m

    def _pop_b(self, name: str, key: str) -> None:
        d = self.b1 if name == "b1" else self.b2
        self._n[name] -= d.pop(key)

    def get(self, key: str) -> V | None:
        if key in self.t1:
            _, v = self._pop_t("t1", key)
            self._push_t("t2", key, v)
            return v[0]
        if key in self.t2:
            self.t2.move_to_end(key)
            return self.t2[key][0]
        return None

    def _replace(self, in_b2: bool, need: int) -> None:
        while self.nbytes + need > self.capacity and (self.t1 or self.t2):
            t1b = self._n["t1"]
            if self.t1 and (t1b > self.p or (in_b2 and t1b >= self.p) or not self.t2):
                k, (_, n) = self._pop_t("t1")
                self._push_b("b1", k, n)
            else:
                k, (_, n) = self._pop_t("t2")
                self._push_b("b2", k, n)

    def put(self, key: str, value: V, nbytes: int) -> None:
        if nbytes > self.capacity:
            self.discard(key)
            return
        if key in self.t1 or key in self.t2:
            self.discard(key)
            self._replace(False, nbytes)
            self._push_t("t2", key, (value, nbytes))
            return
        if key in self.b1:
            b1, b2 = self._n["b1"], self._n["b2"]
            self.p = min(float(self.capacity), self.p + max(nbytes, nbytes * b2 / max(b1, 1)))
            self._pop_b("b1", key)
            self._replace(False, nbytes)
            self._push_t("t2", key, (value, nbytes))
            return
        if key in self.b2:
            b1, b2 = self._n["b1"], self._n["b2"]
            self.p = max(0.0, self.p - max(nbytes, nbytes * b1 / max(b2, 1)))
            self._pop_b("b2", key)
            self._replace(True, nbytes)
            self._push_t("t2", key, (value, nbytes))
            return
        self._replace(False, nbytes)
        self._push_t("t1", key, (value, nbytes))

    def discard(self, key: str) -> None:
        if key in self.t1:
            self._pop_t("t1", key)
        if key in self.t2:
            self._pop_t("t2", key)

    def clear(self) -> None:
        for d in (self.t1, self.t2, self.b1, self.b2):
            d.clear()
        self._n = dict.fromkeys(self._n, 0)
        self.p = 0.0


CACHES = {"arc": ARCCache, "lru": LRUCache, "lfu": LFUCache}
