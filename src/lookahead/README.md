# `lookahead` package

Sub-packages each have their own README. Top-level modules:

| Module | Purpose | Public API | Invariants |
| --- | --- | --- | --- |
| `clock.py` | All time (ADR 0001) | `Clock` protocol, `MonotonicClock`, `VirtualClock` | `monotonic()` never decreases; `VirtualClock` moves only on `advance`/`set` |
| `log.py` | Structured JSON logs to stderr | `configure()`, `get_logger(name)` | Library code logs, never prints |
