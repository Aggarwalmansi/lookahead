"""Seeded sampling + download of the public trajectory datasets (PRD 5.3).

Network access (approved by the project owner on 2026-11-29, CLAUDE.md
rule 7) happens only through :class:`HfRemote`; everything else is pure and
tested against :class:`LocalRemote`.

Sampling is designed so a 20,000-row sample does not need the full dataset:

1. Resolve the revision to a commit sha and pin every read to it.
2. Check the dataset card licence is in :data:`ACCEPTED_LICENCES`; stop
   otherwise (unclear licences need a human, CLAUDE.md rule 7).
3. Split files into strata (nebius: one; Open-SWE: one per scaffold) with an
   equal quota each.
4. Units are Parquet row groups. Within a stratum, units are visited in a
   seeded round-robin over groups (the file's directory = model / task
   source), and taken until they hold the quota, with at least
   ``min_units`` units for diversity.
5. ``quota`` rows are drawn uniformly without replacement from the chosen
   units; only those rows and the projected columns are written locally,
   plus provenance columns ``_file``, ``_row`` (row index in the source
   file) and ``_revision``.

``data/MANIFEST.json`` records dataset id, revision sha, licence, seed,
sample size, the units read and a hash of the chosen row ids.
"""

from __future__ import annotations

import hashlib
import json
import random
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, Protocol

import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import JsonValue

from lookahead.ingest.dataset_common import PROVENANCE_FILE, PROVENANCE_REVISION, PROVENANCE_ROW
from lookahead.log import get_logger

log = get_logger(__name__)

ACCEPTED_LICENCES = frozenset({"cc-by-4.0", "cc0-1.0", "mit", "apache-2.0"})


@dataclass(frozen=True)
class DatasetSpec:
    name: str  # short name used for paths
    hf_id: str
    columns: tuple[str, ...]
    #: path -> stratum (``None`` = skip the file)
    stratum_of: Callable[[str], str | None]


def _nebius_stratum(path: str) -> str | None:
    return "all" if path.startswith("data/") and path.endswith(".parquet") else None


def _open_swe_stratum(path: str) -> str | None:
    parts = path.split("/")
    if len(parts) >= 4 and parts[0] == "data" and path.endswith(".parquet"):
        return parts[1]
    return None


NEBIUS = DatasetSpec(
    name="nebius",
    hf_id="nebius/SWE-agent-trajectories",
    columns=(
        "instance_id",
        "model_name",
        "target",
        "exit_status",
        "trajectory.list.element.role",
        "trajectory.list.element.text",
    ),
    stratum_of=_nebius_stratum,
)

OPEN_SWE = DatasetSpec(
    name="open_swe",
    hf_id="nvidia/Open-SWE-Traces",
    columns=(
        "instance_id",
        "repo",
        "license",
        "language",
        "trajectory_id",
        "resolved",
        "hf_dataset_name",
        "metadata.category",
        "metadata.teacher_model.name",
        "metadata.teacher_model.reasoning_effort",
        "messages.list.element.role",
        "messages.list.element.content",
        "messages.list.element.tool_calls.list.element.id",
        "messages.list.element.tool_calls.list.element.function.name",
        "messages.list.element.tool_calls.list.element.function.arguments",
    ),
    stratum_of=_open_swe_stratum,
)

SPECS = {s.name: s for s in (NEBIUS, OPEN_SWE)}


class Remote(Protocol):
    def resolve(self, hf_id: str, revision: str | None) -> str: ...
    def licence(self, hf_id: str, revision: str) -> str | None: ...
    def list_files(self, hf_id: str, revision: str) -> list[str]: ...
    def open(self, hf_id: str, revision: str, path: str) -> AbstractContextManager[IO[bytes]]: ...


class HfRemote:  # pragma: no cover - network; exercised by scripts/download_datasets.py
    """Hugging Face Hub access (read-only, anonymous)."""

    def __init__(self) -> None:
        from huggingface_hub import HfApi, HfFileSystem

        self.api = HfApi()
        self.fs = HfFileSystem()

    def resolve(self, hf_id: str, revision: str | None) -> str:
        sha = self.api.dataset_info(hf_id, revision=revision).sha
        assert sha
        return sha

    def licence(self, hf_id: str, revision: str) -> str | None:
        card = self.api.dataset_info(hf_id, revision=revision).card_data
        lic = getattr(card, "license", None) if card is not None else None
        return lic if isinstance(lic, str) else None

    def list_files(self, hf_id: str, revision: str) -> list[str]:
        return sorted(
            e.path
            for e in self.api.list_repo_tree(
                hf_id, repo_type="dataset", revision=revision, recursive=True
            )
            if getattr(e, "size", None) is not None
        )

    def open(self, hf_id: str, revision: str, path: str) -> AbstractContextManager[IO[bytes]]:
        f: Any = self.fs.open(f"datasets/{hf_id}@{revision}/{path}", "rb", block_size=8 << 20)
        return f  # type: ignore[no-any-return]


class LocalRemote:
    """A dataset repo laid out on disk: ``root/<hf_id>/<path>`` (tests)."""

    def __init__(self, root: str | Path, licences: dict[str, str] | None = None) -> None:
        self.root = Path(root)
        self.licences = licences or {}

    def resolve(self, hf_id: str, revision: str | None) -> str:
        return revision or hashlib.sha1(hf_id.encode()).hexdigest()

    def licence(self, hf_id: str, revision: str) -> str | None:
        return self.licences.get(hf_id, "cc-by-4.0")

    def list_files(self, hf_id: str, revision: str) -> list[str]:
        base = self.root / hf_id
        return sorted(p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file())

    @contextmanager
    def _open(self, path: Path) -> Iterator[IO[bytes]]:
        with path.open("rb") as f:
            yield f

    def open(self, hf_id: str, revision: str, path: str) -> AbstractContextManager[IO[bytes]]:
        return self._open(self.root / hf_id / path)


class LicenceError(RuntimeError):
    pass


@dataclass(frozen=True)
class Unit:
    path: str
    row_group: int
    num_rows: int


@dataclass
class StratumPlan:
    quota: int
    units: list[Unit] = field(default_factory=list)
    #: (unit index, row index within the row group)
    picks: list[tuple[int, int]] = field(default_factory=list)


def quotas(strata: list[str], n: int) -> dict[str, int]:
    """Equal split of ``n`` over sorted strata; remainder to the first ones."""
    s = sorted(strata)
    base, extra = divmod(n, len(s)) if s else (0, 0)
    return {k: base + (1 if i < extra else 0) for i, k in enumerate(s)}


def round_robin(paths: list[str], rng: random.Random) -> list[str]:
    """Seeded order visiting each group (parent directory) in turn."""
    groups: dict[str, list[str]] = {}
    for p in sorted(paths):
        groups.setdefault(p.rsplit("/", 1)[0], []).append(p)
    keys = sorted(groups)
    rng.shuffle(keys)
    for k in keys:
        rng.shuffle(groups[k])
    out: list[str] = []
    while any(groups[k] for k in keys):
        for k in keys:
            if groups[k]:
                out.append(groups[k].pop())
    return out


def plan_stratum(
    paths: list[str],
    quota: int,
    row_groups: Callable[[str], list[int]],
    rng: random.Random,
    min_units: int = 1,
) -> StratumPlan:
    """Choose row groups then ``quota`` rows from them. ``row_groups(path)``
    gives the row count of each row group (one footer read per visited file).
    """
    plan = StratumPlan(quota=quota)
    have = 0
    for path in round_robin(paths, rng):
        if have >= quota and len(plan.units) >= min_units:
            break
        rgs = list(enumerate(row_groups(path)))
        rng.shuffle(rgs)
        for i, nrows in rgs:
            if have >= quota and len(plan.units) >= min_units:
                break
            if nrows > 0:
                plan.units.append(Unit(path, i, nrows))
                have += nrows
    flat = [(u, r) for u, unit in enumerate(plan.units) for r in range(unit.num_rows)]
    take = min(quota, len(flat))
    plan.picks = sorted(rng.sample(flat, take))
    return plan


def _local_name(path: str, row_group: int) -> str:
    return path.removesuffix(".parquet").replace("/", "__") + f".rg{row_group}.parquet"


def _existing_columns(schema: pa.Schema, columns: tuple[str, ...]) -> list[str]:
    def has(path: str) -> bool:
        parts = [p for p in path.split(".") if p not in {"list", "element", "item"}]
        t: pa.DataType | pa.Schema = schema
        for name in parts:
            if isinstance(t, pa.Schema):
                if name not in t.names:
                    return False
                t = t.field(name).type
                continue
            while isinstance(t, (pa.ListType, pa.LargeListType)):
                t = t.value_type
            if not isinstance(t, pa.StructType) or t.get_field_index(name) < 0:
                return False
            t = t.field(name).type
        return True

    return [c for c in columns if has(c)]


def download(
    spec: DatasetSpec,
    remote: Remote,
    out_dir: str | Path,
    n: int,
    seed: int,
    revision: str | None = None,
    min_units: int = 1,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, JsonValue]:
    """Sample ``n`` rows of ``spec`` into ``out_dir`` (replaced); returns the
    manifest entry."""
    rev = remote.resolve(spec.hf_id, revision)
    lic = remote.licence(spec.hf_id, rev)
    if lic is None or lic.lower() not in ACCEPTED_LICENCES:
        raise LicenceError(
            f"{spec.hf_id}@{rev}: licence {lic!r} is not on the accepted list; "
            "ask the project owner before using this dataset"
        )
    strata: dict[str, list[str]] = {}
    for p in remote.list_files(spec.hf_id, rev):
        s = spec.stratum_of(p)
        if s is not None:
            strata.setdefault(s, []).append(p)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.parquet"):
        old.unlink()

    footers: dict[str, list[int]] = {}

    def row_groups(path: str) -> list[int]:
        if path not in footers:
            with remote.open(spec.hf_id, rev, path) as f:
                md = pq.ParquetFile(f).metadata
                footers[path] = [md.row_group(i).num_rows for i in range(md.num_row_groups)]
        return footers[path]

    entry_strata: dict[str, JsonValue] = {}
    digest = hashlib.sha256()
    total_rows = 0
    total_bytes = 0
    for stratum, q in quotas(list(strata), n).items():
        rng = random.Random(f"{seed}:{spec.name}:{stratum}")
        plan = plan_stratum(strata[stratum], q, row_groups, rng, min_units=min_units)
        by_unit: dict[int, list[int]] = {}
        for u, r in plan.picks:
            by_unit.setdefault(u, []).append(r)
        units_json: list[JsonValue] = []
        for u, unit in enumerate(plan.units):
            rows = by_unit.get(u, [])
            if not rows:
                continue
            with remote.open(spec.hf_id, rev, unit.path) as f:
                pf = pq.ParquetFile(f)
                cols = _existing_columns(pf.schema_arrow, spec.columns)
                table = pf.read_row_groups([unit.row_group], columns=cols)
                offset = sum(pf.metadata.row_group(i).num_rows for i in range(unit.row_group))
            table = table.take(pa.array(rows, type=pa.int64()))
            src_rows = [offset + r for r in rows]
            table = (
                table.append_column(PROVENANCE_FILE, pa.array([unit.path] * len(rows)))
                .append_column(PROVENANCE_ROW, pa.array(src_rows, type=pa.int64()))
                .append_column(PROVENANCE_REVISION, pa.array([rev] * len(rows)))
            )
            dst = out / _local_name(unit.path, unit.row_group)
            pq.write_table(table, dst, compression="zstd")
            size = dst.stat().st_size
            total_bytes += size
            total_rows += len(rows)
            digest.update(f"{unit.path}:{','.join(map(str, src_rows))}\n".encode())
            units_json.append(
                {
                    "file": unit.path,
                    "row_group": unit.row_group,
                    "rows_in_unit": unit.num_rows,
                    "rows_taken": len(rows),
                    "local": dst.name,
                    "local_bytes": size,
                }
            )
            log.info("dataset_unit_saved", dataset=spec.hf_id, file=unit.path, rows=len(rows))
        entry_strata[stratum] = {
            "quota": q,
            "rows": sum(len(v) for v in by_unit.values()),
            "files_in_stratum": len(strata[stratum]),
            "units": units_json,
        }
    return {
        "hf_id": spec.hf_id,
        "url": f"https://huggingface.co/datasets/{spec.hf_id}",
        "revision": rev,
        "licence": lic,
        "licence_source": "dataset card metadata (license) at the pinned revision",
        "sample_size_requested": n,
        "sample_size": total_rows,
        "seed": seed,
        "method": "stratified row-group sampling, then uniform rows (hf_download.py)",
        "min_units_per_stratum": min_units,
        "columns": list(spec.columns),
        "rows_sha256": digest.hexdigest(),
        "local_dir": str(out),
        "local_bytes": total_bytes,
        "downloaded_at": now().isoformat(timespec="seconds"),
        "strata": entry_strata,
    }


def update_manifest(path: str | Path, name: str, entry: dict[str, JsonValue]) -> None:
    """Merge one dataset entry into ``data/MANIFEST.json``."""
    p = Path(path)
    data: dict[str, Any] = json.loads(p.read_text()) if p.exists() else {}
    data.setdefault("manifest_version", 1)
    data.setdefault("datasets", {})[name] = entry
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
