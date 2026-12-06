"""JoinRecipe nodes and the Guide node written at scan time."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import relate

from seams.fixtures import SAMPLE_DIR, load_ground_truth
from seams.hazards import detect_hazards
from seams.infer import JsonIdResolver, infer_references
from seams.models import JoinPath, PathStep, ScanResult
from seams.profile import profile_json_dir
from seams.store import (
    find_join_paths, is_broad_path, list_references, read_guide, read_recipes, shared_parents,
    write_scan,
)

FIXTURES = SAMPLE_DIR / "collections"
A, B = "orders", "feedback"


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


def test_orders_to_feedback_recipes_are_ambiguous_and_ranked(store: Path) -> None:
    rows = _cypher(store, "MATCH (r:JoinRecipe {from: $a, to: $b}) "
                          "RETURN r.rank AS rank, r.ambiguous AS amb, r.recommended AS rec, "
                          "r.broad AS broad, r.shared_parents AS shared, r.hops AS hops, "
                          "r.est_rows_per_start AS rows, r.meaning AS meaning "
                          "ORDER BY r.rank", {"a": A, "b": B})
    assert [r["rank"] for r in rows] == [1, 2, 3, 4, 5]
    assert all(r["amb"] is True and r["rec"] is False for r in rows)
    order = [(r["broad"], r["hops"], r["rows"]) for r in rows]
    assert order == sorted(order)
    own = rows[0]
    assert (own["broad"], own["shared"]) == (False, [])
    assert "own records only, through tickets, checkins" in own["meaning"]
    assert own["rows"] == pytest.approx(500 / 300, abs=1e-3)  # tickets per order
    by_route = {r["meaning"].split("Route: ")[1]: r for r in rows}
    event = by_route["orders -> events -> sessions -> checkins -> feedback."]
    assert event["meaning"].startswith(
        "feedback for every session at this order's event, through checkins (shared at: events).")
    assert event["rows"] == pytest.approx(450 / 260 * 500 / 450, abs=1e-3)
    # the broad host route estimates fewer rows than the own-records one, yet ranks below it
    host = by_route["orders -> events -> hosts -> sessions -> checkins -> feedback."]
    assert host["rows"] < own["rows"]


def test_candidates_of_a_pair_never_share_a_meaning(store: Path) -> None:
    rows = _cypher(store, "MATCH (r:JoinRecipe) RETURN r.from AS a, r.to AS b, r.meaning AS m")
    scopes = [(r["a"], r["b"], r["m"].split(" Route:")[0]) for r in rows]
    assert len(set(scopes)) == len(scopes), sorted(s for s in scopes if scopes.count(s) > 1)[:6]


def test_array_climb_meaning_names_the_shared_level(store: Path) -> None:
    found = find_join_paths(store, A, B)
    route = next(p for p in found.paths if [s.to_collection for s in p.steps]
                 == ["tickets", "sessions", "checkins", "feedback"])
    assert route.shared_parents == ["sessions"] and route.steps[1].is_array
    assert route.meaning.startswith(
        "feedback for every checkin at the sessions on this order's tickets (shared at: sessions).")
    per_ticket = next(r for r in list_references(store)
                      if r.id == "tickets.session_ids->sessions").avg_array_length
    assert route.est_rows_per_start == pytest.approx(500 / 300 * per_ticket * 500 / 450, abs=1e-3)


def test_reference_fanout_is_stored(store: Path) -> None:
    truth = {r.id: r for r in load_ground_truth(SAMPLE_DIR / "ground_truth.json").references}
    stored = {r.id: r for r in list_references(store)}
    assert stored.keys() == truth.keys()
    for rid, r in stored.items():
        assert r.fanout == pytest.approx(truth[rid].fanout), rid
        assert r.avg_array_length == pytest.approx(truth[rid].avg_array_length), rid
    assert stored["tickets.session_ids->sessions"].avg_array_length > 2


def test_broad_covers_scalar_and_array_climbs() -> None:
    def step(a: str, b: str, forward: bool, is_array: bool = False) -> PathStep:
        return PathStep(a, b, "x", "y", f"{a}-{b}", 1.0, is_array=is_array, forward=forward)

    for is_array in (False, True):
        climb = JoinPath("a", "c", [step("a", "p", True, is_array), step("p", "c", False)])
        assert shared_parents(climb) == ["p"] and is_broad_path(climb)
    down_then_up = JoinPath("p", "q", [step("p", "c", False), step("c", "q", True, True)])
    assert shared_parents(down_then_up) == [] and not is_broad_path(down_then_up)
    up_up_down = JoinPath("a", "c", [step("a", "p", True), step("p", "q", True),
                                     step("q", "c", False)])
    assert shared_parents(up_up_down) == ["q"]


def test_tickets_recipe_pipeline_has_session_ids_convert(store: Path) -> None:
    rows = _cypher(store, "MATCH (r:JoinRecipe)-[u:USES]->"
                          "(:Reference {id: 'tickets.session_ids->sessions'}) "
                          "WHERE u.forward = true RETURN r.pipeline_json AS pj")
    assert rows
    stages = json.loads(rows[0]["pj"])
    assert any("session_ids" in json.dumps(s) and "$convert" in json.dumps(s) for s in stages)


def test_recipe_edges_and_guide(store: Path) -> None:
    n = _cypher(store, "MATCH (:Collection {name: $a})<-[:STARTS_AT]-(r:JoinRecipe)"
                       "-[:ENDS_AT]->(:Collection {name: $b}) RETURN count(r) AS n",
                {"a": A, "b": B})
    assert n[0]["n"] == 5
    steps = _cypher(store, "MATCH (:JoinRecipe {id: 'orders->feedback#1'})"
                           "-[u:USES]->(:Reference) RETURN u.step AS step ORDER BY step")
    assert [s["step"] for s in steps] == [1, 2, 3]
    guide = _cypher(store, "MATCH (g:Guide) RETURN g.text AS text")
    assert len(guide) == 1 and "JoinRecipe" in guide[0]["text"]
    assert "not a recommendation" in guide[0]["text"] and "choose by meaning" in guide[0]["text"]
    for phrase in ("join map built by Seams", "do NOT compute paths from JOINS or Reference",
                   "r.broad", "r.shared_parents", "r.est_rows_per_start",
                   "preferring narrow recipes", "use it as given", "ON_REFERENCE"):
        assert phrase in guide[0]["text"]
    assert read_guide(store) == guide[0]["text"]


def test_broad_is_stored_on_every_recipe(store: Path) -> None:
    rows = _cypher(store, "MATCH (r:JoinRecipe) RETURN r.broad AS broad, r.meaning AS meaning")
    assert {r["broad"] for r in rows} == {True, False}
    assert all(r["broad"] == ("(shared at:" in r["meaning"]) for r in rows)
    assert all(r["broad"] != ("own records only" in r["meaning"]) for r in rows)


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
