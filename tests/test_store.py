"""Store tests: ScanResults are built by hand, no fixtures module, no MongoDB."""

from __future__ import annotations

import pytest
import relate

from seams.models import (
    CollectionProfile, Evidence, FieldProfile, Hazard, Reference, ScanResult,
)
from seams.store import explain_collection, find_join_path, list_hazards, write_scan

NAMES = ["batch_jobs", "batch_assets", "workflow_runs", "workflow_run_nodes", "workflow_qc_results"]

# (source, source_path, target, confidence)
EDGES = [
    ("batch_assets", "batch_id", "batch_jobs", 0.98),
    ("batch_assets", "run_ids", "workflow_runs", 0.95),
    ("workflow_run_nodes", "run_id", "workflow_runs", 0.99),
    ("workflow_qc_results", "node_id", "workflow_run_nodes", 0.91),
    ("batch_jobs", "shortcut_id", "workflow_qc_results", 0.30),  # weak 1-hop shortcut
]


def _ref(src: str, path: str, tgt: str, conf: float) -> Reference:
    cls = "confirmed" if conf >= 0.8 else "probable" if conf >= 0.5 else "weak"
    r = Reference(
        id=f"{src}.{path}->{tgt}", source_collection=src, source_path=path,
        target_collection=tgt, confidence=conf, overlap=conf, name_match=True,
        type_match=True, cardinality="one-to-many", cls=cls,
    )
    return r


def make_scan(route_confidence: float | None = None) -> ScanResult:
    """route_confidence, if given, overrides every non-weak edge's confidence."""
    colls = []
    for n in NAMES:
        fields = [FieldProfile(collection=n, path="_id", types={"objectId": 100}, presence=1.0)]
        fields += [
            FieldProfile(
                collection=s, path=p, types={"string": 12, "objectId": 88},
                presence=0.9, is_array=(p == "run_ids"),
            )
            for s, p, _, _ in EDGES if s == n
        ]
        colls.append(CollectionProfile(name=n, doc_count=1000, sampled=100, fields=fields))
    refs = [
        _ref(s, p, t, c if route_confidence is None or c < 0.5 else route_confidence)
        for s, p, t, c in EDGES
    ]
    refs[0].evidence.append(Evidence(id="ev1", kind="code", file="app.py", line=7, snippet="x"))
    refs[1].evidence.append(Evidence(id="ev2", kind="data", hit_ratio=0.95))
    hazards = [
        Hazard(id="MIXED_TYPE:batch_assets.run_ids", type="MIXED_TYPE", severity="medium",
               collection="batch_assets", path="run_ids", count=12, ratio=0.12, guidance="cast"),
        Hazard(id="ORPHAN:batch_assets.batch_id", type="ORPHAN", severity="high",
               collection="batch_assets", path="batch_id", reference_id=refs[0].id,
               count=20, ratio=0.2, guidance="filter"),
        Hazard(id="NAMING_DRIFT:workflow_runs", type="NAMING_DRIFT", severity="low",
               collection="workflow_runs", aliases=["run_id", "runId"]),
    ]
    return ScanResult(source="fixtures/x", scanned_at="2026-12-05T10:00:00Z", sample_size=100,
                      collections=colls, references=refs, hazards=hazards, duration_ms=5)


@pytest.fixture
def store(tmp_path):
    path = tmp_path / "seams.rl"
    write_scan(path, make_scan())
    return path


def q(path, query, params=None):
    con = relate.connect(str(path), read_only=True)
    try:
        return con.execute(query, params or {}).fetchall()
    finally:
        con.close()


def test_write_scan_graph_shape(store):
    assert q(store, "MATCH (s:Scan) RETURN s.source AS s, s.collections AS c")[0]["c"] == NAMES
    assert q(store, "MATCH (:Scan)-[:PRODUCED]->(c) RETURN count(c) AS n")[0]["n"] == 5
    assert q(store, "MATCH (:Collection)-[:HAS_FIELD]->(f) RETURN count(f) AS n")[0]["n"] == 10
    assert q(store, "MATCH (r:Reference)-[:FROM]->(:Field) RETURN count(r) AS n")[0]["n"] == 5
    assert q(store, "MATCH (r:Reference)-[:TO]->(:Collection) RETURN count(r) AS n")[0]["n"] == 5
    assert q(store, "MATCH (:Reference)-[:EVIDENCED_BY]->(e) RETURN count(e) AS n")[0]["n"] == 2
    assert q(store, "MATCH (:Hazard)-[:ON_FIELD]->(:Field) RETURN count(*) AS n")[0]["n"] == 2
    assert q(store, "MATCH (:Hazard)-[:ON_REFERENCE]->(:Reference) RETURN count(*) AS n")[0]["n"] == 1
    # every reference, weak included, is denormalised into JOINS with its class
    assert q(store, "MATCH ()-[j:JOINS]->() RETURN count(j) AS n")[0]["n"] == 5
    assert q(store, "MATCH ()-[j:JOINS {class: 'weak'}]->() RETURN count(j) AS n")[0]["n"] == 1
    assert q(store, "MATCH (r:Reference) WHERE r.class = 'weak' RETURN count(r) AS n")[0]["n"] == 1


def test_field_type_histogram_is_parallel_lists(store):
    f = q(store, "MATCH (f:Field {key: 'batch_assets.run_ids'}) "
                 "RETURN f.type_names AS n, f.type_counts AS c, f.is_array AS a")[0]
    assert f["n"] == ["objectId", "string"]
    assert f["c"] == [88, 12]
    assert f["a"] is True


def test_write_scan_replaces_previous_contents(tmp_path):
    path = tmp_path / "s.rl"
    write_scan(path, make_scan())
    second = ScanResult(source="other", scanned_at="2026-12-06T00:00:00Z", sample_size=1,
                        collections=[CollectionProfile(name="only", doc_count=1, sampled=1)])
    write_scan(path, second)
    assert [r["name"] for r in q(path, "MATCH (c:Collection) RETURN c.name AS name")] == ["only"]
    assert q(path, "MATCH (s:Scan) RETURN count(s) AS n")[0]["n"] == 1
    assert list_hazards(path) == []


def test_write_scan_closes_connection(tmp_path):
    path = tmp_path / "s.rl"
    write_scan(path, make_scan())
    write_scan(path, make_scan())  # would raise "storage locked" if a connection leaked
    list_hazards(path)
    write_scan(path, make_scan())


def test_find_join_path_prefers_confident_route_over_weak_shortcut(store):
    p = find_join_path(store, "batch_jobs", "workflow_qc_results")
    assert p is not None
    assert [p.start] + [s.to_collection for s in p.steps] == [
        "batch_jobs", "batch_assets", "workflow_runs", "workflow_run_nodes", "workflow_qc_results",
    ]
    assert p.cost == pytest.approx(0.02 + 0.05 + 0.01 + 0.09)
    assert len(p.steps) == 4


def test_find_join_path_swaps_fields_when_walking_backwards(store):
    p = find_join_path(store, "batch_jobs", "workflow_runs")
    first, second = p.steps
    # batch_assets.batch_id -> batch_jobs._id, walked from batch_jobs: backwards
    assert (first.from_collection, first.to_collection) == ("batch_jobs", "batch_assets")
    assert (first.local_field, first.foreign_field) == ("_id", "batch_id")
    # batch_assets.run_ids -> workflow_runs._id, walked forwards
    assert (second.from_collection, second.to_collection) == ("batch_assets", "workflow_runs")
    assert (second.local_field, second.foreign_field) == ("run_ids", "_id")
    assert first.reference_id == "batch_assets.batch_id->batch_jobs"


def test_find_join_path_attaches_hazards_to_steps(store):
    p = find_join_path(store, "batch_jobs", "workflow_runs")
    assert p.steps[0].hazards == ["ORPHAN"]
    assert p.steps[1].hazards == ["MIXED_TYPE"]


def test_find_join_path_include_weak_takes_shortcut(tmp_path):
    # Four probable hops (0.55 each) cost 1.80; the weak shortcut (0.30) costs 0.70.
    path = tmp_path / "mediocre.rl"
    write_scan(path, make_scan(route_confidence=0.55))
    by_default = find_join_path(path, "batch_jobs", "workflow_qc_results")
    assert len(by_default.steps) == 4
    assert by_default.cost == pytest.approx(1.80)

    p = find_join_path(path, "batch_jobs", "workflow_qc_results", include_weak=True)
    assert len(p.steps) == 1
    step = p.steps[0]
    assert (step.from_collection, step.to_collection) == ("batch_jobs", "workflow_qc_results")
    assert (step.local_field, step.foreign_field) == ("shortcut_id", "_id")
    assert p.cost == pytest.approx(0.70)


def test_find_join_path_weak_loses_by_default(store):
    p = find_join_path(store, "batch_jobs", "workflow_qc_results")
    assert len(p.steps) == 4
    assert all(s.confidence >= 0.5 for s in p.steps)
    # the weak edge is the only 1-hop route, so it is unreachable by default
    assert find_join_path(store, "batch_jobs", "workflow_qc_results", max_hops=1) is None


def test_find_join_path_respects_max_hops_and_unknowns(store):
    assert find_join_path(store, "batch_jobs", "workflow_qc_results", max_hops=3) is None
    assert find_join_path(store, "batch_jobs", "nope") is None
    same = find_join_path(store, "batch_jobs", "batch_jobs")
    assert same.steps == [] and same.cost == 0.0


def test_list_hazards_orders_by_severity_and_filters(store):
    assert [h.id for h in list_hazards(store)] == [
        "ORPHAN:batch_assets.batch_id",
        "MIXED_TYPE:batch_assets.run_ids",
        "NAMING_DRIFT:workflow_runs",
    ]
    only = list_hazards(store, "NAMING_DRIFT")
    assert len(only) == 1
    assert only[0].aliases == ["run_id", "runId"]
    assert only[0].path is None
    orphan = list_hazards(store, "ORPHAN")[0]
    assert orphan.reference_id == "batch_assets.batch_id->batch_jobs"
    assert orphan.ratio == pytest.approx(0.2)


def test_explain_collection(store):
    e = explain_collection(store, "batch_assets")
    assert e["doc_count"] == 1000
    assert {f["path"] for f in e["fields"]} == {"_id", "batch_id", "run_ids"}
    assert [r["target_collection"] for r in e["outbound"]] == ["batch_jobs", "workflow_runs"]
    assert [r["source_collection"] for r in e["inbound"]] == []
    assert {h["type"] for h in e["hazards"]} == {"ORPHAN", "MIXED_TYPE"}
    runs = explain_collection(store, "workflow_runs")
    assert len(runs["inbound"]) == 2


def test_explain_unknown_collection_raises(store):
    with pytest.raises(KeyError):
        explain_collection(store, "nope")


def test_missing_store_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        list_hazards(tmp_path / "missing.rl")


def test_find_join_paths_returns_candidates_cheapest_first(store):
    from seams.store import find_join_paths

    found = find_join_paths(store, "batch_jobs", "workflow_runs", k=3)
    assert found.paths and found.paths == sorted(found.paths, key=lambda p: p.cost)
    assert found.paths[0].start == "batch_jobs" and found.paths[0].end == "workflow_runs"
    assert not found.ambiguous  # only one non-weak route in this graph


def test_find_join_paths_weak_shortcut_is_a_far_second_not_ambiguous(store):
    from seams.store import find_join_paths

    found = find_join_paths(store, "batch_jobs", "workflow_qc_results", include_weak=True)
    assert len(found.paths) == 2 and not found.ambiguous  # 0.70 against ~0.18


def test_find_join_paths_via_and_meanings(store):
    from seams.store import find_join_paths

    found = find_join_paths(store, "batch_jobs", "workflow_runs", via="batch_assets")
    first, second = found.paths[0].steps
    assert found.via == "batch_assets" and not first.forward and second.forward
    assert first.meaning == "every batch_asset whose batch_id points at the batch_job"
    assert second.meaning == "each batch_asset's workflow_runs"
    assert find_join_paths(store, "batch_jobs", "workflow_runs", via="nope").paths == []


def test_singular_for_meanings_handles_common_plurals() -> None:
    from seams.store import _singular

    words = ["movies", "courses", "categories", "statuses", "addresses", "boxes", "batches",
             "checkins", "feedback", "people", "order_items"]
    assert [_singular(w) for w in words] == ["movie", "course", "category", "status", "address",
                                            "box", "batch", "checkin", "feedback", "person",
                                            "order_item"]


def test_write_scan_leaves_file_untouched_when_graph_unchanged(tmp_path) -> None:
    from seams import FIXTURES_DIR, _run_scan

    store = tmp_path / "s.rl"
    _run_scan(FIXTURES_DIR, None, None, 500, store)
    before = (store.stat().st_ino, store.stat().st_mtime_ns)
    _run_scan(FIXTURES_DIR, None, None, 500, store)
    assert (store.stat().st_ino, store.stat().st_mtime_ns) == before
    assert not list(tmp_path.glob(".*.tmp.rl"))


def _crowded_scan() -> ScanResult:
    """payments -> orders -> users is narrow but has a probable hop (cost 0.25). Three
    zero-cost broad routes (up to a shared product, down to its carts, on to users) are
    cheaper, more than k=2 of them."""
    edges = [("payments", "order_id", "orders", 1.0), ("orders", "customer_id", "users", 0.75),
             ("orders", "product_id", "products", 1.0)]
    for i in range(3):
        edges += [(f"carts{i}", "product_id", "products", 1.0),
                  (f"carts{i}", "user_id", "users", 1.0)]
    names = sorted({e[0] for e in edges} | {e[2] for e in edges})
    colls = [
        CollectionProfile(name=n, doc_count=10, sampled=10, fields=[
            FieldProfile(collection=n, path=p, types={"objectId": 10}, presence=1.0)
            for s, p, _, _ in edges if s == n])
        for n in names
    ]
    return ScanResult(source="test", scanned_at="2026-01-01T00:00:00Z", sample_size=10,
                      collections=colls, references=[_ref(*e) for e in edges], hazards=[])


def test_narrow_path_survives_cheaper_broad_paths(tmp_path):
    from seams.store import find_join_paths, is_broad_path

    store = tmp_path / "crowded.rl"
    write_scan(store, _crowded_scan())
    found = find_join_paths(store, "payments", "users", k=2)
    first = found.paths[0]
    assert [s.to_collection for s in first.steps] == ["orders", "users"]
    assert not is_broad_path(first) and first.cost == pytest.approx(0.25)
    assert found.ambiguous  # cheaper broad routes exist, so no single recommendation
    assert len(found.paths) == 2 and is_broad_path(found.paths[1])
