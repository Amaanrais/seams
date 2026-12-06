"""End-to-end acceptance: `seams demo` into tmp_path matches what the fixtures plant."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest
from bson import ObjectId, json_util
from typer.testing import CliRunner

from seams import FIXTURES_DIR, app
from seams.pipeline import pipeline_notes, render_pipeline
from seams.store import find_join_path, find_join_paths, list_hazards, list_references, read_scan_header

runner = CliRunner()


@pytest.fixture(scope="module")
def demo(tmp_path_factory) -> dict:
    root = tmp_path_factory.mktemp("demo")
    store, out = root / "seams.rl", root / "DATABASE.md"
    result = runner.invoke(app, ["demo", "--store", str(store), "--out", str(out),
                                 "--map", str(root / "graph.html"), "--json"])
    assert result.exit_code == 0, result.output
    return {"store": store, "out": out, "map": root / "graph.html", "json": json.loads(result.output)}


def test_demo_writes_the_map(demo) -> None:
    assert "Seams join map" in demo["map"].read_text()


def test_ten_collections(demo) -> None:
    assert len(read_scan_header(demo["store"]).collections) == 10


def test_fourteen_confirmed_references(demo) -> None:
    confirmed = [r for r in list_references(demo["store"]) if r.cls == "confirmed"]
    assert len(confirmed) == 14


def test_hazard_counts(demo) -> None:
    counts = Counter(h.type for h in list_hazards(demo["store"]))
    assert counts["MIXED_TYPE"] == 2
    assert counts["ORPHAN"] == 2
    assert counts["NAMING_DRIFT"] == 1
    assert counts["ARRAY_INDEX"] == 1


OWN = ["orders", "tickets", "checkins", "feedback"]
BOOKED = ["orders", "tickets", "sessions"]


def _chain(p) -> list[str]:
    return [p.start] + [s.to_collection for s in p.steps]


def test_orders_to_feedback_own_path_ranks_first_and_is_ambiguous(demo) -> None:
    found = find_join_paths(demo["store"], "orders", "feedback")
    assert len(found.paths) == 5
    assert _chain(found.paths[0]) == OWN and not found.paths[0].shared_parents
    assert found.ambiguous
    order = [(bool(p.shared_parents), len(p.steps), p.est_rows_per_start) for p in found.paths]
    assert order == sorted(order)
    shown = demo["json"]["path"]["ambiguity"]
    assert shown["ambiguous"] and not shown["recommended"] and len(shown["candidates"]) == 5
    # the session_ids route is kept now that mixed types cost nothing, and is labelled broad
    wide = next(p for p in found.paths
                if _chain(p) == ["orders", "tickets", "sessions", "checkins", "feedback"])
    assert wide.shared_parents == ["sessions"]


def test_orders_to_sessions_is_narrow_and_coerces_session_ids(demo) -> None:
    found = find_join_paths(demo["store"], "orders", "sessions")
    best = found.paths[0]
    assert _chain(best) == BOOKED and best.shared_parents == []
    assert "own records only" in best.meaning
    stages = render_pipeline(best, list_hazards(demo["store"]))
    value = stages[_coercion_index(stages)]["$addFields"]["tickets.session_ids"]
    assert value["$map"]["input"] == "$tickets.session_ids"
    assert value["$map"]["in"]["$convert"]["to"] == "objectId"
    shown = demo["json"]["path"]
    assert [shown["start"]] + [s["to_collection"] for s in shown["steps"]] == BOOKED
    assert shown["via"] == "tickets" and shown["pipeline"] == stages


def _coercion_index(stages: list[dict]) -> int:
    return next(i for i, s in enumerate(stages) if "$addFields" in s)


def test_direct_mixed_type_reference_is_always_a_candidate(demo) -> None:
    for a, b in (("tickets", "sessions"), ("sessions", "tickets")):
        found = find_join_paths(demo["store"], a, b)
        assert _chain(found.paths[0]) == [a, b] and found.paths[0].cost == 0
    kept = find_join_paths(demo["store"], "tickets", "sessions", k=1)
    assert ["tickets", "sessions"] in [_chain(p) for p in kept.paths]
    ref = next(r for r in list_references(demo["store"])
               if r.id == "tickets.session_ids->sessions")
    assert ref.confidence < 1.0 == ref.path_confidence  # reported confidence is unchanged


def test_readme_row_counts_match_the_sample(demo) -> None:
    """Rows of the orders -> sessions pipeline, counted from the files ($lookup dedupes)."""
    def load(name: str) -> list[dict]:
        return json_util.loads((FIXTURES_DIR / f"{name}.json").read_text())

    orders = {o["_id"] for o in load("orders")}
    sessions = {s["_id"] for s in load("sessions")}
    tickets = [t for t in load("tickets") if t["order_id"] in orders]
    fixed = sum(len({ObjectId(s) for s in t["session_ids"]} & sessions) for t in tickets)
    plain = sum(len(set(t["session_ids"]) & sessions) for t in tickets)
    readme = (Path(__file__).parents[1] / "README.md").read_text()
    assert f"**{fixed:,} rows**" in readme and f"**{plain:,}**" in readme
    assert f"drops {fixed - plain:,} rows" in readme


def test_feedback_pipeline_notes_orphans_on_backward_hop(demo) -> None:
    own = find_join_paths(demo["store"], "orders", "feedback").paths[0]
    hazards = list_hazards(demo["store"])
    flags = [s["$unwind"]["preserveNullAndEmptyArrays"]
             for s in render_pipeline(own, hazards) if "$unwind" in s]
    assert flags == [False, False, False]  # no forward hop has an ORPHAN hazard
    assert any("feedback" in n and "will not appear" in n for n in pipeline_notes(own, hazards))


def test_path_cli_prints_every_candidate_and_how_to_pick(demo) -> None:
    store = str(demo["store"])
    out = runner.invoke(app, ["path", "orders", "feedback", "--store", store])
    assert out.exit_code == 0, out.output
    assert out.output.count("is ambiguous") == 1 and "\nambiguous:" not in out.output
    assert "--via " in out.output and "(shared at: sessions)" in out.output
    assert "every session of the same event" in out.output
    via = runner.invoke(app, ["path", "orders", "feedback", "--via", "tickets",
                              "--store", store, "--json"])
    assert via.exit_code == 0 and json.loads(via.output)["via"] == "tickets"


def test_pipeline_coerces_tickets_session_ids(demo) -> None:
    path = find_join_path(demo["store"], "tickets", "sessions", max_hops=1)
    assert path is not None and path.steps[0].local_field == "session_ids"
    stages = render_pipeline(path, list_hazards(demo["store"]))
    coercion = stages[0]["$addFields"]["session_ids"]
    assert coercion["$map"]["input"] == "$session_ids"
    assert coercion["$map"]["in"]["$convert"]["to"] == "objectId"


def test_database_md_recipe_shows_ambiguity_warning(demo) -> None:
    text = demo["out"].read_text()
    assert "ambiguous path" in text and "--via" in text


def test_demo_writes_database_md(demo) -> None:
    text = demo["out"].read_text()
    assert text.startswith("# DATABASE.md")
    assert "MIXED_TYPE" in text


def test_demo_is_reproducible(demo, tmp_path: Path) -> None:
    again = tmp_path / "DATABASE.md"
    result = runner.invoke(app, ["demo", "--store", str(tmp_path / "s.rl"), "--out", str(again),
                                 "--map", str(tmp_path / "g.html")])
    assert result.exit_code == 0, result.output
    assert again.read_text() == demo["out"].read_text()
    third = tmp_path / "third.md"
    assert runner.invoke(app, ["demo", "--store", str(tmp_path / "t.rl"), "--out", str(third),
                              "--map", str(tmp_path / "g.html")]).exit_code == 0
    assert third.read_text() == again.read_text()
