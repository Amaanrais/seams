"""Synthetic fixture generator. Owner: fixtures task.

Writes one JSON file per collection (MongoDB Extended JSON, so ObjectIds survive as
{"$oid": "..."}) plus ground_truth.json describing every planted reference and hazard.

The data models a small SaaS workflow app (clients, users, projects, batch jobs and
assets, workflow runs/nodes/QC results, storyboards, audit logs). Everything is
synthetic and fully determined by ``seed``.
"""

from __future__ import annotations

import json
import random
import sys
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from bson import ObjectId, json_util

from seams.models import Evidence, GroundTruth, Hazard, Reference

GROUND_TRUTH_FILE = "ground_truth.json"
COLLECTIONS_DIR = "collections"

# Documents per collection (all within 200-500).
SIZES: dict[str, int] = {
    "clients": 200,
    "users": 320,
    "projects": 260,
    "batch_jobs": 300,
    "batch_assets": 500,
    "workflow_runs": 450,
    "workflow_run_nodes": 500,
    "workflow_qc_results": 500,
    "storyboards": 220,
    "audit_logs": 400,
}

_BASE_TIME = datetime(2026, 1, 1, tzinfo=timezone.utc)
_COMPANIES = ["Northwind", "Lumen", "Harbor", "Quartz", "Alder", "Vireo", "Basalt", "Kestrel"]
_SUFFIXES = ["Studios", "Labs", "Media", "Works", "Collective", "Pictures"]
_FIRST = ["Ada", "Ben", "Chen", "Dara", "Eli", "Fay", "Gus", "Hana", "Ivo", "Jun", "Kai", "Lea"]
_LAST = ["Ng", "Okafor", "Silva", "Meyer", "Haddad", "Ito", "Novak", "Reyes", "Berg", "Khan"]
_NODE_TYPES = ["ingest", "transcode", "upscale", "denoise", "review", "export"]
_STATUSES = ["queued", "running", "succeeded", "failed"]


class _Gen:
    """Seeded helper: deterministic ids, dates and picks from one Random."""

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)

    def oid(self) -> ObjectId:
        return ObjectId(self.rng.randbytes(12))

    def date(self, max_days: int = 300) -> datetime:
        return _BASE_TIME + timedelta(seconds=self.rng.randrange(max_days * 86400))

    def pick(self, items: list[Any]) -> Any:
        return self.rng.choice(items)

    def indexes(self, n: int, k: int) -> set[int]:
        return set(self.rng.sample(range(n), k))


def _ref(
    source: str,
    path: str,
    target: str,
    cardinality: str,
    overlap: float,
    type_consistency: float,
) -> Reference:
    """Build a ground-truth Reference using the documented confidence formula."""
    confidence = round(0.6 * overlap + 0.25 + 0.15 * type_consistency, 4)
    cls = "confirmed" if confidence >= 0.8 else "probable" if confidence >= 0.5 else "weak"
    return Reference(
        id=f"{source}.{path}->{target}",
        source_collection=source,
        source_path=path,
        target_collection=target,
        target_key="_id",
        confidence=confidence,
        overlap=round(overlap, 4),
        name_match=True,
        type_match=type_consistency >= 0.8,
        cardinality=cardinality,  # type: ignore[arg-type]
        cls=cls,  # type: ignore[arg-type]
        evidence=[Evidence(id=f"data:{source}.{path}", kind="data", hit_ratio=round(overlap, 4))],
    )


def _build_collections(g: _Gen) -> tuple[dict[str, list[dict[str, Any]]], GroundTruth]:
    cols: dict[str, list[dict[str, Any]]] = {}
    refs: list[Reference] = []
    hazards: list[Hazard] = []

    def ids(name: str) -> list[ObjectId]:
        return [d["_id"] for d in cols[name]]

    def orphan_some(values: list[ObjectId], ratio: float) -> tuple[list[ObjectId], int]:
        """Replace an exact share of values with ids that exist nowhere."""
        k = round(len(values) * ratio)
        bad = g.indexes(len(values), k)
        return [g.oid() if i in bad else v for i, v in enumerate(values)], k

    # clients
    cols["clients"] = [
        {
            "_id": g.oid(),
            "name": f"{g.pick(_COMPANIES)} {g.pick(_SUFFIXES)} {i}",
            "plan": g.pick(["free", "team", "enterprise"]),
            "seats": g.rng.randint(1, 200),
            "created_at": g.date(),
        }
        for i in range(SIZES["clients"])
    ]
    client_ids = ids("clients")

    # users -> clients
    cols["users"] = [
        {
            "_id": g.oid(),
            "client_id": g.pick(client_ids),
            "name": f"{g.pick(_FIRST)} {g.pick(_LAST)}",
            "email": f"user{i}@example.test",
            "role": g.pick(["admin", "editor", "viewer"]),
            "created_at": g.date(),
        }
        for i in range(SIZES["users"])
    ]
    user_ids = ids("users")
    refs.append(_ref("users", "client_id", "clients", "one-to-many", 1.0, 1.0))

    # projects -> clients (MIXED_TYPE, ~8% hex strings), users
    n = SIZES["projects"]
    n_str = round(n * 0.08)
    str_idx = g.indexes(n, n_str)
    projects = []
    for i in range(n):
        cid = g.pick(client_ids)
        projects.append(
            {
                "_id": g.oid(),
                "client_id": str(cid) if i in str_idx else cid,
                "user_id": g.pick(user_ids),
                "name": f"Project {i}",
                "status": g.pick(["active", "paused", "done"]),
                "created_at": g.date(),
            }
        )
    cols["projects"] = projects
    project_ids = ids("projects")
    refs.append(_ref("projects", "client_id", "clients", "one-to-many", 1.0, 1 - n_str / n))
    refs.append(_ref("projects", "user_id", "users", "one-to-many", 1.0, 1.0))
    hazards.append(
        Hazard(
            id="MIXED_TYPE:projects.client_id",
            type="MIXED_TYPE",
            severity="high",
            collection="projects",
            path="client_id",
            reference_id="projects.client_id->clients",
            count=n_str,
            ratio=round(n_str / n, 4),
            guidance="Mixed ObjectId and string values: $toObjectId the string rows before $lookup.",
        )
    )

    # batch_jobs -> projects, clients (ORPHAN, ~12% missing)
    n = SIZES["batch_jobs"]
    job_clients, n_orphan = orphan_some([g.pick(client_ids) for _ in range(n)], 0.12)
    cols["batch_jobs"] = [
        {
            "_id": g.oid(),
            "project_id": g.pick(project_ids),
            "client_id": job_clients[i],
            "status": g.pick(_STATUSES),
            "submitted_at": g.date(),
        }
        for i in range(n)
    ]
    job_ids = ids("batch_jobs")
    refs.append(_ref("batch_jobs", "project_id", "projects", "one-to-many", 1.0, 1.0))
    refs.append(_ref("batch_jobs", "client_id", "clients", "one-to-many", 1 - n_orphan / n, 1.0))
    hazards.append(
        Hazard(
            id="ORPHAN:batch_jobs.client_id",
            type="ORPHAN",
            severity="high",
            collection="batch_jobs",
            path="client_id",
            reference_id="batch_jobs.client_id->clients",
            count=n_orphan,
            ratio=round(n_orphan / n, 4),
            guidance="Rows point at clients that do not exist: use $lookup then filter, expect empty joins.",
        )
    )

    # workflow_runs -> projects, users
    cols["workflow_runs"] = [
        {
            "_id": g.oid(),
            "project_id": g.pick(project_ids),
            "user_id": g.pick(user_ids),
            "status": g.pick(_STATUSES),
            "started_at": g.date(),
            "duration_s": g.rng.randint(5, 3600),
        }
        for _ in range(SIZES["workflow_runs"])
    ]
    run_ids = ids("workflow_runs")
    refs.append(_ref("workflow_runs", "project_id", "projects", "one-to-many", 1.0, 1.0))
    refs.append(_ref("workflow_runs", "user_id", "users", "one-to-many", 1.0, 1.0))

    # batch_assets -> batch_jobs, runs (array, MIXED_TYPE ~12% of elements as strings)
    n = SIZES["batch_assets"]
    run_lists = [[g.pick(run_ids) for _ in range(g.rng.randint(1, 4))] for _ in range(n)]
    total = sum(len(r) for r in run_lists)
    n_str = round(total * 0.12)
    flat_str = g.indexes(total, n_str)
    pos = 0
    assets = []
    for i in range(n):
        out: list[Any] = []
        for rid in run_lists[i]:
            out.append(str(rid) if pos in flat_str else rid)
            pos += 1
        assets.append(
            {
                "_id": g.oid(),
                "batch_id": g.pick(job_ids),
                "run_ids": out,
                "filename": f"asset_{i:04d}.mov",
                "size_bytes": g.rng.randint(10_000, 5_000_000),
            }
        )
    cols["batch_assets"] = assets
    refs.append(_ref("batch_assets", "batch_id", "batch_jobs", "one-to-many", 1.0, 1.0))
    refs.append(
        _ref("batch_assets", "run_ids", "workflow_runs", "many-to-many", 1.0, 1 - n_str / total)
    )
    hazards.append(
        Hazard(
            id="MIXED_TYPE:batch_assets.run_ids",
            type="MIXED_TYPE",
            severity="high",
            collection="batch_assets",
            path="run_ids",
            reference_id="batch_assets.run_ids->workflow_runs",
            count=n_str,
            ratio=round(n_str / total, 4),
            guidance="About 12% of run_ids elements are hex strings, not ObjectIds: convert before $lookup.",
        )
    )

    # workflow_run_nodes -> runs
    cols["workflow_run_nodes"] = [
        {
            "_id": g.oid(),
            "run_id": g.pick(run_ids),
            "type": g.pick(_NODE_TYPES),
            "status": g.pick(_STATUSES),
            "order": g.rng.randint(0, 12),
        }
        for _ in range(SIZES["workflow_run_nodes"])
    ]
    node_ids = ids("workflow_run_nodes")
    refs.append(_ref("workflow_run_nodes", "run_id", "workflow_runs", "one-to-many", 1.0, 1.0))

    # workflow_qc_results -> nodes (ORPHAN ~3%)
    n = SIZES["workflow_qc_results"]
    qc_nodes, n_orphan = orphan_some([g.pick(node_ids) for _ in range(n)], 0.03)
    cols["workflow_qc_results"] = [
        {
            "_id": g.oid(),
            "node_id": qc_nodes[i],
            "score": round(g.rng.random(), 4),
            "passed": g.rng.random() > 0.2,
            "checked_at": g.date(),
        }
        for i in range(n)
    ]
    refs.append(
        _ref("workflow_qc_results", "node_id", "workflow_run_nodes", "one-to-many", 1 - n_orphan / n, 1.0)
    )
    hazards.append(
        Hazard(
            id="ORPHAN:workflow_qc_results.node_id",
            type="ORPHAN",
            severity="medium",
            collection="workflow_qc_results",
            path="node_id",
            reference_id="workflow_qc_results.node_id->workflow_run_nodes",
            count=n_orphan,
            ratio=round(n_orphan / n, 4),
            guidance="About 3% of QC rows reference deleted nodes: inner joins silently drop them.",
        )
    )

    # storyboards -> projects, clients via `client` (NAMING_DRIFT); shots[] + shot_index
    n = SIZES["storyboards"]
    boards = []
    for i in range(n):
        shots = [
            {"label": f"shot {j}", "duration_s": g.rng.randint(1, 30)}
            for j in range(g.rng.randint(2, 6))
        ]
        boards.append(
            {
                "_id": g.oid(),
                "project_id": g.pick(project_ids),
                "client": g.pick(client_ids),
                "title": f"Storyboard {i}",
                "shots": shots,
                "shot_index": g.rng.randrange(len(shots)),
            }
        )
    cols["storyboards"] = boards
    refs.append(_ref("storyboards", "project_id", "projects", "one-to-many", 1.0, 1.0))
    refs.append(_ref("storyboards", "client", "clients", "one-to-many", 1.0, 1.0))
    hazards.append(
        Hazard(
            id="NAMING_DRIFT:clients",
            type="NAMING_DRIFT",
            severity="medium",
            collection="clients",
            reference_id=None,
            count=2,
            ratio=0.0,
            guidance="clients is referenced as client_id and as client: query both names.",
            aliases=["client", "client_id"],
        )
    )
    hazards.append(
        Hazard(
            id="ARRAY_INDEX:storyboards.shot_index",
            type="ARRAY_INDEX",
            severity="medium",
            collection="storyboards",
            path="shot_index",
            count=n,
            ratio=1.0,
            guidance="shot_index is a position in shots[], not a document reference.",
        )
    )

    # audit_logs: nothing references it, it references nothing
    cols["audit_logs"] = [
        {
            "_id": g.oid(),
            "event": g.pick(["login", "export", "delete", "update"]),
            "level": g.pick(["info", "warn", "error"]),
            "message": f"event {i}",
            "ts": g.date(),
        }
        for i in range(SIZES["audit_logs"])
    ]

    return cols, GroundTruth(references=refs, hazards=hazards)


def _dump(obj: Any) -> str:
    return json_util.dumps(obj, indent=2, json_options=json_util.RELAXED_JSON_OPTIONS) + "\n"


def generate(out_dir: Path, seed: int = 42) -> GroundTruth:
    """Write 10 collections to out_dir/collections/ and ground_truth.json to out_dir; return the ground truth.

    Plants 13 confirmed references and exactly these 6 hazards:
    2 MIXED_TYPE, 2 ORPHAN, 1 NAMING_DRIFT, 1 ARRAY_INDEX. Same seed -> identical files.
    """
    out_dir = Path(out_dir)
    coll_dir = out_dir / COLLECTIONS_DIR
    coll_dir.mkdir(parents=True, exist_ok=True)
    cols, truth = _build_collections(_Gen(seed))
    for name, docs in cols.items():
        (coll_dir / f"{name}.json").write_bytes(_dump(docs).encode("utf-8"))
    payload = json.dumps(asdict(truth), indent=2) + "\n"
    (out_dir / GROUND_TRUTH_FILE).write_bytes(payload.encode("utf-8"))
    return truth


def load_ground_truth(path: Path) -> GroundTruth:
    """Read ground_truth.json back into a GroundTruth."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    refs = []
    for r in raw["references"]:
        ev = [Evidence(**e) for e in r.pop("evidence", [])]
        refs.append(Reference(**r, evidence=ev))
    return GroundTruth(references=refs, hazards=[Hazard(**h) for h in raw["hazards"]])


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("fixtures")
    generate(target)
    print(f"wrote fixtures to {target}")
