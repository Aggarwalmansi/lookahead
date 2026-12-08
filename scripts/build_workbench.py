"""Build the workbench task suite and freeze it in ``tasks.lock.json`` (PRD 13.4).

For each repo of ``src/lookahead/bench/workbench/repos.yaml``, this script:
1. resolves the release tag to a commit (``git ls-remote``) and makes a
   shallow clone at that commit;
2. checks the licence file against the declared licence, which must be
   permissive;
3. creates a venv with the package installed editable plus its test
   dependencies, and records ``uv pip freeze``;
4. runs the test suite at the pinned commit, recording the time and any
   failing tests;
5. tries single-token mutations of library code in a seeded random order.
   It keeps the first ``bugs_per_repo`` mutants that compile and make 1 to
   5 tests fail that passed before, at most one per function;
6. writes a problem statement from the first failing test (``--tb=line``),
   with paths relative to the repo.

Network: GitHub (clone) and PyPI (through ``uv``). Approved for day 12; bench only.

Usage::

    uv run python scripts/build_workbench.py [--root data/bench] [--only click,parse]
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from lookahead.bench import mutate
from lookahead.bench.tasks import (
    SEED_ENV,
    clone_at,
    default_lock_path,
    failures,
    git,
    make_venv,
    pytest,
    run,
    tasks_digest,
)

ROOT = Path(__file__).resolve().parents[1]
REPOS_YAML = ROOT / "src" / "lookahead" / "bench" / "workbench" / "repos.yaml"
MAX_TRIALS = 80
MAX_FAILING = 5
PERMISSIVE = {"MIT", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "MPL-2.0", "PSF-2.0", "ISC"}


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def resolve_tag(url: str, tag: str) -> str:
    out = run(
        ["git", "ls-remote", "--tags", url, f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"], ROOT
    ).stdout
    refs = dict(reversed(line.split("\t")) for line in out.splitlines() if line)
    sha = refs.get(f"refs/tags/{tag}^{{}}") or refs.get(f"refs/tags/{tag}")
    if not sha:
        raise SystemExit(f"{url}: tag {tag} not found")
    return sha


def detect_licence(repo: Path) -> tuple[str, str]:
    for name in (
        "LICENSE",
        "LICENSE.txt",
        "LICENSE.rst",
        "LICENSE.md",
        "LICENCE",
        "LICENCE.txt",
        "COPYING",
    ):
        p = repo / name
        if p.is_file():
            text = p.read_text("utf-8", "replace")
            norm = " ".join(text.split())
            if "Permission is hereby granted, free of charge" in norm:
                kind = "MIT"
            elif "Redistribution and use in source and binary forms" in norm:
                kind = (
                    "BSD-3-Clause"
                    # the third (non-endorsement) clause, in either common wording
                    if re.search(r"neither the name|may not be used to endorse", norm, re.I)
                    else "BSD-2-Clause"
                )
            elif "Apache License" in norm and "Version 2.0" in norm:
                kind = "Apache-2.0"
            else:
                kind = "unknown"
            from lookahead.ltf.canonical import sha256_hex

            return kind, f"{name}:{sha256_hex(text)}"
    return "unknown", ""


def rel_paths(text: str, repo: Path) -> str:
    return text.replace(str(repo) + "/", "").replace(str(repo), ".")


def statement(first: str, n: int, tb: str) -> str:
    tb = tb.strip()
    if len(tb) > 400:
        tb = tb[:400] + " ..."
    more = f" ({n} tests fail in total)" if n > 1 else ""
    return (
        "A test in this repository fails" + more + ". For example:\n\n"
        f"    python -m pytest {first}\n\n"
        f"fails with:\n\n    {tb}\n\n"
        "Find and fix the bug in the library's source code. Do not modify the tests."
    )


def tb_line(repo: Path, nodeid: str) -> str:
    _, out = pytest(repo, ["--tb=line", "-x", nodeid], timeout=300)
    for line in out.splitlines():
        if re.match(r"^\S+:\d+: ", line) or line.startswith("E "):
            return rel_paths(line, repo)
    return "the test fails"


def src_files(repo: Path, src: list[str]) -> list[str]:
    out: list[str] = []
    for s in src:
        p = repo / s
        if p.is_file():
            out.append(s)
        elif not p.is_dir():
            raise SystemExit(f"{repo}: source path {s} does not exist")
        else:
            out += sorted(f.relative_to(repo).as_posix() for f in p.rglob("*.py"))
    return out


def build_repo(
    cfg: dict[str, Any], r: dict[str, Any], root: Path
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    name = r["name"]
    commit = resolve_tag(r["url"], str(r["tag"]))
    log(f"[{name}] {r['tag']} = {commit[:12]}")
    cache = root / "repos" / name
    clone_at(r["url"], commit, cache)
    kind, lic_file = detect_licence(cache)
    if kind != r["licence"] or kind not in PERMISSIVE:
        raise SystemExit(f"{name}: licence file says {kind}, repos.yaml says {r['licence']}")
    build = root / "build" / name / "repo"
    shutil.rmtree(build.parent, ignore_errors=True)
    build.parent.mkdir(parents=True)
    run(["git", "clone", "-q", "--no-local", str(cache), str(build)], root)
    git(build, "checkout", "-q", commit)
    make_venv(build, str(cfg["python"]), list(r["test_deps"]))
    freeze_out = run(
        ["uv", "pip", "freeze", "--python", str(build / ".venv" / "bin" / "python")], build
    ).stdout
    pkg = re.compile(rf"^{re.escape(name)}\b|^-e |@ file:", re.I)
    freeze = [x for x in freeze_out.splitlines() if x and not pkg.search(x)]
    t0 = time.monotonic()
    code, out = pytest(build, [r["tests"]])
    base_s = time.monotonic() - t0
    if code is None:
        raise SystemExit(f"{name}: test suite timed out")
    if not re.search(r"\b\d+ passed\b", out):
        raise SystemExit(f"{name}: the test suite did not run:\n{out[-2000:]}")
    base_fail = failures(out)
    log(f"[{name}] baseline {base_s:.1f}s, {len(base_fail)} failing")
    files = src_files(build, r["src"])
    cands: list[tuple[str, mutate.Site]] = []
    for f in files:
        src = (build / f).read_text("utf-8")
        cands += [(f, s) for s in mutate.sites(src)]
    rng_key = f"{name}@{commit}"
    order = mutate.shuffled([s for _, s in cands], int(cfg["seed"]), rng_key)
    by_site = {id(s): f for f, s in cands}
    tasks: list[dict[str, Any]] = []
    used: set[tuple[str, str]] = set()
    for trial, site in enumerate(order[:MAX_TRIALS]):
        if len(tasks) >= int(cfg["bugs_per_repo"]):
            break
        f = by_site[id(site)]
        if (f, site.function) in used:
            continue
        path = build / f
        orig = path.read_text("utf-8")
        try:
            path.write_text(mutate.apply(orig, site), "utf-8")
        except (SyntaxError, ValueError):
            continue
        try:
            code, out = pytest(build, [r["tests"]], timeout=max(120.0, 4 * base_s))
            new = sorted(failures(out) - base_fail)
            ok = code is not None and 1 <= len(new) <= MAX_FAILING
            log(
                f"[{name}] trial {trial}: {f}:{site.line} {site.old}->{site.new} "
                f"{'timeout' if code is None else len(new)} new failures{' KEEP' if ok else ''}"
            )
            if not ok:
                continue
            patch = run(["git", "diff", "--no-color", "--", f], build).stdout
            tb = tb_line(build, new[0])
        finally:
            path.write_text(orig, "utf-8")
        tid = f"{name}-{len(tasks) + 1}"
        used.add((f, site.function))
        tasks.append(
            {
                "id": tid,
                "repo": name,
                "file": f,
                "function": site.function,
                "line": site.line,
                "old": site.old,
                "new": site.new,
                "patch": patch,
                "failing_tests": new,
                "problem_statement": statement(new[0], len(new), tb),
            }
        )
    if len(tasks) < int(cfg["bugs_per_repo"]):
        raise SystemExit(f"{name}: only {len(tasks)} mutants after {MAX_TRIALS} trials")
    # The seeded commit each task's patch produces (fixed author and date).
    for t in tasks:
        git(build, "checkout", "-q", commit)
        (build.parent / "p.patch").write_text(t["patch"])
        git(build, "apply", str(build.parent / "p.patch"))
        git(build, "add", "-A", "--", t["file"])
        git(build, "commit", "-q", "--no-verify", "-m", f"seeded bug {t['id']}", env=SEED_ENV)
        t["seeded_commit"] = git(build, "rev-parse", "HEAD")
        git(build, "checkout", "-q", commit)
    pin = {
        "name": name,
        "url": r["url"],
        "tag": str(r["tag"]),
        "commit": commit,
        "licence": kind,
        "licence_file": lic_file,
        "src": r["src"],
        "tests": r["tests"],
        "freeze": freeze,
        "baseline_failing": sorted(base_fail),
        "baseline_s": round(base_s, 2),
        "mutation_sites": len(cands),
    }
    return pin, tasks


def write_manifest(repos: list[dict[str, Any]], data_dir: Path) -> None:
    """CLAUDE.md rule 4: every dataset's licence goes in ``data/MANIFEST.json``."""
    from lookahead.ingest.hf_download import update_manifest

    for r in repos:
        update_manifest(
            data_dir / "MANIFEST.json",
            f"workbench/{r['name']}",
            {
                "url": r["url"],
                "tag": r["tag"],
                "revision": r["commit"],
                "licence": r["licence"],
                "licence_source": f"licence file at the pinned commit ({r['licence_file']})",
                "local_dir": f"data/bench/repos/{r['name']}",
                "use": "workbench benchmark tasks (PRD 13.4)",
            },
        )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=ROOT / "data" / "bench")
    ap.add_argument("--only", default="")
    ap.add_argument("--out", type=Path, default=default_lock_path())
    args = ap.parse_args()
    cfg = yaml.safe_load(REPOS_YAML.read_text())
    only = {x for x in args.only.split(",") if x}
    old: dict[str, Any] = json.loads(args.out.read_text()) if args.out.exists() else {}
    repos = {p["name"]: p for p in old.get("repos", [])}
    tasks = {t["id"]: t for t in old.get("tasks", [])}
    order = [r["name"] for r in cfg["repos"]]

    def write() -> None:
        repo_list = [repos[n] for n in order if n in repos]
        task_list = sorted(tasks.values(), key=lambda t: (order.index(t["repo"]), t["id"]))
        lock = {
            "version": 1,
            "created": datetime.now(UTC).strftime("%Y-%m-%d"),
            "seed": cfg["seed"],
            "python": cfg["python"],
            "bugs_per_repo": cfg["bugs_per_repo"],
            "repos": repo_list,
            "tasks": task_list,
            "tasks_sha256": tasks_digest(task_list),
        }
        args.out.write_text(json.dumps(lock, indent=1, sort_keys=False) + "\n")
        log(f"wrote {args.out}: {len(repo_list)} repos, {len(task_list)} tasks")
        write_manifest(repo_list, args.root.parent)

    for r in cfg["repos"]:
        if only and r["name"] not in only:
            continue
        pin, ts = build_repo(cfg, r, args.root)
        repos[r["name"]] = pin
        tasks = {k: v for k, v in tasks.items() if v["repo"] != r["name"]}
        tasks.update({t["id"]: t for t in ts})
        write()  # after every repo, so a later failure keeps the earlier ones


if __name__ == "__main__":
    main()
