"""Scheduler for speculative jobs (PRD 9.5).

Real calls are never queued: they run at once (priority 0), and if their
upstream is at its concurrency limit the engine cancels the
lowest-priority speculative job on it. Speculative jobs wait in a priority
queue ordered by ``-EV``, minus an aging bonus per second waited, so that a
low-EV job is not starved. A job starts only when:

* its ``not_before`` time has passed (deferred for racy timestamps);
* its upstream has a free slot (per-upstream semaphore);
* the upstream's token bucket has a token in the speculative reserve.

The reserve is a fraction (default 20%) of the bucket, so speculation
never uses the tokens real calls need.

Pure logic on an injected clock; the asyncio runner (``engine.aio``)
performs the starts and cancellations it decides.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from lookahead.clock import Clock


class TokenBucket:
    """Token bucket; ``take(real=False)`` may only use the speculative reserve."""

    def __init__(
        self, rate_per_s: float, burst: float, clock: Clock, spec_fraction: float = 0.2
    ) -> None:
        self.rate = rate_per_s
        self.burst = burst
        self.clock = clock
        self.spec_fraction = spec_fraction
        self.tokens = burst
        self._t = clock.monotonic()

    def _refill(self) -> None:
        now = self.clock.monotonic()
        self.tokens = min(self.burst, self.tokens + (now - self._t) * self.rate)
        self._t = now

    def available(self, real: bool) -> float:
        self._refill()
        if real:
            return self.tokens
        floor = self.burst * (1.0 - self.spec_fraction)
        return max(0.0, self.tokens - floor)

    def take(self, real: bool) -> bool:
        if self.available(real) >= 1.0:
            self.tokens -= 1.0
            return True
        return False


@dataclass
class Job:
    id: int
    ev: float
    upstream: str = "local"
    not_before: float = 0.0  # monotonic seconds
    queued_at: float = 0.0


@dataclass
class Upstream:
    limit: int = 4
    running_real: int = 0
    running_spec: set[int] = field(default_factory=set)
    bucket: TokenBucket | None = None

    @property
    def full(self) -> bool:
        return self.running_real + len(self.running_spec) >= self.limit


class Scheduler:
    def __init__(self, clock: Clock, aging_per_s: float = 0.01) -> None:
        self.clock = clock
        self.aging = aging_per_s
        self.queue: dict[int, Job] = {}
        self.upstreams: dict[str, Upstream] = {}
        self._running: dict[int, Job] = {}

    def upstream(self, name: str) -> Upstream:
        return self.upstreams.setdefault(name, Upstream())

    def configure(self, name: str, limit: int, bucket: TokenBucket | None = None) -> None:
        u = self.upstream(name)
        u.limit, u.bucket = limit, bucket

    def submit(self, job: Job) -> None:
        job.queued_at = self.clock.monotonic()
        self.queue[job.id] = job

    def drop(self, job_id: int) -> None:
        self.queue.pop(job_id, None)
        j = self._running.pop(job_id, None)
        if j is not None:
            self.upstream(j.upstream).running_spec.discard(job_id)

    def priority(self, job: Job) -> float:
        """Smaller runs first."""
        return -job.ev - self.aging * (self.clock.monotonic() - job.queued_at)

    def next_jobs(self, max_running: int) -> list[Job]:
        """Jobs to start now, best first, within the global and upstream limits."""
        now = self.clock.monotonic()
        out: list[Job] = []
        for job in sorted(self.queue.values(), key=lambda j: (self.priority(j), j.id)):
            if len(self._running) >= max_running:
                break
            if job.not_before > now:
                continue
            u = self.upstream(job.upstream)
            if u.full:
                continue
            if u.bucket is not None and not u.bucket.take(real=False):
                continue
            del self.queue[job.id]
            self._running[job.id] = job
            u.running_spec.add(job.id)
            out.append(job)
        return out

    def finished(self, job_id: int) -> None:
        self.drop(job_id)

    @property
    def running(self) -> int:
        return len(self._running)

    def real_started(self, upstream: str) -> list[int]:
        """A real call starts on ``upstream``: speculative jobs to cancel so it is not slowed."""
        u = self.upstream(upstream)
        u.running_real += 1
        if u.bucket is not None:
            u.bucket.take(real=True)
        cancel: list[int] = []
        while u.running_real + len(u.running_spec) > u.limit and u.running_spec:
            worst = max(u.running_spec, key=lambda i: self.priority(self._running[i]))
            cancel.append(worst)
            self.drop(worst)
        return cancel

    def real_finished(self, upstream: str) -> None:
        u = self.upstream(upstream)
        u.running_real = max(0, u.running_real - 1)
