"""File-system view: the only way the engine looks at files (ADR 0001, 0004).

The engine never calls ``os`` directly. Production uses :class:`OsFileSystem`;
tests and the simulator use :class:`MemoryFileSystem`, whose timestamps come
from a :class:`~lookahead.clock.VirtualClock` rounded down to a configurable
granularity, so that "same timestamp tick" races can be generated on purpose.

Paths are POSIX strings. :class:`MemoryFileSystem` paths are relative to its
root (``"src/a.py"``); :class:`OsFileSystem` accepts absolute paths or paths
relative to its root.
"""

from __future__ import annotations

import os
import stat as stat_mod
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from lookahead.clock import Clock


@dataclass(frozen=True, slots=True)
class Stat:
    """What a version stamp needs from ``stat``: PRD 7.3 ``(mtime_ns, size, inode)``."""

    kind: str  # "f" file, "d" directory, "l" symlink, "o" other
    mtime_ns: int
    size: int
    inode: int


class FileSystemView(Protocol):
    def now_ns(self) -> int:
        """Current time on the file system's clock (what new mtimes are based on)."""
        ...

    def stat(self, path: str) -> Stat | None:
        """``lstat`` of ``path``; ``None`` if it does not exist."""
        ...

    def listdir(self, path: str) -> list[str] | None:
        """Sorted entry names; ``None`` if not a directory."""
        ...

    def read_bytes(self, path: str) -> bytes | None: ...

    def walk(self, path: str, exclude: frozenset[str] = frozenset()) -> Iterator[str]:
        """Every path under ``path`` (files and directories, not ``path`` itself),
        in sorted order, skipping :func:`excluded` paths and everything below them."""
        ...


def excluded(rel: str, exclude: frozenset[str]) -> bool:
    """``exclude`` holds relative paths (``.git/objects``: that path only) and
    bare names (``__pycache__``: that name at any depth)."""
    if not exclude:
        return False
    if rel in exclude:
        return True
    return rel.rsplit("/", 1)[-1] in exclude and "/" not in rel.rsplit("/", 1)[-1]


def _kind(mode: int) -> str:
    if stat_mod.S_ISREG(mode):
        return "f"
    if stat_mod.S_ISDIR(mode):
        return "d"
    if stat_mod.S_ISLNK(mode):
        return "l"
    return "o"


class OsFileSystem:
    """The real file system under ``root``."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()

    def _p(self, path: str) -> Path:
        p = Path(path)
        return p if p.is_absolute() else self.root / p

    def now_ns(self) -> int:
        import time

        return time.time_ns()

    def stat(self, path: str) -> Stat | None:
        try:
            st = os.lstat(self._p(path))
        except OSError:
            return None
        return Stat(_kind(st.st_mode), st.st_mtime_ns, st.st_size, st.st_ino)

    def listdir(self, path: str) -> list[str] | None:
        try:
            return sorted(os.listdir(self._p(path)))
        except OSError:
            return None

    def read_bytes(self, path: str) -> bytes | None:
        try:
            return self._p(path).read_bytes()
        except OSError:
            return None

    def walk(self, path: str, exclude: frozenset[str] = frozenset()) -> Iterator[str]:
        base = self._p(path)
        rel_root = base.relative_to(self.root) if base.is_relative_to(self.root) else None

        def rec(d: Path) -> Iterator[str]:
            try:
                names = sorted(os.listdir(d))
            except OSError:
                return
            for n in names:
                p = d / n
                rel = p.relative_to(self.root).as_posix() if rel_root is not None else p.as_posix()
                if excluded(rel, exclude):
                    continue
                yield rel
                if p.is_dir() and not p.is_symlink():
                    yield from rec(p)

        yield from rec(base)


@dataclass
class _Node:
    kind: str
    data: bytes
    mtime_ns: int
    inode: int


class MemoryFileSystem:
    """In-memory file system for tests and the simulator.

    ``granularity_ns`` models coarse file timestamps: an mtime is the clock
    rounded down to a multiple of it (Linux ext4 uses a jiffy-granular clock;
    HFS+ uses one second).
    """

    def __init__(self, clock: Clock, granularity_ns: int = 10_000_000) -> None:
        self.clock = clock
        self.granularity_ns = granularity_ns
        self._nodes: dict[str, _Node] = {"": _Node("d", b"", 0, 1)}
        self._next_inode = 2

    # -- time ---------------------------------------------------------------

    def now_ns(self) -> int:
        return round(self.clock.wall() * 1e9)

    def _mtime(self) -> int:
        n = self.now_ns()
        return n - n % self.granularity_ns

    # -- mutation (by agents, users, tests) ----------------------------------

    @staticmethod
    def _parent(path: str) -> str:
        return path.rsplit("/", 1)[0] if "/" in path else ""

    def _touch_parent(self, path: str) -> None:
        parent = self._parent(path)
        if parent not in self._nodes:
            self.mkdir(parent)
        self._nodes[parent].mtime_ns = self._mtime()

    def mkdir(self, path: str) -> None:
        if path in self._nodes:
            return
        self._touch_parent(path)
        self._nodes[path] = _Node("d", b"", self._mtime(), self._next_inode)
        self._next_inode += 1

    def write(self, path: str, data: bytes | str) -> None:
        b = data.encode() if isinstance(data, str) else data
        node = self._nodes.get(path)
        if node is not None and node.kind != "f":
            raise IsADirectoryError(path)
        if node is None:
            self._touch_parent(path)
            self._nodes[path] = _Node("f", b, self._mtime(), self._next_inode)
            self._next_inode += 1
        else:
            node.data = b
            node.mtime_ns = self._mtime()

    def delete(self, path: str) -> None:
        if path not in self._nodes or path == "":
            return
        for p in [p for p in self._nodes if p == path or p.startswith(path + "/")]:
            del self._nodes[p]
        self._nodes[self._parent(path)].mtime_ns = self._mtime()

    def files(self) -> dict[str, bytes]:
        return {p: n.data for p, n in self._nodes.items() if n.kind == "f"}

    # -- FileSystemView ------------------------------------------------------

    def stat(self, path: str) -> Stat | None:
        n = self._nodes.get(path.strip("/"))
        if n is None:
            return None
        return Stat(n.kind, n.mtime_ns, len(n.data), n.inode)

    def listdir(self, path: str) -> list[str] | None:
        path = path.strip("/")
        n = self._nodes.get(path)
        if n is None or n.kind != "d":
            return None
        prefix = path + "/" if path else ""
        return sorted(
            p[len(prefix) :]
            for p in self._nodes
            if p and p.startswith(prefix) and "/" not in p[len(prefix) :]
        )

    def read_bytes(self, path: str) -> bytes | None:
        n = self._nodes.get(path.strip("/"))
        return n.data if n is not None and n.kind == "f" else None

    def walk(self, path: str, exclude: frozenset[str] = frozenset()) -> Iterator[str]:
        path = path.strip("/")
        prefix = path + "/" if path else ""
        skip: list[str] = []
        for p in sorted(self._nodes):
            if not p or not p.startswith(prefix):
                continue
            if any(p.startswith(s + "/") for s in skip):
                continue
            if excluded(p, exclude):
                skip.append(p)
                continue
            yield p
