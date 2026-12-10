"""Reproduce every number in the docs and paper from a clean checkout (PRD 16.4).

    make reproduce                                   # public data only
    make reproduce OWN_LTF=/path/claude_code.ltf.jsonl  # plus the owner's sessions

Stages, in order (each one a script that already exists; this file only
orders them, pins their inputs and records what ran):

    download  -> ingest -> study -> predict -> transfer -> effects -> sim
              -> security (macOS only) -> hw (needs iverilog) -> report

* ``download`` reads the dataset ids, revisions, sample sizes and seeds from
  the committed ``docs/data/MANIFEST.json``, so a later dataset commit cannot
  change the sample.
* ``own`` (only with ``--own-ltf``) copies a frozen LTF of the owner's Claude
  Code sessions into ``data/ltf/claude_code.ltf.jsonl`` and checks its sha256
  against the one the committed study records. It never reads ``~/.claude``:
  a live re-ingest would pick up newer sessions and change the splits.
* ``report`` runs ``scripts/reproduce_report.py``, which writes
  ``data/results/REPRODUCE_REPORT.md`` and ``data/results/numbers.json``.

Each stage's output goes to ``data/results/reproduce/<stage>.log``; the run
record (git commit, machine, inputs, per-stage time and exit status) goes to
``data/results/reproduce/run.json``. The run stops at the first failed stage.
Stages whose tools are missing (``sandbox-exec``, ``iverilog``) are recorded
as skipped with the reason, never silently dropped.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable

STAGES = [
    "download",
    "own",
    "ingest",
    "study",
    "predict",
    "transfer",
    "effects",
    "sim",
    "security",
    "hw",
    "report",
]


@dataclass
class Stage:
    name: str
    cmds: list[list[str]] = field(default_factory=list)
    skip: str | None = None  # reason, when the stage cannot run here


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def git(*args: str) -> str:
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=False)
    return r.stdout.strip()


def committed_own_sha() -> str | None:
    p = ROOT / "docs" / "study" / "study.json"
    if not p.is_file():
        return None
    prov = json.loads(p.read_text()).get("provenance", {})
    sha = prov.get("claude_code_ltf_sha256")
    return str(sha) if sha else None


def plan(args: argparse.Namespace) -> list[Stage]:
    data = args.data_dir
    manifest = json.loads((ROOT / "docs" / "data" / "MANIFEST.json").read_text())["datasets"]
    stages: dict[str, Stage] = {}

    dl = Stage("download")
    for name, entry in manifest.items():
        dl.cmds.append(
            [
                PY,
                "scripts/download_datasets.py",
                "--dataset",
                name,
                "--sample",
                str(entry["sample_size"]),
                "--seed",
                str(entry["seed"]),
                "--revision",
                entry["revision"],
                "--data-dir",
                str(data),
            ]
        )
    stages["download"] = dl

    own = Stage("own")
    if args.own_ltf is None:
        own.skip = "no --own-ltf given: public datasets only"
    stages["own"] = own  # copied in run_stage, not a subprocess

    ingest = [PY, "scripts/ingest_datasets.py", "--data-dir", str(data), "--seed", str(args.seed)]
    if args.own_ltf is not None:
        ingest += ["--extra-ltf", str(data / "ltf" / "claude_code.ltf.jsonl")]
    stages["ingest"] = Stage("ingest", [ingest])
    stages["study"] = Stage("study", [[PY, "scripts/build_study.py", "--data-dir", str(data)]])
    stages["predict"] = Stage(
        "predict", [[PY, "scripts/train_predictors.py", "--data-dir", str(data)]]
    )
    stages["transfer"] = Stage(
        "transfer", [[PY, "scripts/transfer_matrix.py", "--data-dir", str(data)]]
    )
    stages["effects"] = Stage("effects", [[PY, "scripts/effects_coverage.py"]])
    sim = [PY, "scripts/simulate.py", "--seed", str(args.seed), "--bundle", "{bundle}"]
    if args.workers:
        sim += ["--workers", str(args.workers)]
    stages["sim"] = Stage("sim", [sim])

    sec = Stage("security", [[PY, "scripts/security_report.py"]])
    if shutil.which("sandbox-exec") is None:
        sec.skip = "sandbox-exec not available (the security suite needs macOS)"
    stages["security"] = sec

    hw = Stage("hw", [["make", "-C", "hw", "check", f"PYTHON={PY}"]])
    if shutil.which("iverilog") is None or shutil.which("vvp") is None:
        hw.skip = "iverilog/vvp not installed"
    stages["hw"] = hw

    report = [PY, "scripts/reproduce_report.py", "--run", "{run}"]
    for x in args.explain:
        report += ["--explain", x]
    stages["report"] = Stage("report", [report])
    wanted = args.stages.split(",") if args.stages else STAGES
    unknown = [s for s in wanted if s not in STAGES]
    if unknown:
        raise SystemExit(f"unknown stages: {unknown}; known: {STAGES}")
    return [stages[s] for s in STAGES if s in wanted]


def bundle_name(data: Path) -> str:
    """The model bundle the predict stage saved (simulate.py takes it as --bundle)."""
    path = data / "results" / "predict.json"
    return str(json.loads(path.read_text())["provenance"]["bundle"])


def fill(cmd: list[str], data: Path, run_path: Path) -> list[str]:
    out = []
    for c in cmd:
        if "{bundle}" in c:
            c = c.replace("{bundle}", str(data / "models" / bundle_name(data)))
        out.append(c.replace("{run}", str(run_path)))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", type=Path, default=Path("data"))
    ap.add_argument("--own-ltf", type=Path, default=None)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--workers", type=int, default=0, help="sim workers (0: all CPUs)")
    ap.add_argument("--stages", default="", help=f"comma list, default all: {','.join(STAGES)}")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and exit")
    ap.add_argument(
        "--explain",
        action="append",
        default=[],
        metavar="KEY=REASON",
        help="passed to the report: why an exact number differs from the committed one",
    )
    args = ap.parse_args()
    os.chdir(ROOT)
    data: Path = args.data_dir
    out_dir = data / "results" / "reproduce"
    run_path = out_dir / "run.json"
    stages = plan(args)

    if args.dry_run:
        for st in stages:
            if st.skip:
                sys.stdout.write(f"{st.name}: SKIP ({st.skip})\n")
            for c in st.cmds:
                sys.stdout.write(f"{st.name}: {' '.join(c)}\n")
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    run: dict[str, Any] = {
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": git("rev-parse", "HEAD"),
        "git_dirty": bool(git("status", "--porcelain")),
        "machine": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "cpu_count": os.cpu_count(),
            "python": platform.python_version(),
        },
        "seed": args.seed,
        "data_dir": str(data),
        "manifest_sha256": sha256_file(ROOT / "docs" / "data" / "MANIFEST.json"),
        "own_ltf": None,
        "stages": [],
        "status": "running",
    }
    if run_path.is_file():  # keep earlier stage records when re-running a subset
        old = json.loads(run_path.read_text())
        keep = {s.name for s in stages}
        run["stages"] = [s for s in old.get("stages", []) if s["name"] not in keep]
        run["own_ltf"] = old.get("own_ltf")

    def save() -> None:
        run_path.write_text(json.dumps(run, indent=1) + "\n")

    t_all = time.monotonic()
    for st in stages:
        rec: dict[str, Any] = {
            "name": st.name,
            "commands": [],
            "status": "running",
            "git_commit": run["git_commit"],
            "git_dirty": run["git_dirty"],
        }
        run["stages"].append(rec)
        if st.skip:
            rec.update(status="skipped", reason=st.skip)
            sys.stdout.write(f"[reproduce] {st.name}: skipped ({st.skip})\n")
            save()
            continue
        sys.stdout.write(f"[reproduce] {st.name} ...\n")
        sys.stdout.flush()
        t0 = time.monotonic()
        if st.name == "own":
            src: Path = args.own_ltf
            dst = data / "ltf" / "claude_code.ltf.jsonl"
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            sha = sha256_file(dst)
            want = committed_own_sha()
            run["own_ltf"] = {"sha256": sha, "committed_sha256": want, "matches": sha == want}
            rec["sha256"] = sha
            if want is not None and sha != want:
                rec["status"] = "failed"
                rec["reason"] = f"sha256 {sha[:12]} != committed {want[:12]}"
        else:
            log_path = out_dir / f"{st.name}.log"
            with log_path.open("w", encoding="utf-8") as logf:
                for cmd in st.cmds:
                    cmd = fill(cmd, data, run_path)
                    rec["commands"].append(" ".join(cmd))
                    save()
                    logf.write(f"$ {' '.join(cmd)}\n")
                    logf.flush()
                    r = subprocess.run(cmd, cwd=ROOT, stdout=logf, stderr=subprocess.STDOUT)
                    if r.returncode != 0:
                        rec["status"] = "failed"
                        rec["returncode"] = r.returncode
                        break
            rec["log"] = str(log_path)
        if rec["status"] == "running":
            rec["status"] = "ok"
        rec["seconds"] = round(time.monotonic() - t0, 1)
        sys.stdout.write(f"[reproduce] {st.name}: {rec['status']} in {rec['seconds']} s\n")
        sys.stdout.flush()
        if rec["status"] == "failed":
            run["status"] = "failed"
            run["failed_stage"] = st.name
            save()
            return 1
        save()
    run["status"] = "passed"
    run["seconds"] = round(time.monotonic() - t_all, 1)
    run["finished_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    save()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
