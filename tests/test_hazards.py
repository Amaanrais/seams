"""Tests for seams.hazards. Synthetic inputs only; no network, no MongoDB server."""

from __future__ import annotations

from pathlib import Path

import pytest

from seams import profile
from seams.fixtures import SAMPLE_DIR, load_ground_truth
from seams.hazards import detect_hazards
from seams.models import CollectionProfile, FieldProfile, Reference
from seams.profile import profile_json_dir

FIXTURES = SAMPLE_DIR


def _hex(i: int) -> str:
    return f"{i:024x}"


def _ref(src: str, path: str, target: str, cls: str = "confirmed", conf: float = 0.95) -> Reference:
    return Reference(
        id=f"{src}.{path}->{target}", source_collection=src, source_path=path,
        target_collection=target, confidence=conf, cls=cls,  # type: ignore[arg-type]
    )


def _coll(name: str, fields: list[FieldProfile], n: int = 100, ids: int = 0) -> CollectionProfile:
    return CollectionProfile(
        name=name, doc_count=n, sampled=n, fields=fields, id_values=[_hex(i) for i in range(ids)]
    )


def _ref_field(coll: str, path: str, oid: int, string: int = 0, values: list[str] | None = None,
               array: bool = False) -> FieldProfile:
    types = {"objectId": oid, "string": string}
    vals = values if values is not None else [_hex(i) for i in range(5)]
    return FieldProfile(
        collection=coll, path=path, presence=1.0, is_array=array,
        types={"array": oid + string} if array else types,
        element_types=types if array else {},
        values=vals, value_types=["objectId"] * len(vals),
    )


def _by_type(hazards, t):
    return [h for h in hazards if h.type == t]


def test_mixed_type_flags_string_share_and_severity() -> None:
    src = _coll("a", [_ref_field("a", "b_id", oid=88, string=12)])
    h = _by_type(detect_hazards([src, _coll("b", [], ids=5)], [_ref("a", "b_id", "b")]), "MIXED_TYPE")
    assert len(h) == 1
    assert (h[0].id, h[0].severity, h[0].count, h[0].ratio) == ("MIXED_TYPE:a.b_id", "high", 12, 0.12)
    assert "$toObjectId" in h[0].guidance


def test_mixed_type_medium_and_array_elements() -> None:
    src = _coll("a", [_ref_field("a", "b_ids", oid=190, string=10, array=True)])
    h = _by_type(detect_hazards([src, _coll("b", [], ids=5)], [_ref("a", "b_ids", "b")]), "MIXED_TYPE")
    assert [(x.severity, x.count) for x in h] == [("high", 10)]  # MIXED_TYPE is always high


def test_mixed_type_ignores_noise_and_pure_fields() -> None:
    for oid, string in [(100, 0), (0, 100), (995, 5)]:
        src = _coll("a", [_ref_field("a", "b_id", oid, string)])
        assert not _by_type(detect_hazards([src], [_ref("a", "b_id", "b")]), "MIXED_TYPE")


def test_orphan_complete_values_counts_dangling_distinct() -> None:
    vals = [_hex(i) for i in range(8)] + [_hex(1000), _hex(1001)]   # 2 dangling
    src = _coll("a", [_ref_field("a", "b_id", oid=100, values=vals)])
    h = _by_type(detect_hazards([src, _coll("b", [], ids=8)], [_ref("a", "b_id", "b")]), "ORPHAN")
    assert [(x.id, x.severity, x.count, x.ratio) for x in h] == [("ORPHAN:a.b_id", "medium", 2, 0.02)]


def test_orphan_high_above_ten_percent() -> None:
    vals = [_hex(i) for i in range(5)] + [_hex(1000 + i) for i in range(20)]
    src = _coll("a", [_ref_field("a", "b_id", oid=100, values=vals)])
    h = _by_type(detect_hazards([src, _coll("b", [], ids=5)], [_ref("a", "b_id", "b")]), "ORPHAN")
    assert h[0].severity == "high" and h[0].count == 20


def test_orphan_not_flagged_when_clean_or_target_unknown() -> None:
    src = _coll("a", [_ref_field("a", "b_id", oid=100)])
    assert not _by_type(detect_hazards([src, _coll("b", [], ids=5)], [_ref("a", "b_id", "b")]), "ORPHAN")
    assert not _by_type(detect_hazards([src], [_ref("a", "b_id", "b")]), "ORPHAN")


def test_orphan_truncated_values_extrapolate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(profile, "MAX_VALUES", 10)
    vals = [_hex(i) for i in range(9)] + [_hex(1000)]            # 10 distinct, 1 dangling
    src = _coll("a", [_ref_field("a", "b_id", oid=100, values=vals)])
    h = _by_type(detect_hazards([src, _coll("b", [], ids=9)], [_ref("a", "b_id", "b")]), "ORPHAN")
    assert h[0].ratio == 0.1 and h[0].count == 10


def test_orphan_uses_occurrence_counts() -> None:
    # 3 dangling distinct values occurring 10x each among 100 rows: count is 30, not 3.
    vals = [_hex(i) for i in range(7)] + [_hex(1000 + i) for i in range(3)]
    src = _coll("a", [_ref_field("a", "b_id", oid=100, values=vals)])
    src.fields[0].value_counts = [10] * 10
    h = _by_type(detect_hazards([src, _coll("b", [], ids=7)], [_ref("a", "b_id", "b")]), "ORPHAN")
    assert [(x.count, x.ratio) for x in h] == [(30, 0.3)]


def test_weak_references_are_skipped_for_value_hazards() -> None:
    src = _coll("a", [_ref_field("a", "b_id", oid=80, string=20)])
    found = detect_hazards([src, _coll("b", [], ids=5)], [_ref("a", "b_id", "b", "weak", 0.3)])
    assert not [h for h in found if h.type in ("MIXED_TYPE", "ORPHAN")]


def test_naming_drift_distinct_names() -> None:
    refs = [_ref("a", "client_id", "clients"), _ref("b", "client", "clients"), _ref("c", "owner.client_id", "clients")]
    h = _by_type(detect_hazards([], refs), "NAMING_DRIFT")
    assert len(h) == 1
    assert h[0].id == "NAMING_DRIFT:clients" and h[0].aliases == ["client", "client_id"] and h[0].count == 2
    assert "client_id" in h[0].guidance and "client" in h[0].guidance


def test_naming_drift_treats_id_and_ids_as_same() -> None:
    refs = [_ref("x", "run_id", "runs"), _ref("y", "run_ids", "runs"), _ref("z", "runIds", "runs")]
    refs.append(_ref("w", "runId", "runs"))
    h = _by_type(detect_hazards([], refs), "NAMING_DRIFT")
    assert [x.aliases for x in h] == [["runId", "run_id"]]          # snake vs camel still drifts
    assert not _by_type(detect_hazards([], refs[:2]), "NAMING_DRIFT")


def test_array_index_detected_beside_sibling_array() -> None:
    fields = [
        FieldProfile("s", "shot_index", types={"int": 50}, presence=0.5),
        FieldProfile("s", "shots", types={"array": 100}, presence=1.0, is_array=True),
    ]
    h = _by_type(detect_hazards([CollectionProfile("s", 100, 100, fields)], []), "ARRAY_INDEX")
    assert [(x.id, x.severity, x.count, x.ratio) for x in h] == [("ARRAY_INDEX:s.shot_index", "medium", 50, 0.5)]
    assert "shots[]" in h[0].guidance


def test_array_index_requires_int_and_sibling_array() -> None:
    no_sibling = [FieldProfile("s", "shot_index", types={"int": 10}, presence=1.0)]
    not_int = [
        FieldProfile("s", "shot_index", types={"string": 10}, presence=1.0),
        FieldProfile("s", "shots", types={"array": 10}, presence=1.0, is_array=True),
    ]
    for fields in (no_sibling, not_int):
        assert not _by_type(detect_hazards([CollectionProfile("s", 10, 10, fields)], []), "ARRAY_INDEX")


def test_unreferenced_only_for_isolated_collections() -> None:
    profiles = [_coll("a", []), _coll("b", []), _coll("lonely", [])]
    h = _by_type(detect_hazards(profiles, [_ref("a", "b_id", "b")]), "UNREFERENCED")
    assert [x.id for x in h] == ["UNREFERENCED:lonely"]


def test_low_confidence_only_probable_below_threshold() -> None:
    refs = [
        _ref("a", "x_id", "x", "probable", 0.6),
        _ref("a", "y_id", "y", "confirmed", 0.9),
        _ref("a", "z_id", "z", "weak", 0.3),
    ]
    h = _by_type(detect_hazards([], refs), "LOW_CONFIDENCE")
    assert [(x.id, x.reference_id, x.ratio) for x in h] == [("LOW_CONFIDENCE:a.x_id", "a.x_id->x", 0.6)]


def test_output_is_deterministic_and_sorted() -> None:
    refs = [_ref("a", "x_id", "x", "probable", 0.6), _ref("b", "x", "x", "probable", 0.7)]
    first = detect_hazards([], refs)
    assert first == detect_hazards([], list(reversed(refs)))
    assert [h.id for h in first] == sorted(h.id for h in first)


# ---- integration on the synthetic fixtures ----

@pytest.fixture(scope="module")
def fixture_hazards():
    truth = load_ground_truth(FIXTURES / "ground_truth.json")
    profiles = profile_json_dir(FIXTURES / "collections")
    return truth, detect_hazards(profiles, truth.references)


def test_fixtures_find_all_planted_hazards(fixture_hazards) -> None:
    truth, found = fixture_hazards
    by_id = {h.id: h for h in found}
    for want in truth.hazards:
        got = by_id.get(want.id)
        assert got is not None, f"missing {want.id}"
        assert got.severity == want.severity
        assert got.reference_id == want.reference_id
        assert got.aliases == want.aliases
        assert got.count == pytest.approx(want.count, rel=0.02), want.id
        assert got.ratio == pytest.approx(want.ratio, abs=0.02), want.id


def test_fixtures_no_extra_hazards_of_planted_types(fixture_hazards) -> None:
    truth, found = fixture_hazards
    planted = {h.id for h in truth.hazards}
    checked = {"MIXED_TYPE", "ORPHAN", "NAMING_DRIFT", "ARRAY_INDEX"}
    extra = [h.id for h in found if h.type in checked and h.id not in planted]
    assert extra == []


def test_orphan_uses_overlap_when_target_was_only_sampled() -> None:
    # The target has 20,000 docs but only 500 were sampled, so its sampled ids miss most real
    # targets; the overlap (resolved against the whole collection) is the miss rate to trust.
    src = _coll("a", [_ref_field("a", "b_id", oid=500)], n=50_000)
    src.sampled = 500
    target = CollectionProfile(name="b", doc_count=20_000, sampled=500,
                               id_values=[_hex(9000 + i) for i in range(500)])
    ref = _ref("a", "b_id", "b")
    ref.overlap = 0.82
    h = _by_type(detect_hazards([src, target], [ref]), "ORPHAN")
    assert [(x.severity, x.ratio, x.count) for x in h] == [("high", 0.18, 9000)]


def test_no_orphan_when_sampled_target_fully_resolves() -> None:
    src = _coll("a", [_ref_field("a", "b_id", oid=500)])
    target = CollectionProfile(name="b", doc_count=20_000, sampled=500, id_values=[_hex(9000)])
    ref = _ref("a", "b_id", "b")
    ref.overlap = 1.0
    assert not _by_type(detect_hazards([src, target], [ref]), "ORPHAN")
