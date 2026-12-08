"""Workbench tasks: load the lock, prepare a workspace, reset it, judge it (PRD 13.4).

Each task is a pinned repo plus a seeded bug. The bug is a patch stored in
``tasks.lock.json`` and committed with a fixed author and date, so every
preparation gives the same ``seeded`` commit. Layout under the bench root
(``data/bench`` by default, which git ignores):

- ``repos/<repo>``: a shallow clone at the pinned commit (network: GitHub);
- ``work/<task>/repo``: the task workspace, with its own ``.venv``
  (network: PyPI, through ``uv``). It is the only entry of
  ``work/<task>``, so ``ls -la`` output does not depend on the bench's
  other files.

``reset`` restores the seeded commit exactly (``git reset --hard`` and
``git clean -fdx``, keeping ``.venv``) before every run.

``evaluate`` first restores the test files, so an agent cannot pass by
editing tests. The task is resolved when every seeded failing test passes
and no test fails that passed at the pinned commit.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from lookahead.ltf.canonical import dumps_canonical, sha256_hex

SEED_ENV = {
    "GIT_AUTHOR_NAME": "lookahead-bench",
    "GIT_AUTHOR_EMAIL": "bench@lookahead.invalid",
    "GIT_COMMITTER_NAME": "lookahead-bench",
    "GIT_COMMITTER_EMAIL": "bench@lookahead.invalid",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00+00:00",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00+00:00",
}
TEST_ENV = {"PYTHONDONTWRITEBYTECODE": "1", "PYTEST_ADDOPTS": "-p no:cacheprovider"}
_RESULT_RE = re.compile(r"^(FAILED|ERROR) (\S+)", re.M)


@dataclass(frozen=True)
class RepoPin:
    name: str
    url: str
    tag: str
    commit: str
    licence: str
    src: tuple[str, ...]
    tests: str
    freeze: tuple[str, ...]  # pinned test requirements (uv pip freeze, minus the package)
    baseline_failing: tuple[str, ...] = ()
    baseline_s: float | None = None


@dataclass(frozen=True)
class Task:
    id: str
    repo: RepoPin
    file: str
    function: str
    line: int
    old: str
    new: str
    patch: str
    failing_tests: tuple[str, ...]
    problem_statement: str
    seeded_commit: str | None = None


@dataclass
class Lock:
    meta: dict[str, Any]
    repos: dict[str, RepoPin]
    tasks: list[Task] = field(default_factory=list)

    def task(self, task_id: str) -> Task:
        for t in self.tasks:
            if t.id == task_id:
                return t
        raise KeyError(task_id)


def default_lock_path() -> Path:
    return Path(str(resources.files("lookahead.bench").joinpath("tasks.lock.json")))


def tasks_digest(tasks: Sequence[Any]) -> str:
    return sha256_hex(dumps_canonical(list(tasks)))


def load_lock(path: Path | None = None) -> Lock:
    data = json.loads((path or default_lock_path()).read_text("utf-8"))
    if data.get("tasks_sha256") != tasks_digest(data["tasks"]):
        raise ValueError("tasks.lock.json: tasks_sha256 does not match the tasks")
    repos = {}
    for r in data["repos"]:
        repos[r["name"]] = RepoPin(
            r["name"],
            r["url"],
            r["tag"],
            r["commit"],
            r["licence"],
            tuple(r["src"]),
            r["tests"],
            tuple(r["freeze"]),
            tuple(r.get("baseline_failing", ())),
            r.get("baseline_s"),
        )
    tasks = [
        Task(
            t["id"],
            repos[t["repo"]],
            t["file"],
            t["function"],
            t["line"],
            t["old"],
            t["new"],
            t["patch"],
            tuple(t["failing_tests"]),
            t["problem_statement"],
            t.get("seeded_commit"),
        )
        for t in data["tasks"]
    ]
    meta = {k: v for k, v in data.items() if k not in ("repos", "tasks")}
    return Lock(meta, repos, tasks)


# -- processes ---------------------------------------------------------------------


def run(
    cmd: Sequence[str],
    cwd: Path,
    env: Mapping[str, str] | None = None,
    timeout: float | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    full = {**os.environ, **(env or {})}
    return subprocess.run(
        list(cmd),
        cwd=cwd,
        env=full,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=check,
        stdin=subprocess.DEVNULL,
    )


def git(repo: Path, *args: str, env: Mapping[str, str] | None = None) -> str:
    return run(["git", *args], repo, env=env).stdout.strip()


def clone_at(url: str, commit: str, dest: Path) -> None:
    """A shallow clone of ``url`` at ``commit`` (network)."""
    if (dest / ".git").is_dir() and git(dest, "rev-parse", "HEAD") == commit:
        return
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    git(dest, "init", "-q")
    git(dest, "remote", "add", "origin", url)
    git(dest, "fetch", "-q", "--depth", "1", "origin", commit)
    git(dest, "checkout", "-q", "FETCH_HEAD")


def make_venv(repo: Path, python: str, requirements: Sequence[str]) -> Path:
    """``repo/.venv`` with the repo installed editable plus ``requirements`` (network)."""
    venv = repo / ".venv"
    if not (venv / "bin" / "python").exists():
        run(["uv", "venv", "-q", "--python", python, str(venv)], repo)
    py = str(venv / "bin" / "python")
    run(["uv", "pip", "install", "-q", "--python", py, "-e", ".", *requirements], repo)
    exclude = repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    text = exclude.read_text() if exclude.exists() else ""
    if ".venv/" not in text.splitlines():
        exclude.write_text(text + ("" if text.endswith("\n") or not text else "\n") + ".venv/\n")
    return venv


def pytest(repo: Path, args: Sequence[str], timeout: float = 600.0) -> tuple[int | None, str]:
    py = repo / ".venv" / "bin" / "python"
    try:
        r = run(
            [str(py), "-m", "pytest", "-q", "-rfE", *args],
            repo,
            env=TEST_ENV,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, ""
    return r.returncode, r.stdout + r.stderr


def failures(output: str) -> set[str]:
    return {m.group(2) for m in _RESULT_RE.finditer(output)}


# -- workspaces --------------------------------------------------------------------


def workspace(root: Path, task: Task) -> Path:
    return root / "work" / task.id / "repo"


def seed_commit(ws: Path, task: Task) -> str:
    patch = ws.parent / "seed.patch"
    patch.write_text(task.patch)
    try:
        git(ws, "apply", "--whitespace=nowarn", str(patch))
    finally:
        patch.unlink()
    git(ws, "add", "-A", "--", task.file)
    git(ws, "commit", "-q", "--no-verify", "-m", f"seeded bug {task.id}", env=SEED_ENV)
    return git(ws, "rev-parse", "HEAD")


def prepare(root: Path, task: Task, python: str = "3.11") -> Path:
    """Create (or reuse) the task workspace at its seeded commit."""
    root = root.resolve()
    ws = workspace(root, task)
    if (ws / ".git").is_dir() and (ws / ".venv" / "bin" / "python").exists():
        head = git(ws, "rev-parse", "HEAD")
        if task.seeded_commit is None or head == task.seeded_commit:
            reset(ws)
            return ws
    cache = root / "repos" / task.repo.name
    clone_at(task.repo.url, task.repo.commit, cache)
    shutil.rmtree(ws.parent, ignore_errors=True)
    ws.parent.mkdir(parents=True)
    run(["git", "clone", "-q", "--no-local", str(cache), str(ws)], root)
    git(ws, "checkout", "-q", task.repo.commit)
    sha = seed_commit(ws, task)
    if task.seeded_commit is not None and sha != task.seeded_commit:
        raise RuntimeError(f"{task.id}: seeded commit {sha} != locked {task.seeded_commit}")
    make_venv(ws, python, task.repo.freeze)
    return ws


def reset(ws: Path) -> None:
    git(ws, "reset", "-q", "--hard", "HEAD")
    git(ws, "clean", "-qfdx", "-e", ".venv")


def evaluate(ws: Path, task: Task) -> dict[str, Any]:
    """Run the tests on the agent's final state (tests restored first)."""
    git(ws, "checkout", "-q", "HEAD", "--", task.repo.tests)
    code, out = pytest(ws, [task.repo.tests])
    failed = failures(out)
    new = sorted(failed - set(task.repo.baseline_failing))
    still = sorted(set(task.failing_tests) & failed)
    return {
        "resolved": code is not None and not new and not still,
        "still_failing": still,
        "new_failures": [f for f in new if f not in task.failing_tests],
        "timeout": code is None,
    }


def changed_files(ws: Path) -> list[str]:
    out = git(ws, "status", "--porcelain")
    return sorted(line[3:] for line in out.splitlines() if line)
