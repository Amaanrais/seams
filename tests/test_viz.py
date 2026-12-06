"""The standalone HTML join map."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from seams.fixtures import SAMPLE_DIR
from seams.hazards import detect_hazards
from seams.infer import JsonIdResolver, infer_references
from seams.models import ScanResult
from seams.profile import profile_json_dir
from seams.store import write_scan
from seams.viz import map_data, render_html

FIXTURES = SAMPLE_DIR / "collections"


@pytest.fixture(scope="module")
def store(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("viz") / "v.rl"
    profiles = profile_json_dir(FIXTURES)
    refs = infer_references(profiles, JsonIdResolver(FIXTURES))
    write_scan(path, ScanResult(
        source="fixtures", scanned_at="2026-12-05T00:00:00Z", sample_size=500,
        collections=profiles, references=refs, hazards=detect_hazards(profiles, refs)))
    return path


def test_map_data_has_graph_and_hazards(store: Path) -> None:
    d = map_data(store)
    assert len(d["collections"]) == 10
    assert len(d["references"]) == 14
    session_ids = next(r for r in d["references"] if r["field"] == "session_ids")
    assert "MIXED_TYPE" in {d["hazards"][h]["type"] for h in session_ids["hazards"]}
    audit = next(c for c in d["collections"] if c["name"] == "email_logs")
    assert [d["hazards"][h]["type"] for h in audit["hazards"]] == ["UNREFERENCED"]


def test_map_data_recipes_carry_pipelines(store: Path) -> None:
    rec = map_data(store)["recipes"]["orders|feedback"]
    assert rec["ambiguous"] is True
    own = rec["paths"][0]
    assert own["nodes"] == ["orders", "tickets", "checkins", "feedback"]
    assert own["rows"] == pytest.approx(500 / 300, abs=1e-3)
    assert any("$lookup" in stage for stage in own["pipeline"])


def test_render_html_embeds_valid_json(store: Path) -> None:
    html = render_html(store)
    m = re.search(r"const DATA = (.*?);\nconst NS", html, re.S)
    assert m is not None
    data = json.loads(m.group(1).replace("<\\/", "</"))
    assert data["default_pair"] == ["orders", "feedback"]
    assert render_html(store) == html
