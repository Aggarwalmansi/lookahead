"""Well-known locations, overridable by environment for tests."""

from __future__ import annotations

import os
from pathlib import Path


def lookahead_home() -> Path:
    """``$LOOKAHEAD_HOME`` or ``~/.lookahead``: traces, models, hook spool."""
    env = os.environ.get("LOOKAHEAD_HOME")
    return Path(env).expanduser() if env else Path.home() / ".lookahead"


def claude_home() -> Path:
    """``$CLAUDE_CONFIG_DIR`` or ``~/.claude``."""
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env).expanduser() if env else Path.home() / ".claude"


def spool_dir() -> Path:
    return lookahead_home() / "spool"
