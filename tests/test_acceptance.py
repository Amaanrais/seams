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
    result = runner.invoke(app, ["demo", "--store", str(store), "--out", str(out), "--json"])
    assert result.exit_code == 0, result.output
    return {"store": store, "out": out, "json": json.loads(result.output)}


def test_ten_collections(demo) -> None:
    assert len(read_scan_header(demo["store"]).collections) == 10


def test_at_least_twelve_confirmed_references(demo) -> None:
    confirmed = [r for r in list_references(demo["store"]) if r.cls == "confirmed"]
    assert len(confirmed) >= 12


def test_hazard_counts(demo) -> None:
    counts = Counter(h.type for h in list_hazards(demo["store"]))
    assert counts["MIXED_TYPE"] == 2
    assert counts["ORPHAN"] == 2
    assert counts["NAMING_DRIFT"] == 1
    assert counts["ARRAY_INDEX"] == 1


INTENDED = ["batch_jobs", "batch_assets", "workflow_runs", "workflow_run_nodes",
            "workflow_qc_results"]


def _chain(p) -> list[str]:
    return [p.start] + [s.to_collection for s in p.steps]


def test_intended_path_is_among_candidates_and_ambiguity_flagged(demo) -> None:
    found = find_join_paths(demo["store"], "batch_jobs", "workflow_qc_results", k=3)
    assert len(found.paths) == 3
    assert INTENDED in [_chain(p) for p in found.paths]
    assert found.ambiguous
    costs = [p.cost for p in found.paths]
    assert any(c - costs[0] <= 0.1 for c in costs[1:])
    shared = found.paths[0].steps[1]  # projects -> workflow_runs walks back down
    assert shared.meaning == "every workflow_run in the same project"
    shown = demo["json"]["path"]["ambiguity"]
    assert shown["ambiguous"] and len(shown["candidates"]) == 3


def test_via_batch_assets_returns_exactly_the_intended_path(demo) -> None:
    found = find_join_paths(demo["store"], "batch_jobs", "workflow_qc_results", via="batch_assets")
    assert _chain(found.paths[0]) == INTENDED and len(found.paths[0].steps) == 4
    shown = demo["json"]["path"]
    assert [shown["start"]] + [s["to_collection"] for s in shown["steps"]] == INTENDED
    assert shown["via"] == "batch_assets"
    coercion = shown["pipeline"][_coercion_index(shown["pipeline"])]["$addFields"][
        "batch_assets.run_ids"]  # reached through the batch_assets alias
    assert coercion["$map"]["input"] == "$batch_assets.run_ids"
    assert coercion["$map"]["in"]["$convert"]["to"] == "objectId"


def _coercion_index(stages: list[dict]) -> int:
    return next(i for i, s in enumerate(stages) if "$addFields" in s)


def test_via_pipeline_notes_orphans_on_backward_hop(demo) -> None:
    shown = demo["json"]["path"]
    flags = [s["$unwind"]["preserveNullAndEmptyArrays"]
             for s in shown["pipeline"] if "$unwind" in s]
    assert flags == [False, False, False, False]  # no forward hop has an ORPHAN hazard
    assert any("workflow_qc_results" in n and "will not appear" in n for n in shown["notes"])


def test_path_cli_prints_every_candidate_and_how_to_pick(demo) -> None:
    store = str(demo["store"])
    out = runner.invoke(app, ["path", "batch_jobs", "workflow_qc_results", "--store", store])
    assert out.exit_code == 0, out.output
    assert "ambiguous: choose by meaning or use --via" in out.output
    assert out.output.count("candidate") >= 1 and "every workflow_run in the same project" in out.output
    via = runner.invoke(app, ["path", "batch_jobs", "workflow_qc_results", "--via", "batch_assets",
                              "--store", store, "--json"])
    assert via.exit_code == 0 and json.loads(via.output)["via"] == "batch_assets"


def test_pipeline_coerces_batch_assets_run_ids(demo) -> None:
    path = find_join_path(demo["store"], "batch_assets", "workflow_runs", max_hops=1)
    assert path is not None and path.steps[0].local_field == "run_ids"
    stages = render_pipeline(path, list_hazards(demo["store"]))
    coercion = stages[0]["$addFields"]["run_ids"]
    assert coercion["$map"]["input"] == "$run_ids"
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
    result = runner.invoke(app, ["demo", "--store", str(tmp_path / "s.rl"), "--out", str(again)])
    assert result.exit_code == 0, result.output
    assert again.read_text() == demo["out"].read_text()
    third = tmp_path / "third.md"
    assert runner.invoke(app, ["demo", "--store", str(tmp_path / "t.rl"), "--out", str(third)]).exit_code == 0
    assert third.read_text() == again.read_text()
