"""Tests for seams.infer. Synthetic inputs only; no network, no MongoDB server."""

from __future__ import annotations

from pathlib import Path

import pytest
from unittest.mock import MagicMock

from bson import ObjectId

from seams.fixtures import SAMPLE_DIR, load_ground_truth
from seams.infer import JsonIdResolver, MongoIdResolver, infer_references
from seams.models import CollectionProfile, FieldProfile
from seams.profile import profile_json_dir

FIXTURES = SAMPLE_DIR


def _hex(n: int) -> str:
    return f"{n:024x}"


class DictResolver:
    def __init__(self, ids: dict[str, set[str]]) -> None:
        self.ids = ids
        self.calls: list[str] = []

    def resolve(self, collection, values):
        self.calls.append(collection)
        return {v for v in values if str(v) in self.ids.get(collection, set())}


def _oid_field(coll: str, path: str, ns: list[int], *, array: bool = False, strs: int = 0) -> FieldProfile:
    vals = [_hex(n) for n in ns]
    vtypes = ["objectId"] * (len(vals) - strs) + ["string"] * strs
    counts = {"objectId": len(vals) - strs, "string": strs}
    return FieldProfile(
        collection=coll, path=path, types={"array": 1} if array else counts, presence=1.0,
        is_array=array, element_types=counts if array else {}, values=vals, value_types=vtypes,
    )


def _cp(name: str, fields: list[FieldProfile], n_docs: int = 100) -> CollectionProfile:
    return CollectionProfile(name=name, doc_count=n_docs, sampled=n_docs, fields=fields,
                             id_values=[_hex(1000 + i) for i in range(3)])


def _by_id(refs):
    return {r.id: r for r in refs}


def test_named_full_overlap_is_confirmed() -> None:
    profiles = [_cp("clients", []), _cp("projects", [_oid_field("projects", "client_id", [1, 2, 3])])]
    res = DictResolver({"clients": {_hex(1), _hex(2), _hex(3)}})
    (ref,) = infer_references(profiles, res)
    assert ref.id == "projects.client_id->clients"
    assert ref.cls == "confirmed" and ref.confidence == 1.0
    assert ref.name_match and ref.type_match and ref.overlap == 1.0
    assert ref.cardinality == "one-to-many"
    assert ref.evidence[0].kind == "data"


def test_stem_variants_singular_plural_camel_and_ids() -> None:
    fields = [
        _oid_field("a", "clientId", [1]),
        _oid_field("a", "client_ids", [1], array=True),
        _oid_field("a", "clientRef", [1]),
        _oid_field("a", "client_ref", [1]),
        _oid_field("a", "clientIds", [1], array=True),
    ]
    profiles = [_cp("clients", []), _cp("a", fields)]
    refs = infer_references(profiles, DictResolver({"clients": {_hex(1)}}))
    assert {r.source_path for r in refs} == {"clientId", "client_ids", "clientRef", "client_ref", "clientIds"}
    assert all(r.target_collection == "clients" and r.name_match for r in refs)
    assert _by_id(refs)["a.client_ids->clients"].cardinality == "many-to-many"


def test_x_id_and_x_ids_same_stem() -> None:
    profiles = [
        _cp("workflow_runs", []),
        _cp("b", [_oid_field("b", "run_id", [1]), _oid_field("b", "run_ids", [1], array=True)]),
    ]
    refs = infer_references(profiles, DictResolver({"workflow_runs": {_hex(1)}}))
    assert {r.target_collection for r in refs} == {"workflow_runs"} and len(refs) == 2


def test_token_match_prefers_collection_with_overlap() -> None:
    profiles = [
        _cp("workflow_runs", []), _cp("workflow_run_nodes", []),
        _cp("c", [_oid_field("c", "run_id", [1, 2])]),
    ]
    res = DictResolver({"workflow_runs": {_hex(1), _hex(2)}, "workflow_run_nodes": {_hex(9)}})
    (ref,) = infer_references(profiles, res)
    assert ref.target_collection == "workflow_runs"


def test_hex_values_without_name_hint() -> None:
    profiles = [_cp("users", []), _cp("d", [_oid_field("d", "owner", [1, 2])])]
    (ref,) = infer_references(profiles, DictResolver({"users": {_hex(1), _hex(2)}}))
    assert ref.target_collection == "users" and not ref.name_match
    assert ref.cls == "probable"   # 0.6 + 0.15, never confirmed without a name


def test_bare_stem_with_hex_values_counts_as_name_match() -> None:
    profiles = [_cp("clients", []), _cp("s", [_oid_field("s", "client", [1])])]
    (ref,) = infer_references(profiles, DictResolver({"clients": {_hex(1)}}))
    assert ref.name_match and ref.cls == "confirmed"


def test_named_low_overlap_stays_weak() -> None:
    profiles = [_cp("clients", []), _cp("p", [_oid_field("p", "client_id", list(range(1, 11)))])]
    (ref,) = infer_references(profiles, DictResolver({"clients": {_hex(1)}}))   # 10%
    assert ref.cls == "weak" and ref.overlap == 0.1


def test_named_just_under_threshold_is_weak_even_if_score_is_probable() -> None:
    profiles = [_cp("clients", []), _cp("p", [_oid_field("p", "client_id", list(range(1, 101)))])]
    (ref,) = infer_references(profiles, DictResolver({"clients": {_hex(n) for n in range(1, 20)}}))  # 19%
    assert ref.confidence >= 0.5 and ref.cls == "weak"


def test_named_zero_overlap_kept_weak() -> None:
    profiles = [_cp("clients", []), _cp("p", [_oid_field("p", "client_id", [1])])]
    (ref,) = infer_references(profiles, DictResolver({}))
    assert ref.cls == "weak" and ref.overlap == 0.0


def test_unnamed_low_overlap_dropped_and_non_candidates_ignored() -> None:
    plain = FieldProfile("p", "name", {"string": 3}, 1.0, values=["a", "b"], value_types=["string"] * 2)
    unnamed = _oid_field("p", "thing", list(range(1, 11)))
    profiles = [_cp("clients", []), _cp("p", [plain, unnamed])]
    assert infer_references(profiles, DictResolver({"clients": {_hex(1)}})) == []  # 10%, no name


def test_mixed_types_reduce_type_consistency() -> None:
    f = _oid_field("p", "client_id", list(range(1, 11)), strs=3)
    profiles = [_cp("clients", []), _cp("p", [f])]
    (ref,) = infer_references(profiles, DictResolver({"clients": {_hex(n) for n in range(1, 11)}}))
    assert ref.type_match is False
    assert ref.confidence == round(0.6 + 0.25 + 0.15 * 0.7, 4)


def test_one_to_one_when_unique_and_fully_sampled() -> None:
    ns = list(range(1, 21))
    profiles = [_cp("clients", []), _cp("p", [_oid_field("p", "client_id", ns)], n_docs=20)]
    (ref,) = infer_references(profiles, DictResolver({"clients": {_hex(n) for n in ns}}))
    assert ref.cardinality == "one-to-one"


def test_resolver_called_once_per_target() -> None:
    res = DictResolver({"clients": {_hex(1)}})
    infer_references([_cp("clients", []), _cp("p", [_oid_field("p", "client_id", [1])])], res)
    assert res.calls == ["clients"]


def test_code_hits_bonus_capped() -> None:
    profiles = [_cp("clients", []), _cp("p", [_oid_field("p", "owner_ref", [1, 2], strs=1)])]
    res = DictResolver({"clients": {_hex(1), _hex(2)}})
    (before,) = infer_references(profiles, res)
    (after,) = infer_references(profiles, res, code_hits={before.id: 0.1})
    assert before.confidence < after.confidence <= 1.0 or after.confidence == 1.0


def test_json_resolver(tmp_path: Path) -> None:
    (tmp_path / "clients.json").write_text('[{"_id": {"$oid": "%s"}}, {"_id": "plain"}]' % _hex(5))
    r = JsonIdResolver(tmp_path)
    assert r.resolve("clients", [_hex(5).upper(), _hex(6), "plain"]) == {_hex(5).upper(), "plain"}
    assert r.resolve("missing", [_hex(5)]) == set()


def test_mongo_resolver_batches_and_coerces() -> None:
    db = MagicMock()
    seen: list[list] = []

    def find(query, proj):
        probes = query["_id"]["$in"]
        seen.append(probes)
        return [{"_id": p} for p in probes if isinstance(p, ObjectId) and int(str(p), 16) % 2 == 0]

    db.__getitem__.return_value.find.side_effect = find
    values = [_hex(i) for i in range(1, 451)]
    hits = MongoIdResolver(db).resolve("clients", values)
    assert len(seen) == 3                                  # 450 values -> 200, 200, 50
    assert any(isinstance(p, ObjectId) for p in seen[0])   # hex coerced
    assert hits == {_hex(i) for i in range(2, 451, 2)}


def test_fixtures_ground_truth_recovered() -> None:
    truth = load_ground_truth(FIXTURES / "ground_truth.json")
    profiles = profile_json_dir(FIXTURES / "collections")
    refs = _by_id(infer_references(profiles, JsonIdResolver(FIXTURES / "collections")))
    for t in truth.references:
        assert t.id in refs, f"missed {t.id}"
        assert refs[t.id].cls in ("confirmed", "probable"), (t.id, refs[t.id])
    truth_ids = {t.id for t in truth.references}
    false_confirmed = [r.id for r in refs.values() if r.cls == "confirmed" and r.id not in truth_ids]
    assert len(false_confirmed) <= 1, false_confirmed


@pytest.mark.parametrize("field,collection", [
    ("movie_id", "movies"), ("course_id", "courses"), ("category_id", "categories"),
    ("purchaseId", "purchases"), ("status_id", "statuses"), ("address_id", "addresses"),
    ("person_id", "people"), ("child_id", "children"), ("analysis_id", "analyses"),
])
def test_irregular_plurals_still_name_match(field: str, collection: str) -> None:
    profiles = [_cp(collection, []), _cp("a", [_oid_field("a", field, [1])])]
    refs = infer_references(profiles, DictResolver({collection: {_hex(1)}}))
    assert [(r.target_collection, r.name_match, r.cls) for r in refs] == [(collection, True, "confirmed")]


@pytest.mark.parametrize(("field", "collection"), [
    ("shipping_address_id", "addresses"),
    ("billing_user_id", "users"),
    ("assignedAgentId", "agents"),
    ("owner_user_ids", "users"),
])
def test_role_qualified_stem_name_matches(field: str, collection: str) -> None:
    # The stem ends with the whole collection name: a role prefix, not a different entity.
    profiles = [_cp(collection, []), _cp("src", [_oid_field("src", field, [1, 2])])]
    (ref,) = infer_references(profiles, DictResolver({collection: {_hex(1), _hex(2)}}))
    assert ref.target_collection == collection and ref.name_match and ref.cls == "confirmed"


def test_exact_name_beats_role_qualified_match_on_equal_overlap() -> None:
    profiles = [
        _cp("addresses", []), _cp("shipping_addresses", []),
        _cp("orders", [_oid_field("orders", "shipping_address_id", [1])]),
    ]
    res = DictResolver({"addresses": {_hex(1)}, "shipping_addresses": {_hex(1)}})
    (ref,) = infer_references(profiles, res)
    assert ref.target_collection == "shipping_addresses"


def test_role_prefix_alone_is_not_a_name_match() -> None:
    # shipping_address_id names an address, not a shipment.
    profiles = [_cp("shipments", []), _cp("orders", [_oid_field("orders", "shipping_address_id", [1])])]
    refs = infer_references(profiles, DictResolver({"shipments": {_hex(1)}}))
    assert all(not r.name_match for r in refs)
