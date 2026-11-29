"""Incremental Merkle tree over a file tree (PRD 7.3, ADR 0004).

Leaves are ``path -> digest`` (the digest of whatever the caller chose: file
content for E1 sandboxes, a stat tuple for in-place snapshots). Each
directory's hash covers its sorted ``(name, child hash)`` pairs, so changing
one leaf rehashes only its ancestors: an update is O(depth), not O(files).
"""

from __future__ import annotations

import hashlib

EMPTY = hashlib.sha256(b"dir:").hexdigest()


def _h(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class MerkleTree:
    def __init__(self) -> None:
        self._leaves: dict[str, str] = {}
        self._children: dict[str, set[str]] = {"": set()}
        self._dir_hash: dict[str, str] = {"": EMPTY}
        self._dirty: set[str] = set()

    @staticmethod
    def _parent(path: str) -> str:
        return path.rsplit("/", 1)[0] if "/" in path else ""

    def __len__(self) -> int:
        return len(self._leaves)

    def __contains__(self, path: object) -> bool:
        return path in self._leaves

    def leaf(self, path: str) -> str | None:
        return self._leaves.get(path)

    def leaves(self) -> dict[str, str]:
        return dict(self._leaves)

    def set(self, path: str, digest: str) -> None:
        if not path or path in self._children:
            raise ValueError(f"not a leaf path: {path!r}")
        if self._leaves.get(path) == digest:
            return
        self._leaves[path] = digest
        child, parent = path, self._parent(path)
        while True:
            self._children.setdefault(parent, set()).add(child)
            self._dirty.add(parent)
            if parent == "":
                break
            child, parent = parent, self._parent(parent)

    def remove(self, path: str) -> None:
        if path not in self._leaves:
            return
        del self._leaves[path]
        child, parent = path, self._parent(path)
        while True:
            kids = self._children[parent]
            kids.discard(child)
            self._dirty.add(parent)
            if kids or parent == "":
                break
            del self._children[parent]
            self._dir_hash.pop(parent, None)
            self._dirty.discard(parent)
            child, parent = parent, self._parent(parent)
        # Ancestors above the first non-empty directory are dirty too.
        while parent != "":
            parent = self._parent(parent)
            self._dirty.add(parent)

    def _node_hash(self, path: str) -> str:
        if path in self._leaves:
            return "f" + self._leaves[path]
        return "d" + self._dir_hash[path]

    def root(self) -> str:
        # Rehash dirty directories deepest first.
        for d in sorted(self._dirty, key=lambda p: (-p.count("/") if p else 1, p)):
            if d not in self._children:
                continue
            parts = []
            for c in sorted(self._children[d]):
                name = c.rsplit("/", 1)[-1]
                parts.append(f"{name}\0{self._node_hash(c)}")
            self._dir_hash[d] = _h(("dir:" + "\n".join(parts)).encode())
        self._dirty.clear()
        return self._dir_hash[""]
