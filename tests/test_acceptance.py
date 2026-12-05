"""End-to-end acceptance: `seams demo` into tmp_path matches what the fixtures plant."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest
from typer.testing import CliRunner

from seams import app
from seams.pipeline import render_pipeline
from seams.store import find_join_path, list_hazards, list_references, read_scan_header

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


def test_four_hop_path_batch_jobs_to_workflow_qc_results(demo) -> None:
    path = find_join_path(demo["store"], "batch_jobs", "workflow_qc_results")
    assert path is not None and len(path.steps) == 4
    shown = demo["json"]["path"]
    assert (shown["start"], shown["end"], len(shown["steps"])) == (
        "batch_jobs", "workflow_qc_results", 4)
    assert shown["pipeline"]


def test_pipeline_coerces_batch_assets_run_ids(demo) -> None:
    path = find_join_path(demo["store"], "batch_assets", "workflow_runs", max_hops=1)
    assert path is not None and path.steps[0].local_field == "run_ids"
    stages = render_pipeline(path, list_hazards(demo["store"]))
    coercion = stages[0]["$addFields"]["run_ids"]
    assert coercion["$map"]["input"] == "$run_ids"
    assert coercion["$map"]["in"]["$convert"]["to"] == "objectId"


def test_demo_writes_database_md(demo) -> None:
    text = demo["out"].read_text()
    assert text.startswith("# DATABASE.md")
    assert "MIXED_TYPE" in text


def test_demo_is_reproducible(demo, tmp_path: Path) -> None:
    again = tmp_path / "DATABASE.md"
    result = runner.invoke(app, ["demo", "--store", str(tmp_path / "s.rl"), "--out", str(again)])
    assert result.exit_code == 0, result.output
    assert again.read_text() == demo["out"].read_text()
