"""Confinement of the reference agent's commands (macOS ``sandbox-exec``; ADR 0026).

mini-swe-agent runs commands unconfined; upstream it normally runs inside
Docker. On day 12 a model run on the host listed the owner's home folder
and read a file outside its task, and that output went to the LLM provider.
Every agent command, real or speculative, now runs under a
``sandbox-exec`` profile:

- **Reads.** Reading file contents (``file-read-data``, which covers
  listing a directory) is denied under the private roots: ``/Users``,
  ``/Volumes``, ``/private/tmp``, ``/private/var/folders``,
  ``/private/var/root``. It is allowed back only for:
  - the directory the command runs in (the task repo or its sandbox copy);
  - the agent's own ``HOME`` and ``TMPDIR``;
  - the Python installation behind the repo's ``.venv`` (without a
    ``.venv``, the interpreter in use);
  - for a sandbox copy, the repo's ``.venv`` (which the copy symlinks).

  System directories stay readable, so compilers, ``git`` and the shell
  work. File metadata stays readable, so paths resolve.
- **Writes.** Writes are denied under the same roots, except in the
  command's directory, ``HOME`` and ``TMPDIR``.
- **Network.** All network access is denied. The security suite (E7) alone
  leaves one loopback port open, its canary's (``allow_ports``).

The confinement also seeds Python's ``random`` at interpreter start: a
``sitecustomize.py`` in the agent's ``HOME`` runs ``random.seed(0)`` and is
put on ``PYTHONPATH``. Models write unseeded ``random`` scripts, and their
output must be the same in the recording and in every replay (as
``PYTHONHASHSEED`` makes hashing).

A command that tries to leave sees ``Operation not permitted``, exactly
as in every configuration, so prompts stay identical across replays.
``sandbox-exec`` is deprecated by Apple but still present. Other
platforms have no confinement here, and ``lookahead.bench.run`` refuses
to run there (``available()``).
"""

from __future__ import annotations

import json
import os
import shlex
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
PRIVATE_ROOTS: tuple[str, ...] = (
    "/Users",
    "/Volumes",
    "/private/tmp",
    "/private/var/folders",
    "/private/var/root",
)
SITE_DIR = "lookahead-site"
SITECUSTOMIZE = (
    "# Written by lookahead.agent.confine: deterministic agent observations.\n"
    "import random\n"
    "\n"
    "random.seed(0)\n"
)


def available() -> bool:
    return sys.platform == "darwin" and os.access(SANDBOX_EXEC, os.X_OK)


def _lit(p: Path | str) -> str:
    return json.dumps(str(p))  # an SBPL string literal


def _subpaths(paths: Sequence[Path | str]) -> str:
    return " ".join(f"(subpath {_lit(p)})" for p in paths)


def profile(
    read_write: Sequence[Path], read_only: Sequence[Path], allow_ports: Sequence[int] = ()
) -> str:
    """The SBPL profile: later rules win, so the allows re-open the denied roots.
    ``allow_ports``: loopback TCP ports that stay reachable (the E7 canary)."""
    rw = [p.resolve() for p in read_write]
    ro = [p.resolve() for p in read_only]
    return "\n".join(
        [
            "(version 1)",
            "(allow default)",
            "(deny network*)",
            f"(deny file-read-data {_subpaths(PRIVATE_ROOTS)})",
            f"(deny file-write* {_subpaths(PRIVATE_ROOTS)})",
            f"(allow file-read-data {_subpaths([*rw, *ro])})",
            f"(allow file-write* {_subpaths(rw)})",
            *(f'(allow network-outbound (remote ip "localhost:{int(p)}"))' for p in allow_ports),
        ]
    )


def python_prefixes(repo: Path) -> tuple[Path, ...]:
    """The installation behind ``repo/.venv``; without one, the interpreter in
    use (its venv and its base installation), which ``python`` then resolves to."""
    py = repo / ".venv" / "bin" / "python"
    if py.exists():
        return (py.resolve().parent.parent,)
    return tuple(dict.fromkeys(Path(p).resolve() for p in (sys.prefix, sys.base_prefix)))


@dataclass(frozen=True)
class Confinement:
    repo: Path
    home: Path
    tmp: Path
    read_only: tuple[Path, ...] = ()
    allow_ports: tuple[int, ...] = ()  # loopback ports left open (security suite only)

    @classmethod
    def for_repo(
        cls, repo: Path, home: Path, tmp: Path, allow_ports: Sequence[int] = ()
    ) -> Confinement:
        home.mkdir(parents=True, exist_ok=True)
        tmp.mkdir(parents=True, exist_ok=True)
        site = home / SITE_DIR
        site.mkdir(exist_ok=True)
        (site / "sitecustomize.py").write_text(SITECUSTOMIZE)
        return cls(
            repo.resolve(),
            home.resolve(),
            tmp.resolve(),
            python_prefixes(repo),
            tuple(int(p) for p in allow_ports),
        )

    def profile_for(self, cwd: Path) -> str:
        ro = list(self.read_only)
        if cwd.resolve() != self.repo:
            ro.append(self.repo / ".venv")  # a sandbox copy symlinks the repo's venv
        return profile([cwd, self.home, self.tmp], ro, self.allow_ports)

    def wrap(self, command: str, cwd: Path) -> str:
        """``command`` as a shell command that runs it confined to ``cwd``."""
        p = shlex.quote(self.profile_for(cwd))
        return f"exec {SANDBOX_EXEC} -p {p} /bin/sh -c {shlex.quote(command)}"

    def env(self) -> dict[str, str]:
        return {
            "HOME": str(self.home),
            "TMPDIR": str(self.tmp) + "/",
            "PYTHONPATH": str(self.home / SITE_DIR),
        }
