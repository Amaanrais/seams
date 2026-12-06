"""End-to-end acceptance: `seams demo` into tmp_path matches what the fixtures plant."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest
from typer.testing import CliRunner

from seams import app
from seams.pipeline import render_pipeline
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


def _chain(p) -> list[str]:
    return [p.start] + [s.to_collection for s in p.steps]


def test_own_path_ranks_first_and_ambiguity_flagged(demo) -> None:
    found = find_join_paths(demo["store"], "orders", "feedback", k=3)
    assert len(found.paths) == 3
    assert _chain(found.paths[0]) == OWN and not found.paths[0].shared_parents
    assert found.ambiguous
    order = [(bool(p.shared_parents), p.est_rows_per_start) for p in found.paths]
    assert order == sorted(order)
    broad = next(p for p in found.paths if p.shared_parents == ["events"])
    assert broad.steps[1].meaning == "every session of the same event"
    shown = demo["json"]["path"]["ambiguity"]
    assert shown["ambiguous"] and not shown["recommended"] and len(shown["candidates"]) == 3


def test_via_tickets_returns_the_own_records_path(demo) -> None:
    found = find_join_paths(demo["store"], "orders", "feedback", via="tickets")
    assert _chain(found.paths[0]) == OWN
    shown = demo["json"]["path"]
    assert [shown["start"]] + [s["to_collection"] for s in shown["steps"]] == OWN
    assert shown["via"] == "tickets" and shown["shared_parents"] == []


def test_session_ids_route_is_broad_and_coerced(demo) -> None:
    found = find_join_paths(demo["store"], "orders", "feedback", k=10)
    route = next(p for p in found.paths
                 if _chain(p) == ["orders", "tickets", "sessions", "checkins", "feedback"])
    assert route.shared_parents == ["sessions"]
    stages = render_pipeline(route, list_hazards(demo["store"]))
    coercion = next(s["$addFields"] for s in stages if "$addFields" in s)
    value = coercion["tickets.session_ids"]  # reached through the tickets alias
    assert value["$map"]["input"] == "$tickets.session_ids"
    assert value["$map"]["in"]["$convert"]["to"] == "objectId"


def test_via_pipeline_notes_orphans_on_backward_hop(demo) -> None:
    shown = demo["json"]["path"]
    flags = [s["$unwind"]["preserveNullAndEmptyArrays"]
             for s in shown["pipeline"] if "$unwind" in s]
    assert flags == [False, False, False]  # no forward hop has an ORPHAN hazard
    assert any("feedback" in n and "will not appear" in n for n in shown["notes"])


def test_path_cli_prints_every_candidate_and_how_to_pick(demo) -> None:
    store = str(demo["store"])
    out = runner.invoke(app, ["path", "orders", "feedback", "--store", store])
    assert out.exit_code == 0, out.output
    assert out.output.count("is ambiguous") == 1 and "\nambiguous:" not in out.output
    assert "--via events`" in out.output and "(shared at: hosts)" in out.output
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
