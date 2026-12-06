"""Tests for seams.profile. Synthetic inputs only; no network, no MongoDB server."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from bson import ObjectId

from seams import profile
from seams.profile import profile_json_dir, profile_mongo

OID_A = "5f1d7f3e8a1b2c3d4e5f6a7b"
OID_B = "5f1d7f3e8a1b2c3d4e5f6a7c"
HEX = "aaaaaaaaaaaaaaaaaaaaaaaa"


def _write(tmp_path: Path, name: str, docs: list[dict]) -> None:
    (tmp_path / f"{name}.json").write_text(json.dumps(docs))


def _field(cp, path):
    return next(f for f in cp.fields if f.path == path)


def _sample_docs() -> list[dict]:
    return [
        {"_id": {"$oid": OID_A}, "client_id": {"$oid": OID_B}, "n": 1, "big": {"$numberLong": "5"},
         "meta": {"owner_id": HEX}, "run_ids": [{"$oid": OID_A}, {"$oid": OID_B}],
         "at": {"$date": "2024-01-01T00:00:00Z"}, "tags": ["x", 3]},
        {"_id": {"$oid": OID_B}, "client_id": HEX, "n": 2.5, "note": None,
         "shots": [{"id": 1}, {"id": 2}]},
    ]


def test_json_dir_types_presence_and_nesting(tmp_path: Path) -> None:
    _write(tmp_path, "runs", _sample_docs())
    (cp,) = profile_json_dir(tmp_path)
    assert cp.name == "runs" and cp.doc_count == 2 and cp.sampled == 2
    assert _field(cp, "client_id").types == {"objectId": 1, "string": 1}
    assert _field(cp, "n").types == {"int": 1, "double": 1}
    assert _field(cp, "big").types == {"long": 1}
    assert _field(cp, "at").types == {"date": 1}
    assert _field(cp, "note").types == {"null": 1}
    assert _field(cp, "meta").types == {"object": 1}
    assert _field(cp, "meta.owner_id").presence == 0.5
    assert _field(cp, "client_id").presence == 1.0


def test_json_dir_arrays(tmp_path: Path) -> None:
    _write(tmp_path, "runs", _sample_docs())
    (cp,) = profile_json_dir(tmp_path)
    run_ids = _field(cp, "run_ids")
    assert run_ids.is_array and run_ids.types == {"array": 1}
    assert run_ids.element_types == {"objectId": 2}
    assert run_ids.values == [OID_A, OID_B] and run_ids.value_types == ["objectId"] * 2
    assert _field(cp, "tags").element_types == {"string": 1, "int": 1}
    shot_id = _field(cp, "shots.id")
    assert shot_id.is_array and shot_id.presence == 0.5
    assert not _field(cp, "n").is_array
    assert run_ids.avg_array_length == 2.0 and shot_id.avg_array_length == 2.0
    assert _field(cp, "n").avg_array_length == 0.0


def test_values_and_id_values(tmp_path: Path) -> None:
    _write(tmp_path, "runs", _sample_docs())
    (cp,) = profile_json_dir(tmp_path)
    assert sorted(cp.id_values) == [OID_A, OID_B]
    client = _field(cp, "client_id")
    assert dict(zip(client.values, client.value_types)) == {OID_B: "objectId", HEX: "string"}


def test_values_capped_and_prefer_hex(tmp_path: Path) -> None:
    docs = [{"_id": i, "ref": f"name{i}"} for i in range(1100)]
    docs += [{"_id": 1000 + i, "ref": f"{i:024x}"} for i in range(5)]
    _write(tmp_path, "c", docs)
    (cp,) = profile_json_dir(tmp_path, sample=2000)
    ref = _field(cp, "ref")
    assert len(ref.values) == len(ref.value_types) == len(ref.value_counts) == 1000
    assert sum(1 for v in ref.values if len(v) == 24) == 5  # hex strings never crowded out


def test_sampling_is_deterministic_and_capped(tmp_path: Path) -> None:
    _write(tmp_path, "c", [{"_id": i} for i in range(100)])
    a = profile_json_dir(tmp_path, sample=10, seed=7)[0]
    b = profile_json_dir(tmp_path, sample=10, seed=7)[0]
    c = profile_json_dir(tmp_path, sample=10, seed=8)[0]
    assert a.doc_count == 100 and a.sampled == 10
    assert a.id_values == b.id_values != c.id_values


def test_json_dir_multiple_collections_sorted(tmp_path: Path) -> None:
    _write(tmp_path, "b", [{"_id": 1}])
    _write(tmp_path, "a", [{"_id": 1}])
    (tmp_path / "notes.txt").write_text("ignored")
    assert [c.name for c in profile_json_dir(tmp_path)] == ["a", "b"]


def test_profile_mongo_mocked() -> None:
    docs = [
        {"_id": ObjectId(OID_A), "client_id": ObjectId(OID_B), "tags": ["a"]},
        {"_id": ObjectId(OID_B), "client_id": HEX},
    ]
    coll = MagicMock()
    coll.count_documents.return_value = 50
    coll.aggregate.return_value = iter(docs)
    database = MagicMock()
    database.list_collection_names.return_value = ["system.views", "runs"]
    database.__getitem__.side_effect = lambda n: coll
    client = MagicMock()
    client.__getitem__.return_value = database
    with patch.object(profile, "MongoClient", return_value=client) as mc:
        (cp,) = profile_mongo("mongodb://localhost", "db", sample=2)
    mc.assert_called_once_with("mongodb://localhost")
    assert cp.name == "runs" and cp.doc_count == 50 and cp.sampled == 2
    assert cp.id_values == [OID_A, OID_B]
    assert _field(cp, "client_id").types == {"objectId": 1, "string": 1}
    assert _field(cp, "tags").is_array
    assert coll.aggregate.call_args.args[0] == [{"$sample": {"size": 2}}]
    assert coll.aggregate.call_args.kwargs["batchSize"] == profile.BATCH_SIZE
    coll.insert_one.assert_not_called()
    client.close.assert_called_once()


def test_load_json_docs_reads_every_mongoexport_layout(tmp_path: Path) -> None:
    from seams.profile import load_json_docs

    oid = '{"$oid": "65a1b2c3d4e5f60718293a4b"}'
    (tmp_path / "array.json").write_text(f'[{{"_id": {oid}}}, {{"_id": 2}}]')
    (tmp_path / "lines.json").write_text(f'{{"_id": {oid}}}\n\n{{"_id": 2}}\n')
    (tmp_path / "one.json").write_text(f'{{"_id": {oid}}}')
    (tmp_path / "empty.json").write_text("")
    array = load_json_docs(tmp_path / "array.json")
    assert load_json_docs(tmp_path / "lines.json") == array
    assert str(array[0]["_id"]) == "65a1b2c3d4e5f60718293a4b"
    assert load_json_docs(tmp_path / "one.json") == array[:1]
    assert load_json_docs(tmp_path / "empty.json") == []


def test_load_json_docs_names_the_bad_line(tmp_path: Path) -> None:
    from seams.profile import ExportFormatError, load_json_docs

    (tmp_path / "bad.json").write_text('{"_id": 1}\n{"_id": \n')
    with pytest.raises(ExportFormatError, match="line 2"):
        load_json_docs(tmp_path / "bad.json")
