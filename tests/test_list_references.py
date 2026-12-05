"""list_references tests against a hand-built store."""

from __future__ import annotations

from seams.models import CollectionProfile, Reference, ScanResult
from seams.store import list_references, write_scan


def _store(tmp_path):
    def ref(src: str, path: str, tgt: str, conf: float, cls: str) -> Reference:
        return Reference(id=f"{src}.{path}->{tgt}", source_collection=src, source_path=path,
                         target_collection=tgt, confidence=conf, overlap=conf, name_match=True,
                         type_match=False, cardinality="one-to-many", cls=cls)

    scan = ScanResult(
        source="fixtures/x", scanned_at="2026-12-05T10:00:00Z", sample_size=10,
        collections=[CollectionProfile(name=n, doc_count=5, sampled=5) for n in "abc"],
        references=[
            ref("a", "b_id", "b", 0.7, "probable"),
            ref("b", "c_id", "c", 0.95, "confirmed"),
            ref("a", "c_id", "c", 0.2, "weak"),
        ],
    )
    path = tmp_path / "s.rl"
    write_scan(path, scan)
    return path


def test_list_references_orders_by_confidence_and_roundtrips(tmp_path):
    got = list_references(_store(tmp_path))
    assert [r.id for r in got] == ["b.c_id->c", "a.b_id->b", "a.c_id->c"]
    top = got[0]
    assert (top.source_collection, top.source_path, top.target_collection) == ("b", "c_id", "c")
    assert top.target_key == "_id"
    assert top.cls == "confirmed"
    assert top.confidence == 0.95
    assert top.name_match is True and top.type_match is False
    assert top.cardinality == "one-to-many"


def test_list_references_can_exclude_weak(tmp_path):
    got = list_references(_store(tmp_path), include_weak=False)
    assert {r.cls for r in got} == {"confirmed", "probable"}
