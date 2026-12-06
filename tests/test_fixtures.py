from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from bson import ObjectId, json_util

from seams.fixtures import SAMPLE_DIR, SIZES, generate, load_ground_truth


@pytest.fixture(scope="module")
def fx(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Any]:
    out = tmp_path_factory.mktemp("fx")
    return out, generate(out)


def _load(d: Path, name: str) -> list[dict[str, Any]]:
    return json_util.loads((d / "collections" / f"{name}.json").read_text())


def test_same_seed_is_byte_identical(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    generate(a, seed=7)
    generate(b, seed=7)
    names = sorted(str(p.relative_to(a)) for p in a.rglob("*.json"))
    assert names == sorted(str(p.relative_to(b)) for p in b.rglob("*.json"))
    for n in names:
        assert (a / n).read_bytes() == (b / n).read_bytes(), n


def test_different_seed_differs(tmp_path: Path) -> None:
    generate(tmp_path / "a", seed=1)
    generate(tmp_path / "b", seed=2)
    assert (tmp_path / "a/collections/hosts.json").read_bytes() != (tmp_path / "b/collections/hosts.json").read_bytes()


def test_collections_and_sizes(fx: tuple[Path, Any]) -> None:
    d, _ = fx
    assert len(SIZES) == 10
    for name, n in SIZES.items():
        docs = _load(d, name)
        assert len(docs) == n and 200 <= n <= 500
        assert all(isinstance(x["_id"], ObjectId) for x in docs)


def test_hazard_and_reference_inventory(fx: tuple[Path, Any]) -> None:
    _, truth = fx
    assert len(truth.references) == 14
    assert all(r.cls == "confirmed" for r in truth.references)
    assert Counter(h.type for h in truth.hazards) == {
        "MIXED_TYPE": 2, "ORPHAN": 2, "NAMING_DRIFT": 1, "ARRAY_INDEX": 1,
    }


def test_ground_truth_roundtrip(fx: tuple[Path, Any]) -> None:
    d, truth = fx
    assert load_ground_truth(d / "ground_truth.json") == truth


def test_mixed_type_counts_match_files(fx: tuple[Path, Any]) -> None:
    d, truth = fx
    haz = {h.id: h for h in truth.hazards}
    ids = {x["_id"] for x in _load(d, "sessions")}

    vals = [v for a in _load(d, "tickets") for v in a["session_ids"]]
    strs = [v for v in vals if isinstance(v, str)]
    h = haz["MIXED_TYPE:tickets.session_ids"]
    assert h.count == len(strs) and h.ratio == pytest.approx(len(strs) / len(vals), abs=1e-4)
    assert 0.11 < h.ratio < 0.13
    assert all(ObjectId(s) in ids for s in strs)  # strings still resolve

    pvals = [p["organizer_id"] for p in _load(d, "events")]
    h = haz["MIXED_TYPE:events.organizer_id"]
    assert h.count == sum(isinstance(v, str) for v in pvals)
    assert h.count > 0.01 * len(pvals)


def test_orphan_counts_match_files(fx: tuple[Path, Any]) -> None:
    d, truth = fx
    haz = {h.id: h for h in truth.hazards}
    cases = [
        ("ORPHAN:feedback.checkin_id", "feedback", "checkin_id", "checkins"),
        ("ORPHAN:orders.organizer_id", "orders", "organizer_id", "organizers"),
    ]
    for hid, src, path, tgt in cases:
        targets = {x["_id"] for x in _load(d, tgt)}
        rows = _load(d, src)
        missing = sum(r[path] not in targets for r in rows)
        assert haz[hid].count == missing
        assert haz[hid].ratio == pytest.approx(missing / len(rows), abs=1e-4)
    assert haz["ORPHAN:feedback.checkin_id"].ratio == pytest.approx(0.03, abs=0.005)


def test_references_resolve_per_overlap(fx: tuple[Path, Any]) -> None:
    d, truth = fx
    for r in truth.references:
        targets = {x["_id"] for x in _load(d, r.target_collection)}
        vals: list[Any] = []
        for row in _load(d, r.source_collection):
            v = row[r.source_path]
            vals.extend(v if isinstance(v, list) else [v])
        vals = [ObjectId(v) if isinstance(v, str) else v for v in vals]
        hit = sum(v in targets for v in vals) / len(vals)
        assert hit == pytest.approx(r.overlap, abs=1e-3), r.id


def test_naming_drift_and_array_index(fx: tuple[Path, Any]) -> None:
    d, truth = fx
    drift = next(h for h in truth.hazards if h.type == "NAMING_DRIFT")
    names = {r.source_path for r in truth.references if r.target_collection == drift.collection}
    assert set(drift.aliases) == names
    boards = _load(d, "seating_charts")
    assert all(isinstance(b["sections"], list) and 0 <= b["section_index"] < len(b["sections"]) for b in boards)


def test_email_logs_unreferenced(fx: tuple[Path, Any]) -> None:
    _, truth = fx
    assert all("email_logs" not in (r.source_collection, r.target_collection) for r in truth.references)


def test_committed_fixtures_match_generator(tmp_path: Path) -> None:
    committed = SAMPLE_DIR
    generate(tmp_path)
    files = sorted(tmp_path.rglob("*.json"))
    assert len(files) == 11
    for p in files:
        rel = p.relative_to(tmp_path)
        assert (committed / rel).read_bytes() == p.read_bytes(), str(rel)


def test_checkins_scan_a_ticket_at_one_of_its_sessions(fx: tuple[Path, Any]) -> None:
    d, _ = fx
    tickets = {t["_id"]: {str(s) for s in t["session_ids"]} for t in _load(d, "tickets")}
    for c in _load(d, "checkins"):
        assert isinstance(c["ticket_id"], ObjectId)
        assert str(c["session_id"]) in tickets[c["ticket_id"]]
