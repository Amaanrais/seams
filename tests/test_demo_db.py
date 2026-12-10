"""The demo database in examples/payments_db reproduces the numbers shown in the demo video."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from seams import app

runner = CliRunner()
DEMO = Path(__file__).resolve().parent.parent / "examples" / "payments_db"


def test_demo_db_scan_matches_the_video(tmp_path: Path) -> None:
    store = tmp_path / "demo.rl"
    r = runner.invoke(app, ["scan", "--from-json", str(DEMO), "--store", str(store), "--json"])
    assert r.exit_code == 0, r.output
    data = json.loads(r.output)
    assert len(data["collections"]) == 30
    refs = data["references"]
    assert refs["confirmed"] + refs["probable"] + refs["weak"] == 54
    assert sum(data["hazards"].values()) == 26


def test_demo_db_has_the_string_order_ids(tmp_path: Path) -> None:
    store = tmp_path / "demo.rl"
    assert runner.invoke(app, ["scan", "--from-json", str(DEMO), "--store", str(store)]).exit_code == 0
    r = runner.invoke(app, ["hazards", "--store", str(store)])
    assert "MIXED_TYPE payments.order_id (141 docs, 29.4%)" in r.output


def test_demo_db_join_pipeline_converts_the_ids(tmp_path: Path) -> None:
    store = tmp_path / "demo.rl"
    assert runner.invoke(app, ["scan", "--from-json", str(DEMO), "--store", str(store)]).exit_code == 0
    r = runner.invoke(app, ["path", "payments", "users", "--via", "orders", "--pipeline", "--store", str(store)])
    assert r.exit_code == 0
    assert "$convert" in r.output and "payments -> orders -> users" in r.output
