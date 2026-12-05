"""DATABASE.md generation and the store additions it relies on, on a hand-built store."""

from __future__ import annotations

import json
import re

import pytest

from seams.context import pick_recipes, write_database_md
from seams.models import CollectionProfile, FieldProfile, Hazard, Reference, ScanResult
from seams.store import find_join_path, read_scan_header, write_scan

# jobs <- assets (batch_id) ; assets.run_ids -> runs ; nodes.run_id -> runs
EDGES = [
    ("assets", "batch_id", "jobs", 0.98),
    ("assets", "run_ids", "runs", 0.95),
    ("nodes", "run_id", "runs", 0.99),
    ("qc", "node_id", "nodes", 0.91),
    ("jobs", "shortcut_id", "qc", 0.30),
]
NAMES = ["jobs", "assets", "runs", "nodes", "qc"]


def _scan() -> ScanResult:
    colls = []
    for n in NAMES:
        fields = [FieldProfile(collection=n, path="_id", types={"objectId": 10}, presence=1.0)]
        fields += [
            FieldProfile(collection=s, path=p, types={"objectId": 8, "string": 2},
                         presence=0.9, is_array=(p == "run_ids"))
            for s, p, _, _ in EDGES if s == n
        ]
        colls.append(CollectionProfile(name=n, doc_count=1000, sampled=10, fields=fields))
    refs = [
        Reference(id=f"{s}.{p}->{t}", source_collection=s, source_path=p, target_collection=t,
                  confidence=c, overlap=c, name_match=True, type_match=True,
                  cardinality="one-to-many",
                  cls="confirmed" if c >= 0.8 else "probable" if c >= 0.5 else "weak")
        for s, p, t, c in EDGES
    ]
    hazards = [
        Hazard(id="MIXED_TYPE:assets.run_ids", type="MIXED_TYPE", severity="medium",
               collection="assets", path="run_ids", count=2, ratio=0.2,
               guidance="Cast run_ids to ObjectId before $lookup."),
        Hazard(id="ORPHAN:assets.batch_id", type="ORPHAN", severity="high",
               collection="assets", path="batch_id", reference_id=refs[0].id,
               count=3, ratio=0.3, guidance="Keep unmatched rows with preserveNullAndEmptyArrays."),
    ]
    return ScanResult(source="fixtures/demo", scanned_at="2026-12-05T10:00:00Z", sample_size=10,
                      collections=colls, references=refs, hazards=hazards)


@pytest.fixture
def store(tmp_path):
    path = tmp_path / "seams.rl"
    write_scan(path, _scan())
    return path


def test_read_scan_header(store):
    h = read_scan_header(store)
    assert (h.source, h.scanned_at, h.sample_size) == ("fixtures/demo", "2026-12-05T10:00:00Z", 10)
    assert [c.name for c in h.collections] == sorted(NAMES)
    assert all(c.doc_count == 1000 and c.sampled == 10 for c in h.collections)
    assert h.references == [] and h.hazards == []


def test_read_scan_header_with_no_collections(tmp_path):
    path = tmp_path / "empty.rl"
    write_scan(path, ScanResult(source="x", scanned_at="t", sample_size=0))
    assert read_scan_header(path).collections == []


def test_find_join_path_sets_is_array_from_field(store):
    p = find_join_path(store, "assets", "runs")
    assert [s.is_array for s in p.steps] == [True]
    p = find_join_path(store, "assets", "jobs")
    assert [s.is_array for s in p.steps] == [False]
    # walking against the reference direction: local field is the target key, never an array
    p = find_join_path(store, "runs", "assets")
    assert [s.is_array for s in p.steps] == [False]


def test_pick_recipes_longest_first_without_subpaths(store):
    picked = pick_recipes(store, NAMES, 5)
    lengths = [len(p.steps) for p in picked]
    assert lengths == sorted(lengths, reverse=True)
    assert lengths[0] >= 3
    ref_sets = [frozenset(s.reference_id for s in p.steps) for p in picked]
    for i, a in enumerate(ref_sets):
        for j, b in enumerate(ref_sets):
            assert i == j or not a <= b
    assert len(pick_recipes(store, NAMES, 1)) == 1


def test_database_md_sections_in_order(store, tmp_path):
    out = tmp_path / "out" / "DATABASE.md"
    write_database_md(store, out)
    md = out.read_text()
    order = ["## Collections", "## Confirmed references", "## Hazards", "## Join recipes",
             "Sample size: 10"]
    positions = [md.index(h) for h in order]
    assert positions == sorted(positions)

    assert "1000 documents, 10 sampled" in md
    assert "`run_ids` | objectId 80%, string 20% (array) | 90%" in md

    confirmed = md.split("## Confirmed references")[1].split("## Hazards")[0]
    assert "`assets.batch_id` | `jobs._id` | 0.98 | one-to-many" in confirmed
    assert "shortcut_id" not in confirmed          # weak
    assert "| 0.30 |" not in confirmed

    hazards = md.split("## Hazards")[1].split("## Join recipes")[0]
    assert "MIXED_TYPE: `assets.run_ids`" in hazards
    assert "Cast run_ids to ObjectId" in hazards
    assert "30.0%" in hazards

    assert "Scanned: 2026-12-05T10:00:00Z. Source: `fixtures/demo`." in md


def test_database_md_has_five_complete_pipelines(store, tmp_path):
    out = tmp_path / "DATABASE.md"
    write_database_md(store, out, recipes=5)
    md = out.read_text()
    blocks = re.findall(r"```js\ndb\.(\w+)\.aggregate\(\n(.*?)\n\)\n```", md, re.S)
    assert 1 <= len(blocks) <= 5
    for _, body in blocks:
        stages = json.loads(body)
        assert any("$lookup" in s for s in stages)
    # the recipe that crosses assets.run_ids carries the array coercion
    assert any("$map" in body for _, body in blocks)


def test_recipes_argument_limits_count(store, tmp_path):
    out = tmp_path / "DATABASE.md"
    write_database_md(store, out, recipes=1)
    assert out.read_text().count("### Recipe ") == 1
