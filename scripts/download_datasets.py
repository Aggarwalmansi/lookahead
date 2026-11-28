"""Download seeded samples of the public trajectory datasets (PRD 5.3).

Network egress approved by the project owner on 2026-11-29 (CLAUDE.md rule 7).
Reads only the sampled Parquet row groups and the projected columns over HTTP
range requests, pinned to a resolved revision, into ``data/raw/<name>/``, and
records dataset id, revision, licence, seed and sample in
``data/MANIFEST.json``. Refuses datasets whose card licence is not on the
accepted list.

    uv run python scripts/download_datasets.py --sample 20000 --seed 0
    uv run python scripts/download_datasets.py --dataset nebius --sample 200
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

from lookahead import log
from lookahead.ingest.hf_download import SPECS, HfRemote, download, update_manifest

MIN_UNITS = {"nebius": 1, "open_swe": 3}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dataset", choices=[*SPECS, "all"], default="all")
    ap.add_argument("--sample", type=int, default=20_000)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--revision", default=None, help="Pin a revision (default: current main).")
    ap.add_argument("--data-dir", type=Path, default=Path("data"))
    args = ap.parse_args()
    log.configure()
    remote = HfRemote()
    names = list(SPECS) if args.dataset == "all" else [args.dataset]
    for name in names:
        t0 = time.monotonic()
        entry = download(
            SPECS[name],
            remote,
            args.data_dir / "raw" / name,
            n=args.sample,
            seed=args.seed,
            revision=args.revision,
            min_units=MIN_UNITS[name],
        )
        entry["download_s"] = round(time.monotonic() - t0, 1)
        update_manifest(args.data_dir / "MANIFEST.json", name, entry)
        print(
            f"{name}: {entry['sample_size']} rows @ {entry['revision']} "
            f"({entry['licence']}), {entry['local_bytes']} bytes, {entry['download_s']} s"
        )


if __name__ == "__main__":
    main()
