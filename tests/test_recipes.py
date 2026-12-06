"""JoinRecipe nodes and the Guide node written at scan time."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import relate

from seams.hazards import detect_hazards
from seams.infer import JsonIdResolver, infer_references
from seams.models import ScanResult
from seams.profile import profile_json_dir
from seams.store import find_join_paths, read_recipes, write_scan

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "collections"
A, B = "batch_jobs", "workflow_qc_results"


@pytest.fixture(scope="module")
def store(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("recipes") / "r.rl"
    profiles = profile_json_dir(FIXTURES)
    refs = infer_references(profiles, JsonIdResolver(FIXTURES))
    write_scan(path, ScanResult(
        source="fixtures", scanned_at="2026-12-05T00:00:00Z", sample_size=500,
        collections=profiles, references=refs, hazards=detect_hazards(profiles, refs)))
    return path


def _cypher(path: Path, query: str, params: dict | None = None) -> list[dict]:
    con = relate.connect(str(path), read_only=True)
    try:
        return con.execute(query, params or {}).fetchall()
    finally:
        con.close()


def test_batch_jobs_to_qc_results_recipes_are_ambiguous(store: Path) -> None:
    rows = _cypher(store, "MATCH (r:JoinRecipe {from: $a, to: $b}) "
                          "RETURN r.rank AS rank, r.ambiguous AS amb, r.recommended AS rec, "
                          "r.meaning AS meaning "
                          "ORDER BY r.rank", {"a": A, "b": B})
    assert [r["rank"] for r in rows] == [1, 2, 3]
    assert all(r["amb"] is True for r in rows)
    assert all(r["rec"] is False for r in rows)
    assert len({r["meaning"] for r in rows}) == 3
    assert "same project" in rows[0]["meaning"]
    assert "own records only" in rows[2]["meaning"]


def test_batch_assets_recipe_pipeline_has_run_ids_convert(store: Path) -> None:
    rows = _cypher(store, "MATCH (r:JoinRecipe {from: $a, to: $b})-[u:USES {step: 1}]->(:Reference) "
                          "WHERE u.to = 'batch_assets' RETURN r.pipeline_json AS pj",
                   {"a": A, "b": B})
    assert len(rows) == 1
    stages = json.loads(rows[0]["pj"])
    assert any("run_ids" in json.dumps(s) and "$convert" in json.dumps(s) for s in stages)


def test_recipe_edges_and_guide(store: Path) -> None:
    n = _cypher(store, "MATCH (:Collection {name: $a})<-[:STARTS_AT]-(r:JoinRecipe)"
                       "-[:ENDS_AT]->(:Collection {name: $b}) RETURN count(r) AS n",
                {"a": A, "b": B})
    assert n[0]["n"] == 3
    steps = _cypher(store, "MATCH (:JoinRecipe {id: 'batch_jobs->workflow_qc_results#1'})"
                           "-[u:USES]->(:Reference) RETURN u.step AS step ORDER BY step")
    assert [s["step"] for s in steps] == [1, 2, 3, 4]
    guide = _cypher(store, "MATCH (g:Guide) RETURN g.text AS text")
    assert len(guide) == 1 and "JoinRecipe" in guide[0]["text"]
    assert "not a recommendation" in guide[0]["text"] and "choose by meaning" in guide[0]["text"]


def test_read_recipes_matches_live_search(store: Path) -> None:
    stored = read_recipes(store, A, B)
    live = find_join_paths(store, A, B)
    assert stored.ambiguous == live.ambiguous
    assert [p.steps for p in stored.paths] == [p.steps for p in live.paths]
    assert all(p.meaning for p in stored.paths)
    assert read_recipes(store, A, "nope").paths == []


def test_unambiguous_recipe_is_recommended(store: Path) -> None:
    rows = _cypher(store, "MATCH (r:JoinRecipe) WHERE r.ambiguous = false "
                          "RETURN count(r) AS n, "
                          "sum(CASE WHEN r.recommended THEN 1 ELSE 0 END) AS rec")
    assert rows[0]["n"] > 0 and rows[0]["rec"] == rows[0]["n"]
