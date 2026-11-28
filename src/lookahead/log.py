"""Structured JSON logging via structlog. Library code never prints."""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog

_configured = False


def configure(level: int = logging.INFO, json: bool = True, force: bool = False) -> None:
    """Configure structlog once. Safe to call repeatedly; ``force`` reconfigures
    (e.g. a CLI command lowering verbosity after modules configured defaults)."""
    global _configured
    if _configured and not force:
        return
    processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
    ]
    processors.append(
        structlog.processors.JSONRenderer() if json else structlog.dev.ConsoleRenderer()
    )
    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=_stderr_logger,
        cache_logger_on_first_use=False,
    )
    _configured = True


def _stderr_logger(*_args: Any) -> structlog.PrintLogger:
    # Resolve sys.stderr at call time so a replaced/closed stream is never kept.
    return structlog.PrintLogger(file=sys.stderr)


def get_logger(name: str) -> Any:
    """Return a bound structlog logger for ``name`` (JSON to stderr by default)."""
    configure()
    return structlog.get_logger(name)
