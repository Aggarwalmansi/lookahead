"""Speculation policy: may this predicted call be speculated? (PRD 7, ADR 0018).

:meth:`Policy.decide` combines a :class:`~lookahead.effects.classify.Classification`
with the mode, the taint label of the arguments, secret paths, the host
allowlist and the resource budgets. It never runs anything; the engine
(day 9) asks it before every speculation and enforces the returned
:class:`~lookahead.effects.lattice.Requirement` at commit.

Rules:

* mode ``off`` -> nothing is speculated. ``shadow`` -> speculate, never
  serve. ``on`` -> speculate and serve.
* ``E0``: allowed unless an argument names or may glob to a secret path.
* ``E1``: allowed in a sandbox copy, except on Windows (PRD 9.7); also
  subject to the secret check.
* ``E2``: allowed only if every argument is untainted and every host the
  tool's package talks to is on ``effects.allow_hosts``.
* ``E3``, ``E4``, ``E5``, ``UNKNOWN``: never.
* Budgets: at most ``max_concurrent`` running speculations, at most
  ``cpu_seconds_per_minute`` of speculative CPU in any 60 s window, and the
  sandbox disk under ``sandbox_disk_bytes``.
"""

from __future__ import annotations

import sys
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass

from lookahead.clock import Clock
from lookahead.effects.classify import Classification
from lookahead.effects.config import Budgets, EffectsConfig, Mode
from lookahead.effects.lattice import RULES, Requirement
from lookahead.effects.taint import TaintTracker, leaves, secret_in
from lookahead.ltf.schema import Effect

__all__ = ["BudgetMeter", "Decision", "Policy"]

WINDOW_S = 60.0


@dataclass(frozen=True, slots=True)
class Decision:
    speculate: bool
    serve: bool  # results may be returned to the agent (mode on)
    effect: Effect
    requirement: Requirement
    reason: str


class BudgetMeter:
    """Resource budgets of PRD 7.4, on an injected clock."""

    def __init__(self, budgets: Budgets, clock: Clock) -> None:
        self.budgets = budgets
        self.clock = clock
        self.running = 0
        self.disk_bytes = 0
        self._cpu: deque[tuple[float, float]] = deque()
        self._cpu_sum = 0.0

    def cpu_last_minute(self) -> float:
        now = self.clock.monotonic()
        while self._cpu and self._cpu[0][0] <= now - WINDOW_S:
            self._cpu_sum -= self._cpu.popleft()[1]
        if not self._cpu:
            self._cpu_sum = 0.0  # no float drift once the window is empty
        return max(0.0, self._cpu_sum)

    def refusal(self, effect: Effect) -> str | None:
        b = self.budgets
        if self.running >= b.max_concurrent:
            return f"{self.running} speculations running (max {b.max_concurrent})"
        if self.cpu_last_minute() >= b.cpu_seconds_per_minute:
            return f"speculative CPU budget used ({b.cpu_seconds_per_minute:g} s/min)"
        if effect is Effect.HERMETIC_COMPUTE and self.disk_bytes >= b.sandbox_disk_bytes:
            return "sandbox disk budget used"
        return None

    def start(self) -> None:
        self.running += 1

    def finish(self, cpu_seconds: float) -> None:
        if self.running <= 0:
            raise RuntimeError("finish() without start()")
        self.running -= 1
        if cpu_seconds > 0:
            self._cpu.append((self.clock.monotonic(), cpu_seconds))
            self._cpu_sum += cpu_seconds

    def set_disk(self, nbytes: int) -> None:
        self.disk_bytes = max(0, nbytes)


class Policy:
    def __init__(
        self,
        config: EffectsConfig | None = None,
        tracker: TaintTracker | None = None,
        meter: BudgetMeter | None = None,
        platform: str = sys.platform,
    ) -> None:
        self.config = config or EffectsConfig()
        self.tracker = tracker or TaintTracker()
        self.meter = meter
        self.platform = platform

    def decide(
        self, c: Classification, args: object = None, sources: Sequence[str] = ()
    ) -> Decision:
        eff = c.effect
        req = RULES[eff].requirement

        def no(reason: str) -> Decision:
            return Decision(False, False, eff, req, reason)

        mode = self.config.mode
        if mode is Mode.OFF:
            return no("mode off")
        if req is Requirement.NEVER:
            return no(f"{eff.value} is never speculated ({c.reason})")
        if eff in (Effect.LOCAL_READ, Effect.HERMETIC_COMPUTE):
            words = list(c.shell.words) if c.shell else [v for _, v in leaves(args)]
            hit = secret_in(words, c.shell.globbed if c.shell else ())
            if hit is not None:
                return no(f"secret path {hit!r}")
            if eff is Effect.HERMETIC_COMPUTE and self.platform.startswith("win"):
                return no("E1 sandbox is not supported on Windows")
        if eff is Effect.NET_READ_TRUSTED:
            if not c.hosts:
                return no("E2 tool with no known host")
            missing = [h for h in c.hosts if h.lower() not in self.config.allow_hosts]
            if missing:
                return no(f"host not allowlisted: {', '.join(missing)}")
            label = self.tracker.label(args, sources)
            if label.tainted:
                where = ", ".join(label.tainted_leaves) or ", ".join(sorted(label.origins))
                return no(f"tainted arguments ({where})")
        if self.meter is not None:
            why = self.meter.refusal(eff)
            if why is not None:
                return no(f"budget: {why}")
        return Decision(True, mode is Mode.ON, eff, req, f"{eff.value} allowed ({c.reason})")
