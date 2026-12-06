"""Synthetic fixture generator. Owner: fixtures task.

Writes one JSON file per collection (MongoDB Extended JSON, so ObjectIds survive as
{"$oid": "..."}) plus ground_truth.json describing every planted reference and hazard.

The data models an event-ticketing platform (organizers, hosts, events, orders, tickets,
sessions, check-ins, feedback, seating charts, email logs). Everything is synthetic and
fully determined by ``seed``.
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
SAMPLE_DIR = Path(__file__).resolve().parent / "sample"
COLLECTIONS_DIR = "collections"

# Documents per collection (all within 200-500).
SIZES: dict[str, int] = {
    "organizers": 200,
    "hosts": 320,
    "events": 260,
    "orders": 300,
    "tickets": 500,
    "sessions": 450,
    "checkins": 500,
    "feedback": 500,
    "seating_charts": 220,
    "email_logs": 400,
}

_BASE_TIME = datetime(2026, 1, 1, tzinfo=timezone.utc)
_BRANDS = ["Northwind", "Lumen", "Harbor", "Quartz", "Alder", "Vireo", "Basalt", "Kestrel"]
_KINDS = ["Live", "Events", "Presents", "Festivals", "Concerts", "Summits"]
_FIRST = ["Ada", "Ben", "Chen", "Dara", "Eli", "Fay", "Gus", "Hana", "Ivo", "Jun", "Kai", "Lea"]
_LAST = ["Ng", "Okafor", "Silva", "Meyer", "Haddad", "Ito", "Novak", "Reyes", "Berg", "Khan"]
_GATES = ["north", "south", "east", "west", "vip", "staff"]
_TIERS = ["general", "early_bird", "vip", "student"]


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
    array_length: float = 0.0,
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
        path_confidence=round(0.6 * overlap + 0.4, 4),
        overlap=round(overlap, 4),
        name_match=True,
        type_match=type_consistency >= 0.8,
        cardinality=cardinality,  # type: ignore[arg-type]
        cls=cls,  # type: ignore[arg-type]
        fanout=SIZES[source] * (array_length or 1.0) / SIZES[target],
        avg_array_length=array_length,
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

    # organizers
    cols["organizers"] = [
        {
            "_id": g.oid(),
            "name": f"{g.pick(_BRANDS)} {g.pick(_KINDS)} {i}",
            "plan": g.pick(["starter", "pro", "enterprise"]),
            "payout_currency": g.pick(["USD", "EUR", "GBP"]),
            "created_at": g.date(),
        }
        for i in range(SIZES["organizers"])
    ]
    organizer_ids = ids("organizers")

    # hosts -> organizers
    cols["hosts"] = [
        {
            "_id": g.oid(),
            "organizer_id": g.pick(organizer_ids),
            "name": f"{g.pick(_FIRST)} {g.pick(_LAST)}",
            "email": f"host{i}@example.test",
            "role": g.pick(["owner", "manager", "staff"]),
            "created_at": g.date(),
        }
        for i in range(SIZES["hosts"])
    ]
    host_ids = ids("hosts")
    refs.append(_ref("hosts", "organizer_id", "organizers", "one-to-many", 1.0, 1.0))

    # events -> organizers (MIXED_TYPE, ~8% hex strings), hosts
    n = SIZES["events"]
    n_str = round(n * 0.08)
    str_idx = g.indexes(n, n_str)
    events = []
    for i in range(n):
        oid = g.pick(organizer_ids)
        events.append(
            {
                "_id": g.oid(),
                "organizer_id": str(oid) if i in str_idx else oid,
                "host_id": g.pick(host_ids),
                "name": f"Event {i}",
                "status": g.pick(["draft", "on_sale", "sold_out", "ended"]),
                "starts_at": g.date(),
            }
        )
    cols["events"] = events
    event_ids = ids("events")
    refs.append(_ref("events", "organizer_id", "organizers", "one-to-many", 1.0, 1 - n_str / n))
    refs.append(_ref("events", "host_id", "hosts", "one-to-many", 1.0, 1.0))
    hazards.append(
        Hazard(
            id="MIXED_TYPE:events.organizer_id",
            type="MIXED_TYPE",
            severity="high",
            collection="events",
            path="organizer_id",
            reference_id="events.organizer_id->organizers",
            count=n_str,
            ratio=round(n_str / n, 4),
            guidance="Mixed ObjectId and string values: $toObjectId the string rows before $lookup.",
        )
    )

    # orders -> events, organizers (ORPHAN, ~12% point at deleted organizers)
    n = SIZES["orders"]
    order_organizers, n_orphan = orphan_some([g.pick(organizer_ids) for _ in range(n)], 0.12)
    cols["orders"] = [
        {
            "_id": g.oid(),
            "event_id": g.pick(event_ids),
            "organizer_id": order_organizers[i],
            "status": g.pick(["pending", "paid", "refunded", "cancelled"]),
            "total_cents": g.rng.randint(1_500, 60_000),
            "placed_at": g.date(),
        }
        for i in range(n)
    ]
    order_ids = ids("orders")
    refs.append(_ref("orders", "event_id", "events", "one-to-many", 1.0, 1.0))
    refs.append(_ref("orders", "organizer_id", "organizers", "one-to-many", 1 - n_orphan / n, 1.0))
    hazards.append(
        Hazard(
            id="ORPHAN:orders.organizer_id",
            type="ORPHAN",
            severity="high",
            collection="orders",
            path="organizer_id",
            reference_id="orders.organizer_id->organizers",
            count=n_orphan,
            ratio=round(n_orphan / n, 4),
            guidance="Rows point at organizers that do not exist: use $lookup then filter, expect empty joins.",
        )
    )

    # sessions -> events, hosts
    cols["sessions"] = [
        {
            "_id": g.oid(),
            "event_id": g.pick(event_ids),
            "host_id": g.pick(host_ids),
            "title": f"Session {i}",
            "starts_at": g.date(),
            "capacity": g.rng.randint(20, 2000),
        }
        for i in range(SIZES["sessions"])
    ]
    session_ids = ids("sessions")
    refs.append(_ref("sessions", "event_id", "events", "one-to-many", 1.0, 1.0))
    refs.append(_ref("sessions", "host_id", "hosts", "one-to-many", 1.0, 1.0))

    # tickets -> orders, sessions (array, MIXED_TYPE ~12% of elements as strings)
    n = SIZES["tickets"]
    session_lists = [[g.pick(session_ids) for _ in range(g.rng.randint(1, 4))] for _ in range(n)]
    total = sum(len(r) for r in session_lists)
    n_str = round(total * 0.12)
    flat_str = g.indexes(total, n_str)
    pos = 0
    tickets = []
    for i in range(n):
        out: list[Any] = []
        for sid in session_lists[i]:
            out.append(str(sid) if pos in flat_str else sid)
            pos += 1
        tickets.append(
            {
                "_id": g.oid(),
                "order_id": g.pick(order_ids),
                "session_ids": out,
                "tier": g.pick(_TIERS),
                "price_cents": g.rng.randint(1_500, 25_000),
            }
        )
    cols["tickets"] = tickets
    refs.append(_ref("tickets", "order_id", "orders", "one-to-many", 1.0, 1.0))
    refs.append(
        _ref("tickets", "session_ids", "sessions", "many-to-many", 1.0, 1 - n_str / total,
             total / n)
    )
    hazards.append(
        Hazard(
            id="MIXED_TYPE:tickets.session_ids",
            type="MIXED_TYPE",
            severity="high",
            collection="tickets",
            path="session_ids",
            reference_id="tickets.session_ids->sessions",
            count=n_str,
            ratio=round(n_str / total, 4),
            guidance="About 12% of session_ids elements are hex strings, not ObjectIds: convert before $lookup.",
        )
    )

    # checkins -> tickets, sessions: a check-in scans a ticket at one of that ticket's sessions
    checkins = []
    for _ in range(SIZES["checkins"]):
        scanned = g.rng.randrange(len(tickets))
        checkins.append(
            {
                "_id": g.oid(),
                "ticket_id": tickets[scanned]["_id"],
                "session_id": g.pick(session_lists[scanned]),
                "gate": g.pick(_GATES),
                "scanned_at": g.date(),
                "seq": g.rng.randint(0, 12),
            }
        )
    cols["checkins"] = checkins
    checkin_ids = ids("checkins")
    refs.append(_ref("checkins", "ticket_id", "tickets", "one-to-many", 1.0, 1.0))
    refs.append(_ref("checkins", "session_id", "sessions", "one-to-many", 1.0, 1.0))

    # feedback -> checkins (ORPHAN ~3%)
    n = SIZES["feedback"]
    fb_checkins, n_orphan = orphan_some([g.pick(checkin_ids) for _ in range(n)], 0.03)
    cols["feedback"] = [
        {
            "_id": g.oid(),
            "checkin_id": fb_checkins[i],
            "rating": g.rng.randint(1, 5),
            "would_return": g.rng.random() > 0.2,
            "submitted_at": g.date(),
        }
        for i in range(n)
    ]
    refs.append(_ref("feedback", "checkin_id", "checkins", "one-to-many", 1 - n_orphan / n, 1.0))
    hazards.append(
        Hazard(
            id="ORPHAN:feedback.checkin_id",
            type="ORPHAN",
            severity="medium",
            collection="feedback",
            path="checkin_id",
            reference_id="feedback.checkin_id->checkins",
            count=n_orphan,
            ratio=round(n_orphan / n, 4),
            guidance="About 3% of feedback rows reference deleted check-ins: inner joins silently drop them.",
        )
    )

    # seating_charts -> events, organizers via `organizer` (NAMING_DRIFT); sections[] + section_index
    n = SIZES["seating_charts"]
    charts = []
    for i in range(n):
        sections = [
            {"label": f"section {j}", "seats": g.rng.randint(20, 400)}
            for j in range(g.rng.randint(2, 6))
        ]
        charts.append(
            {
                "_id": g.oid(),
                "event_id": g.pick(event_ids),
                "organizer": g.pick(organizer_ids),
                "title": f"Seating chart {i}",
                "sections": sections,
                "section_index": g.rng.randrange(len(sections)),
            }
        )
    cols["seating_charts"] = charts
    refs.append(_ref("seating_charts", "event_id", "events", "one-to-many", 1.0, 1.0))
    refs.append(_ref("seating_charts", "organizer", "organizers", "one-to-many", 1.0, 1.0))
    hazards.append(
        Hazard(
            id="NAMING_DRIFT:organizers",
            type="NAMING_DRIFT",
            severity="medium",
            collection="organizers",
            reference_id=None,
            count=2,
            ratio=0.0,
            guidance="organizers is referenced as organizer_id and as organizer: query both names.",
            aliases=["organizer", "organizer_id"],
        )
    )
    hazards.append(
        Hazard(
            id="ARRAY_INDEX:seating_charts.section_index",
            type="ARRAY_INDEX",
            severity="medium",
            collection="seating_charts",
            path="section_index",
            count=n,
            ratio=1.0,
            guidance="section_index is a position in sections[], not a document reference.",
        )
    )

    # email_logs: nothing references it, it references nothing
    cols["email_logs"] = [
        {
            "_id": g.oid(),
            "template": g.pick(["receipt", "reminder", "refund", "survey"]),
            "delivery": g.pick(["sent", "bounced", "opened"]),
            "recipient": f"guest{i}@example.test",
            "ts": g.date(),
        }
        for i in range(SIZES["email_logs"])
    ]

    return cols, GroundTruth(references=refs, hazards=hazards)


def _dump(obj: Any) -> str:
    return json_util.dumps(obj, indent=2, json_options=json_util.RELAXED_JSON_OPTIONS) + "\n"


def generate(out_dir: Path, seed: int = 42) -> GroundTruth:
    """Write 10 collections to out_dir/collections/ and ground_truth.json to out_dir; return the ground truth.

    Plants 14 confirmed references and exactly these 6 hazards:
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
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else SAMPLE_DIR
    generate(target)
    print(f"wrote fixtures to {target}")
