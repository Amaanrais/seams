"""Every Cypher query in docs/queries.md runs against a fixture-built store and returns rows."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import relate

from seams.fixtures import SAMPLE_DIR
from seams.hazards import detect_hazards
from seams.infer import JsonIdResolver, infer_references
from seams.models import ScanResult
from seams.profile import profile_json_dir
from seams.store import write_scan

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = SAMPLE_DIR / "collections"
DOC = ROOT / "docs" / "queries.md"
BLOCK = re.compile(r"<!-- params: (?P<params>\{.*?\}) -->\s*```cypher\n(?P<query>.*?)```", re.S)
QUERIES = [(json.loads(m["params"]), m["query"]) for m in BLOCK.finditer(DOC.read_text())]


@pytest.fixture(scope="module")
def store(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("queries") / "s.rl"
    profiles = profile_json_dir(FIXTURES)
    refs = infer_references(profiles, JsonIdResolver(FIXTURES))
    write_scan(path, ScanResult(
        source="fixtures", scanned_at="2026-12-05T00:00:00Z", sample_size=500,
        collections=profiles, references=refs, hazards=detect_hazards(profiles, refs)))
    return path


def _run(store: Path, query: str, params: dict) -> list[dict]:
    con = relate.connect(str(store), read_only=True)
    try:
        return con.execute(query, params).fetchall()
    finally:
        con.close()


def test_doc_has_five_queries() -> None:
    assert len(QUERIES) == 5


@pytest.mark.parametrize("params,query", QUERIES, ids=[f"q{i}" for i in range(1, 6)])
def test_query_returns_rows(store: Path, params: dict, query: str) -> None:
    assert _run(store, query, params)


def test_join_recipe_query_returns_ranked_candidates(store: Path) -> None:
    params, query = QUERIES[0]
    rows = _run(store, query, params)
    assert [r["rank"] for r in rows] == [1, 2, 3, 4, 5]
    assert (rows[0]["hops"], rows[0]["broad"]) == (3, False)
    assert [r["broad"] for r in rows] == sorted(r["broad"] for r in rows)
    assert all(json.loads(r["pipeline_json"]) for r in rows)
