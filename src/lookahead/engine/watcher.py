"""File watcher: generation counters and early squashes (PRD 7.3).

Wraps ``watchdog``: every event under the repo becomes
``engine.on_fs_event(path, structural)``, delivered through ``deliver``. The
asyncio runner passes ``loop.call_soon_threadsafe``. Events under
``.git/objects`` are ignored, as tree stamps ignore them.

Watcher lag is harmless: the commit snoop re-stats every read-set
(``engine.coherence``). The watcher only lets the engine squash stale
results sooner.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

IGNORE_PREFIXES = (".git/objects/",)


class _Handler(FileSystemEventHandler):
    def __init__(self, root: Path, emit: Callable[[str, bool], None]) -> None:
        self.root = root
        self.emit = emit

    def _rel(self, p: str | bytes) -> str | None:
        s = p.decode() if isinstance(p, bytes) else p
        try:
            r = Path(s).resolve().relative_to(self.root).as_posix()
        except (ValueError, OSError):
            return None
        r = "" if r == "." else r
        if r.startswith(IGNORE_PREFIXES):
            return None
        return r

    def on_any_event(self, event: FileSystemEvent) -> None:
        if event.event_type in ("opened", "closed", "closed_no_write"):
            return
        structural = event.event_type in ("created", "deleted", "moved")
        for p in (event.src_path, getattr(event, "dest_path", "") or ""):
            if p:
                r = self._rel(p)
                if r is not None:
                    self.emit(r, structural)


class Watcher:
    def __init__(
        self,
        root: str | Path,
        on_event: Callable[[str, bool], None],
        deliver: Callable[..., Any] | None = None,
    ) -> None:
        self.root = Path(root).resolve()
        self._deliver = deliver
        self._on_event = on_event
        self._observer: Any = None
        self.events = 0

    def _emit(self, rel: str, structural: bool) -> None:
        self.events += 1
        if self._deliver is not None:
            self._deliver(self._on_event, rel, structural)
        else:
            self._on_event(rel, structural)

    def start(self) -> None:
        obs = Observer()
        obs.schedule(_Handler(self.root, self._emit), str(self.root), recursive=True)
        obs.daemon = True
        obs.start()
        self._observer = obs

    def stop(self) -> None:
        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout=5)
            self._observer = None
