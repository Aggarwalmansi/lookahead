"""Warm sandbox copy of the repo for E1 speculation (PRD 9.7, ADR 0004).

One sandbox per session, refreshed incrementally by :meth:`Sandbox.sync`.

* **What is copied.** Every file under the repo except ``exclude`` (by
  default ``.git`` and ``__pycache__``) and ``link_dirs``. The link dirs
  (by default ``.venv``, ``venv``, ``node_modules``) are symlinked, not
  copied, and are covered by a stat snapshot in the read-set
  (``engine.readsets``).
* **Which files are re-copied.** A file is copied again when its repo stat
  changed, when its sandbox copy was changed by an earlier run, or when
  either was too recent to trust by stat (the racy-git rule: such a file
  is re-hashed). Files the repo no longer has, and files a run created,
  are removed.
* **Incomplete copies.** If the repo has a path the copy would lack
  (git-ignored files, nested ``node_modules``, submodules, empty
  directories), ``sync`` copies nothing and names it in ``uncopied``; the
  runner then drops the speculation (ADR 0034).
* **The content root.** ``sync`` returns the content Merkle root of the
  bytes it actually wrote, with the same leaves as
  ``coherence.ContentIndex``. A result is served only if the repo's
  content root at commit equals it.

Runs (:meth:`Sandbox.run`) use the same interpreter and environment,
plus:
- ``PYTHONDONTWRITEBYTECODE=1``, because coarse source mtimes would make
  ``.pyc`` caches racy;
- ``UV_NO_SYNC=1``, so ``uv run`` never installs into the linked venv;
- ``PYTHONPATH``, pointed at the sandbox for editable installs whose
  ``.pth`` names repo paths.

They run under ``nice +10`` with CPU-time and open-file limits, in their
own process group. A timeout sends SIGTERM, then SIGKILL after 2 s. Output
paths are rewritten from the sandbox to the repo.

Linux and macOS only; E1 is disabled on Windows by the policy.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from lookahead.effects.shell import SPECULATIVE_ENV, cwd_is_plain
from lookahead.engine.coherence import first_uncopied, link_digest
from lookahead.engine.fsview import OsFileSystem, excluded
from lookahead.engine.merkle import MerkleTree

DEFAULT_EXCLUDE: frozenset[str] = frozenset({".git", "__pycache__"})
DEFAULT_LINKS: tuple[str, ...] = (".venv", "venv", "node_modules")


def content_exclude(
    exclude: frozenset[str] = DEFAULT_EXCLUDE, links: tuple[str, ...] = DEFAULT_LINKS
) -> frozenset[str]:
    """What the repo's content index must skip to match the sandbox's leaves."""
    return exclude | frozenset(links)


@dataclass
class _Copy:
    repo_stat: tuple[int, int, int]  # mtime_ns, size, inode
    repo_read_ns: int
    digest: str
    box_stat: tuple[int, int, int]
    box_verified_ns: int


@dataclass(frozen=True)
class SyncResult:
    content_root: str
    copied: int
    removed: int
    verified: int
    seconds: float
    #: A repo path the copy lacks (``coherence.first_uncopied``). Nothing was
    #: copied and the sandbox must not be used (ADR 0034).
    uncopied: str | None = None


@dataclass(frozen=True)
class RunResult:
    output: str
    exit_code: int | None  # None: killed by timeout
    wall_s: float
    cpu_s: float


def git_lister(repo: Path) -> Callable[[], list[str]] | None:
    """Tracked plus untracked-but-unignored files (``git ls-files``), as PRD 9.7
    asks; ``None`` if ``repo`` is not a git work tree."""
    repo = Path(repo).resolve()

    def run() -> list[str]:
        r = subprocess.run(
            ["git", "ls-files", "-z", "-co", "--exclude-standard"],
            cwd=repo,
            capture_output=True,
            env={**os.environ, **SPECULATIVE_ENV},
            check=True,
        )
        return sorted({p for p in r.stdout.decode("utf-8", "surrogateescape").split("\0") if p})

    try:
        run()
    except (OSError, subprocess.CalledProcessError):
        return None
    return run


def git_ignored_dirs(repo: Path) -> Callable[[], frozenset[str]] | None:
    """Untracked directories git ignores (``git ls-files -oi --directory``).

    Their contents cannot change what ``rg`` or ``git status/diff/log`` print,
    so tree stamps skip them (ADR 0004)."""
    repo = Path(repo).resolve()

    def run() -> frozenset[str]:
        r = subprocess.run(
            ["git", "ls-files", "-z", "-oi", "--exclude-standard", "--directory"],
            cwd=repo, capture_output=True, env={**os.environ, **SPECULATIVE_ENV}, check=True,
        )  # fmt: skip
        out = r.stdout.decode("utf-8", "surrogateescape").split("\0")
        return frozenset(p.rstrip("/") for p in out if p.endswith("/"))

    try:
        run()
    except (OSError, subprocess.CalledProcessError):
        return None
    return run


def link_stamp_dirs(repo: Path, links: tuple[str, ...] = DEFAULT_LINKS) -> tuple[str, ...]:
    """Directories whose listings stand in for a linked dir's contents in E1 stamps.

    Installing, removing or upgrading a package changes one of these
    listings (``site-packages`` or ``bin`` of a venv, the top of
    ``node_modules`` and its ``@scope`` dirs). Hand edits inside an installed
    package are not detected; ADR 0004 records this.
    """
    repo = Path(repo).resolve()
    out: list[str] = []
    for name in links:
        d = repo / name
        if not d.is_dir():
            continue
        out.append(name)
        for sub in ("bin", "Scripts", "lib"):
            if (d / sub).is_dir():
                out.append(f"{name}/{sub}")
        for sp in sorted(d.glob("lib/python*/site-packages")):
            out.append(sp.relative_to(repo).as_posix())
        for scope in sorted(d.glob("@*")):
            if scope.is_dir():
                out.append(scope.relative_to(repo).as_posix())
    return tuple(out)


def _st(p: Path) -> tuple[int, int, int] | None:
    try:
        s = os.lstat(p)
    except OSError:
        return None
    return (s.st_mtime_ns, s.st_size, s.st_ino)


@dataclass
class Sandbox:
    repo: Path
    base: Path | None = None
    exclude: frozenset[str] = DEFAULT_EXCLUDE
    link_dirs: tuple[str, ...] = DEFAULT_LINKS
    granularity_ns: int = 50_000_000
    lister: Callable[[], list[str]] | None = None
    root: Path = field(init=False)
    _copies: dict[str, _Copy] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        self.repo = Path(self.repo).resolve()
        if sys.platform.startswith("win"):
            raise OSError("E1 sandboxes are not supported on Windows")
        # Absolute, or editable-install paths and output rewriting break
        # under a relative base (CORRECTIONS 59).
        base = None if self.base is None else Path(self.base).resolve()
        self.root = Path(tempfile.mkdtemp(prefix="lookahead-sbx-", dir=base))

    def close(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    # -- sync -------------------------------------------------------------------

    def _repo_files(self) -> tuple[list[str], list[str]]:
        """(regular files, symlinks), repo-relative, as the content index sees them."""
        skip = content_exclude(self.exclude, self.link_dirs)
        out: list[str] = []
        links: list[str] = []
        if self.lister is not None:
            for r in self.lister():
                parts = r.split("/")
                if any(excluded("/".join(parts[: i + 1]), skip) for i in range(len(parts))):
                    continue
                p = self.repo / r
                if p.is_symlink():
                    links.append(r)
                elif p.is_file():
                    out.append(r)
            return out, links
        for dirpath, dirnames, filenames in os.walk(self.repo):
            rel_dir = Path(dirpath).relative_to(self.repo).as_posix()
            rel_dir = "" if rel_dir == "." else rel_dir
            keep = []
            for d in sorted(dirnames):
                r = f"{rel_dir}/{d}" if rel_dir else d
                if excluded(r, skip):
                    continue
                if os.path.islink(os.path.join(dirpath, d)):
                    links.append(r)
                    continue
                keep.append(d)
            dirnames[:] = keep
            for f in sorted(filenames):
                r = f"{rel_dir}/{f}" if rel_dir else f
                if excluded(r, skip):
                    continue
                full = os.path.join(dirpath, f)
                if os.path.islink(full):
                    links.append(r)
                elif os.path.isfile(full):  # reading a FIFO would block forever
                    out.append(r)
        return out, links

    def _racy(self, mtime_ns: int, at_ns: int) -> bool:
        return mtime_ns + self.granularity_ns > at_ns

    def sync(self) -> SyncResult:
        t0 = time.monotonic()
        copied = removed = verified = 0
        files, links = self._repo_files()
        want = set(files) | set(links)
        fs = OsFileSystem(self.repo)
        skip = content_exclude(self.exclude, self.link_dirs)
        uncopied = first_uncopied(fs, want, skip) or next(
            (f for f in files if not os.access(self.repo / f, os.R_OK) and fs.stat(f)), None
        )
        if uncopied is not None:
            return SyncResult("", 0, 0, 0, time.monotonic() - t0, uncopied)
        tree = MerkleTree()
        for rel in links:
            src, dst = self.repo / rel, self.root / rel
            s = os.lstat(src)
            target = os.readlink(src)
            if not (dst.is_symlink() and os.readlink(dst) == target):
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.is_symlink() or dst.is_file():
                    dst.unlink()
                elif dst.is_dir():
                    shutil.rmtree(dst)
                dst.symlink_to(target)
                copied += 1
            tree.set(rel, link_digest(s.st_mtime_ns, s.st_size, s.st_ino))
        for rel in files:
            src, dst = self.repo / rel, self.root / rel
            rs, bs = _st(src), _st(dst)
            c = self._copies.get(rel)
            fresh = (
                c is not None
                and rs is not None
                and rs == c.repo_stat
                and not self._racy(rs[0], c.repo_read_ns)
                and bs == c.box_stat
            )
            if fresh and c is not None and self._racy(c.box_stat[0], c.box_verified_ns):
                # Our own copy is too recent to trust by stat: re-hash it once.
                data = dst.read_bytes()
                if hashlib.sha256(data).hexdigest() == c.digest:
                    c.box_verified_ns = time.time_ns()
                    verified += 1
                else:
                    fresh = False
            if not fresh:
                if rs is None:
                    continue
                read_ns = time.time_ns()
                try:
                    data = src.read_bytes()
                except OSError:
                    continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.is_symlink() or dst.is_dir():
                    if dst.is_dir() and not dst.is_symlink():
                        shutil.rmtree(dst)
                    else:
                        dst.unlink()
                dst.write_bytes(data)
                with contextlib.suppress(OSError):
                    os.chmod(dst, os.stat(src).st_mode & 0o7777)
                st2 = _st(dst)
                assert st2 is not None
                c = _Copy(rs, read_ns, hashlib.sha256(data).hexdigest(), st2, time.time_ns())
                self._copies[rel] = c
                copied += 1
            assert c is not None
            tree.set(rel, c.digest)
        # Remove what the repo no longer has and what runs created.
        link_names = set(self.link_dirs)
        for dirpath, dirnames, filenames in os.walk(self.root, topdown=True):
            rel_dir = Path(dirpath).relative_to(self.root).as_posix()
            rel_dir = "" if rel_dir == "." else rel_dir
            for d in list(dirnames):
                r = f"{rel_dir}/{d}" if rel_dir else d
                if (
                    os.path.islink(os.path.join(dirpath, d))
                    and r not in want
                    and not (rel_dir == "" and d in link_names)
                ):
                    os.unlink(os.path.join(dirpath, d))
                    removed += 1
            dirnames[:] = [
                d
                for d in dirnames
                if not (rel_dir == "" and d in link_names)
                and not os.path.islink(os.path.join(dirpath, d))
            ]
            for f in filenames:
                r = f"{rel_dir}/{f}" if rel_dir else f
                if r not in want:
                    (Path(dirpath) / f).unlink(missing_ok=True)
                    self._copies.pop(r, None)
                    removed += 1
        for gone in [r for r in self._copies if r not in want]:
            del self._copies[gone]
        for name in self.link_dirs:
            src, dst = self.repo / name, self.root / name
            if src.exists() and not dst.is_symlink():
                if dst.exists():
                    shutil.rmtree(dst)
                dst.symlink_to(src, target_is_directory=True)
            elif not src.exists() and dst.is_symlink():
                dst.unlink()
        return SyncResult(tree.root(), copied, removed, verified, time.monotonic() - t0)

    # -- run --------------------------------------------------------------------

    def editable_paths(self) -> list[str]:
        """Sandbox equivalents of repo paths named in linked venvs' ``.pth`` files."""
        out: list[str] = []
        for name in self.link_dirs:
            venv = self.repo / name
            for pth in sorted(venv.glob("lib/python*/site-packages/*.pth")):
                try:
                    lines = pth.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    continue
                for line in lines:
                    line = line.strip()
                    if not line or line.startswith(("#", "import")):
                        continue
                    p = Path(line)
                    if p.is_absolute() and p.is_relative_to(self.repo):
                        out.append(str(self.root / p.relative_to(self.repo)))
        return out

    def env(self, base: Mapping[str, str] | None = None) -> dict[str, str]:
        env = dict(base if base is not None else os.environ)
        env.update(SPECULATIVE_ENV)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["UV_NO_SYNC"] = "1"
        extra = self.editable_paths()
        if extra:
            old = env.get("PYTHONPATH")
            env["PYTHONPATH"] = os.pathsep.join(extra + ([old] if old else []))
        if "VIRTUAL_ENV" in env:
            venv = Path(env["VIRTUAL_ENV"])
            if venv.is_relative_to(self.repo):
                env["VIRTUAL_ENV"] = str(self.root / venv.relative_to(self.repo))
        return env

    def rewrite(self, text: str) -> str:
        """Sandbox paths in output -> repo paths.

        Absolute sandbox paths become repo paths. A path printed relative to
        the sandbox that climbs into the real repo (a symlinked ``.venv``
        resolves there, and pytest prints it relative to its root) loses the
        climb: from inside the repo it is the same path without it.
        """
        text = text.replace(str(self.root), str(self.repo))
        climb = os.path.relpath(self.repo, self.root) + os.sep
        return text.replace(climb, "")

    def _kind(self, path: str) -> str | None:
        p = self.root / path
        return None if p.is_symlink() else "d" if p.is_dir() else "f" if p.exists() else None

    def allows_cwd(self, cwd: str) -> bool:
        """``cd cwd`` stays in the sandbox (checked after :meth:`sync`, so it cannot race)."""
        return cwd_is_plain(cwd, self._kind)

    def run(
        self,
        command: str,
        timeout_s: float = 600.0,
        cpu_limit_s: int = 900,
        env: Mapping[str, str] | None = None,
    ) -> RunResult:
        def limits() -> None:  # runs in the child before exec
            import resource

            os.nice(10)
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit_s, cpu_limit_s))
            soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
            cap = 4096 if hard == resource.RLIM_INFINITY else min(4096, hard)
            resource.setrlimit(resource.RLIMIT_NOFILE, (min(soft, cap), cap))

        t0 = time.monotonic()
        before = os.times()
        proc = subprocess.Popen(
            ["/bin/sh", "-c", command],
            cwd=self.root,
            env=self.env(env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            preexec_fn=limits,
            start_new_session=True,
        )
        try:
            out, _ = proc.communicate(timeout=timeout_s)
            code: int | None = proc.returncode
        except subprocess.TimeoutExpired:
            kill_group(proc)
            out, _ = proc.communicate()
            code = None
        after = os.times()
        cpu = (after.children_user - before.children_user) + (
            after.children_system - before.children_system
        )
        text = out.decode("utf-8", errors="replace")
        return RunResult(self.rewrite(text), code, time.monotonic() - t0, cpu)


def kill_group(proc: subprocess.Popen[bytes], grace_s: float = 2.0) -> None:
    """SIGTERM the process group, then SIGKILL after ``grace_s``."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    try:
        proc.wait(timeout=grace_s)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
