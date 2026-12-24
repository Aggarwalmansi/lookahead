"""Coherence: read-sets, version stamps and the commit snoop (PRD 7.3, ADR 0004).

A speculative result may be served for a real call only if every part of its
read-set is unchanged since the speculation **started**. Read-set parts:

* ``files``: per path ``(kind, mtime_ns, size, inode, generation)``;
* ``dirs``: the directory's stamp plus a hash of its listing;
* ``trees``: a digest of the stamps of every path under a root
  (in-place snapshot for searches and git reads), plus the subtree's
  watcher generation;
* ``content``: the content Merkle root of a tree (E1 sandboxes): exactly
  the bytes that were copied.

**Racy timestamps.** File systems store mtimes at a coarse granularity G.
A file modified within G of the moment it is stamped can be modified
again without its stamp changing. As in git's "racy clean" rule, a
stat-based stamp is trusted only if every stamped mtime is older than the
stamping time by at least G (:func:`racy_until`). The engine defers a
speculation until then. Content stamps are not affected.

**Watcher lag.** Generations come from the file watcher and only make
squashes earlier. Correctness never depends on them, because the commit
check always re-stats the whole read-set (the "snoop").
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Set
from dataclasses import dataclass, field

from lookahead.engine.fsview import FileSystemView, Stat, excluded
from lookahead.engine.merkle import MerkleTree

#: Paths never included in tree snapshots: git's object store is
#: content-addressed, so new or repacked objects never change what a
#: read command prints unless a ref changes, and refs are covered.
DEFAULT_EXCLUDE: frozenset[str] = frozenset({".git/objects"})


#: Names an E1 sandbox may lack at any depth: caches that tests do not read
#: (``effects.shell`` refuses the pytest flags that do, such as ``--lf``).
HARMLESS: frozenset[str] = frozenset(
    {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".coverage", ".DS_Store"}
)


def first_uncopied(fs: FileSystemView, copied: Set[str], top_skip: Set[str]) -> str | None:
    """First path of the repo that is not in ``copied``; ``None`` if the copy is complete.

    A test could need such a path, for instance a git-ignored file, a nested
    ``node_modules``, a submodule or an empty directory (reported with a
    trailing ``/``). Skipped: :data:`HARMLESS` names, and ``top_skip`` names at
    the top level only (``.git`` and the dependency directories a sandbox links).
    """

    def rec(d: str) -> str | None:
        names = fs.listdir(d)
        if names is None:
            return f"{d}/"
        kept = [n for n in names if n not in HARMLESS and not (d == "" and n in top_skip)]
        if not kept and d:
            return f"{d}/"
        for n in kept:
            path = f"{d}/{n}" if d else n
            if path in copied:
                continue
            st = fs.stat(path)
            if st is None:
                continue  # just deleted
            found = rec(path) if st.kind == "d" else path
            if found is not None:
                return found
        return None

    return rec("")


def _h(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def link_digest(mtime_ns: int, size: int, inode: int) -> str:
    """Content-index leaf of a symlink: its own ``lstat`` (re-pointing it changes this)."""
    return _h(f"link\0{mtime_ns}\0{size}\0{inode}".encode())


def _stat_line(path: str, st: Stat | None) -> str:
    if st is None:
        return f"{path}\0-"
    return f"{path}\0{st.kind}\0{st.mtime_ns}\0{st.size}\0{st.inode}"


@dataclass(frozen=True)
class ReadSpec:
    """What a call reads. Paths are relative to the engine's repo root."""

    files: tuple[str, ...] = ()
    dirs: tuple[str, ...] = ()
    trees: tuple[str, ...] = ()
    content: str | None = None  # root of an E1 content snapshot
    exclude: frozenset[str] = DEFAULT_EXCLUDE

    def touches(self, path: str) -> bool:
        """Could a write to ``path`` change what this read-set saw?"""
        if path in self.files:
            return True
        parent = path.rsplit("/", 1)[0] if "/" in path else ""
        if parent in self.dirs or path in self.dirs:
            return True
        for root in (*self.trees, *([self.content] if self.content is not None else [])):
            if root == "" or path == root or path.startswith(root + "/"):
                return True
        return False

    @property
    def empty(self) -> bool:
        return not (self.files or self.dirs or self.trees or self.content is not None)


class Generations:
    """Watcher event counters (PRD 7.3 ``generation``).

    ``bump(path)`` counts an event on ``path`` and on every ancestor's
    subtree; structural events (create, delete, move) also count against the
    parent's listing.
    """

    def __init__(self) -> None:
        self.path: defaultdict[str, int] = defaultdict(int)
        self.listing: defaultdict[str, int] = defaultdict(int)
        self.subtree: defaultdict[str, int] = defaultdict(int)
        self.events = 0

    def bump(self, path: str, structural: bool = False) -> None:
        path = path.strip("/")
        self.events += 1
        self.path[path] += 1
        parent = path.rsplit("/", 1)[0] if "/" in path else ""
        if structural:
            self.listing[parent] += 1
        p = path
        while True:
            self.subtree[p] += 1
            if p == "":
                break
            p = p.rsplit("/", 1)[0] if "/" in p else ""


@dataclass(frozen=True)
class Stamp:
    """The recorded version of a read-set at one moment."""

    parts: tuple[tuple[str, str, str], ...]  # (kind, path, value)
    max_mtime_ns: int
    taken_ns: int

    def diff(self, other: Stamp) -> str | None:
        """First part that differs, as ``"kind:path"``; ``None`` if equal."""
        a = {(k, p): v for k, p, v in self.parts}
        b = {(k, p): v for k, p, v in other.parts}
        for key in sorted(a.keys() | b.keys()):
            if a.get(key) != b.get(key):
                return f"{key[0]}:{key[1]}"
        return None


class ContentIndex:
    """Content Merkle root of a tree, with a stat cache (E1 snapshots).

    A file is re-read and re-hashed unless its stat is unchanged *and* it was
    already old (older than G) when it was last hashed; this is the racy-git
    rule, so the cache never hides a change.
    """

    def __init__(
        self,
        fs: FileSystemView,
        root: str,
        exclude: frozenset[str],
        granularity_ns: int,
        lister: Callable[[], Iterable[str]] | None = None,
    ) -> None:
        self.fs = fs
        self.lister = lister
        self.root = root
        self.exclude = exclude
        self.g = granularity_ns
        self.tree = MerkleTree()
        self._cache: dict[str, tuple[Stat, str, int]] = {}
        self.hashed_bytes = 0

    def refresh(self, on_read: object = None) -> str:
        """Fresh content root. ``on_read(path, data)`` sees every re-read file.

        If the repo has a path the index does not cover, the result is marked, so
        it equals no sandbox's root and no E1 result is served (ADR 0034).
        """
        seen: set[str] = set()
        paths = (
            (p for p in self.lister() if not any(
                excluded(q, self.exclude) for q in _prefixes(p)))
            if self.lister is not None
            else self.fs.walk(self.root, self.exclude)
        )  # fmt: skip
        for path in paths:
            st = self.fs.stat(path)
            if st is None or st.kind not in "fl":
                continue
            seen.add(path)
            if st.kind == "l":
                self._cache.pop(path, None)
                self.tree.set(path, link_digest(st.mtime_ns, st.size, st.inode))
                continue
            c = self._cache.get(path)
            if c is not None and c[0] == st and st.mtime_ns + self.g <= c[2]:
                continue
            t = self.fs.now_ns()
            data = self.fs.read_bytes(path)
            if data is None:
                continue
            digest = _h(data)
            self.hashed_bytes += len(data)
            self._cache[path] = (st, digest, t)
            self.tree.set(path, digest)
            if callable(on_read):
                on_read(path, data)
        for gone in [p for p in self.tree.leaves() if p not in seen]:
            self._cache.pop(gone, None)
            self.tree.remove(gone)
        missing = first_uncopied(self.fs, seen, self.exclude) if self.root == "" else None
        return self.tree.root() + (f"\0uncopied:{missing}" if missing is not None else "")


def _prefixes(path: str) -> Iterator[str]:
    parts = path.split("/")
    for i in range(1, len(parts) + 1):
        yield "/".join(parts[:i])


class Snooper:
    """Takes and checks stamps against one file system."""

    def __init__(
        self,
        fs: FileSystemView,
        gens: Generations | None = None,
        granularity_ns: int = 50_000_000,
        content_exclude: frozenset[str] = frozenset(),
        content_lister: Callable[[], Iterable[str]] | None = None,
    ) -> None:
        self.fs = fs
        self.content_lister = content_lister
        self.gens = gens or Generations()
        self.g = granularity_ns
        self.content_exclude = content_exclude
        self._content: dict[str, ContentIndex] = {}

    def content_index(self, root: str) -> ContentIndex:
        idx = self._content.get(root)
        if idx is None:
            idx = ContentIndex(self.fs, root, self.content_exclude, self.g, self.content_lister)
            self._content[root] = idx
        return idx

    def stamp(self, spec: ReadSpec, content_root: str | None = None) -> Stamp:
        """Stamp ``spec`` now. ``content_root`` (if given) is the content
        Merkle root of the bytes actually copied to a sandbox."""
        t = self.fs.now_ns()
        parts: list[tuple[str, str, str]] = []
        mx = 0

        def note(st: Stat | None) -> None:
            nonlocal mx
            if st is not None:
                mx = max(mx, st.mtime_ns)

        for f in sorted(set(spec.files)):
            st = self.fs.stat(f)
            note(st)
            parts.append(("f", f, f"{_stat_line(f, st)}\0{self.gens.path[f]}"))
        for d in sorted(set(spec.dirs)):
            st = self.fs.stat(d)
            note(st)
            names = self.fs.listdir(d)
            listing = _h("\n".join(names).encode()) if names is not None else "-"
            parts.append(("d", d, f"{_stat_line(d, st)}\0{listing}\0{self.gens.listing[d]}"))
        for root in sorted(set(spec.trees)):
            lines = [_stat_line(root, self.fs.stat(root))]
            for p in self.fs.walk(root, spec.exclude):
                st = self.fs.stat(p)
                note(st)
                lines.append(_stat_line(p, st))
            parts.append(
                ("t", root, f"{_h(chr(10).join(lines).encode())}\0{self.gens.subtree[root]}")
            )
        if spec.content is not None:
            root = content_root if content_root is not None else self.content_root(spec.content)
            parts.append(("c", spec.content, root))
        return Stamp(tuple(parts), mx, t)

    def content_root(self, root: str) -> str:
        return self.content_index(root).refresh()

    def racy_until(self, stamp: Stamp) -> int | None:
        """``None`` if the stamp is trustworthy now; otherwise the fs time
        after which a fresh stamp of the same paths would be."""
        stat_based = any(k in "fdt" for k, _, _ in stamp.parts)
        if stat_based and stamp.max_mtime_ns + self.g > stamp.taken_ns:
            return stamp.max_mtime_ns + self.g
        return None

    def check(self, spec: ReadSpec, recorded: Stamp) -> str | None:
        """The commit snoop: ``None`` if valid, else the first changed part."""
        return recorded.diff(self.stamp(spec))


def union(specs: Iterable[ReadSpec]) -> ReadSpec:
    specs = list(specs)
    return ReadSpec(
        files=tuple(sorted({f for s in specs for f in s.files})),
        dirs=tuple(sorted({d for s in specs for d in s.dirs})),
        trees=tuple(sorted({t for s in specs for t in s.trees})),
    )


@dataclass
class FenceResult:
    squashed: list[str] = field(default_factory=list)
