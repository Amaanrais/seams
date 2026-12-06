"""CLI behaviour: output shape, --json, and error messages that say what to do next."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import relate
from typer.testing import CliRunner

from seams.fixtures import SAMPLE_DIR
import seams
from seams import app

runner = CliRunner()
FIXTURES = SAMPLE_DIR / "collections"


@pytest.fixture(scope="module")
def store(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("cli") / "s.rl"
    result = runner.invoke(app, ["scan", "--from-json", str(FIXTURES), "--store", str(path)])
    assert result.exit_code == 0, result.output
    return path


def invoke(*args: str):
    return runner.invoke(app, list(args))


def test_scan_json_summary(tmp_path: Path) -> None:
    r = invoke("scan", "--from-json", str(FIXTURES), "--store", str(tmp_path / "s.rl"), "--json")
    assert r.exit_code == 0
    data = json.loads(r.output)
    assert len(data["collections"]) == 10
    assert data["references"]["confirmed"] == 14
    assert data["scanned_at"] == "2026-12-05T00:00:00Z"


def test_scan_text_summary(store: Path) -> None:
    r = invoke("scan", "--from-json", str(FIXTURES), "--store", str(store))
    assert "collections: 10" in r.output and "references:" in r.output and "store:" in r.output


def test_scan_requires_one_source() -> None:
    r = invoke("scan")
    assert r.exit_code == 1
    assert "next:" in r.output


def test_scan_uri_requires_db() -> None:
    r = invoke("scan", "--uri", "mongodb://localhost")
    assert r.exit_code == 1 and "--db" in r.output


def test_scan_empty_folder(tmp_path: Path) -> None:
    r = invoke("scan", "--from-json", str(tmp_path))
    assert r.exit_code == 1 and "next:" in r.output


def test_scan_succeeds_while_store_is_open(tmp_path: Path) -> None:
    path = tmp_path / "s.rl"
    assert invoke("scan", "--from-json", str(FIXTURES), "--store", str(path)).exit_code == 0
    holder = relate.connect(str(path), read_only=True)
    try:
        r = invoke("scan", "--from-json", str(FIXTURES), "--store", str(path))
        assert holder.execute("MATCH (c:Collection) RETURN count(c) AS n", {}).fetchall() == [{"n": 10}]
    finally:
        holder.close()
    assert r.exit_code == 0, r.output
    assert [p.name for p in tmp_path.iterdir()] == ["s.rl"]


def test_scan_reads_default_mongoexport_lines(tmp_path: Path) -> None:
    from bson import json_util

    lines = tmp_path / "lines"
    lines.mkdir()
    for f in FIXTURES.glob("*.json"):
        docs = json_util.loads(f.read_text())
        (lines / f.name).write_text("\n".join(json_util.dumps(d) for d in docs) + "\n")
    r = invoke("scan", "--from-json", str(lines), "--store", str(tmp_path / "s.rl"), "--json")
    assert r.exit_code == 0, r.output
    assert json.loads(r.output)["references"]["confirmed"] == 14


def test_scan_bad_export_gives_a_clear_error(tmp_path: Path) -> None:
    (tmp_path / "orders.json").write_text('{"_id": 1}\nnot json\n')
    r = invoke("scan", "--from-json", str(tmp_path), "--store", str(tmp_path / "s.rl"))
    assert r.exit_code == 1
    assert "line 2 is not valid JSON" in r.output and "mongoexport" in r.output


def test_missing_store_says_to_scan(tmp_path: Path) -> None:
    r = invoke("hazards", "--store", str(tmp_path / "none.rl"))
    assert r.exit_code == 1 and "seams scan" in r.output


def test_strip_credentials() -> None:
    assert seams._strip_credentials("mongodb://u:p@host:27017") == "mongodb://host:27017"
    assert seams._strip_credentials("mongodb://host") == "mongodb://host"


def test_path_text_and_pipeline(store: Path) -> None:
    r = invoke("path", "orders", "feedback", "--pipeline", "--store", str(store))
    assert r.exit_code == 0
    assert "4 hops" in r.output and "$lookup" in r.output


def test_path_json(store: Path) -> None:
    r = invoke("path", "orders", "events", "--json", "--store", str(store))
    data = json.loads(r.output)
    assert data["steps"][0]["local_field"] == "event_id" and "pipeline" not in data


def test_path_unknown_collection_lists_names(store: Path) -> None:
    r = invoke("path", "orders", "nope", "--store", str(store))
    assert r.exit_code == 1 and "organizers" in r.output


def test_hazards_filter_and_json(store: Path) -> None:
    r = invoke("hazards", "--type", "orphan", "--json", "--store", str(store))
    data = json.loads(r.output)
    assert len(data) == 2 and {h["type"] for h in data} == {"ORPHAN"}


def test_hazards_rejects_unknown_type(store: Path) -> None:
    r = invoke("hazards", "--type", "bogus", "--store", str(store))
    assert r.exit_code == 1 and "MIXED_TYPE" in r.output


def test_explain(store: Path) -> None:
    r = invoke("explain", "organizers", "--store", str(store))
    assert r.exit_code == 0 and "References in:" in r.output
    assert json.loads(invoke("explain", "organizers", "--json", "--store", str(store)).output)["name"] == "organizers"
    assert invoke("explain", "zzz", "--store", str(store)).exit_code == 1


def test_context_writes_file(store: Path, tmp_path: Path) -> None:
    out = tmp_path / "D.md"
    r = invoke("context", "--out", str(out), "--recipes", "2", "--store", str(store))
    assert r.exit_code == 0 and out.read_text().startswith("# DATABASE.md")


def test_graph_mermaid_json_and_bad_format(store: Path, tmp_path: Path) -> None:
    m = invoke("graph", "--store", str(store)).output
    assert m.startswith("flowchart LR") and "orders -->" in m
    data = json.loads(invoke("graph", "--format", "json", "--store", str(store)).output)
    assert len(data["collections"]) == 10 and data["references"][0]["class"]
    assert invoke("graph", "--format", "svg", "--store", str(store)).exit_code == 1


def test_graph_html_without_neo4j_viz_prints_hint(store: Path, monkeypatch, tmp_path: Path) -> None:
    import seams.store as st

    def boom(_: Path):
        raise ImportError("no neo4j_viz")

    monkeypatch.setattr(st, "visualization_graph", boom)
    r = invoke("graph", "--format", "viz", "--out", str(tmp_path / "g.html"), "--store", str(store))
    assert r.exit_code == 1 and "uv sync --extra viz" in r.output


def test_graph_viz_renders(store: Path, tmp_path: Path) -> None:
    pytest.importorskip("neo4j_viz")
    out = tmp_path / "g.html"
    r = invoke("graph", "--format", "viz", "--out", str(out), "--store", str(store))
    assert r.exit_code == 0 and "orders" in out.read_text()


def test_graph_html_is_standalone_join_map(store: Path, tmp_path: Path) -> None:
    out = tmp_path / "map.html"
    r = invoke("graph", "--format", "html", "--out", str(out), "--store", str(store))
    assert r.exit_code == 0, r.output
    html = out.read_text()
    assert "Seams join map" in html and "orders" in html
    assert "http://" not in html.replace("http://www.w3.org/2000/svg", "")
    assert "https://" not in html


def test_serve_without_relate_cli(store: Path, monkeypatch) -> None:
    monkeypatch.setattr(seams.shutil, "which", lambda _: None)
    monkeypatch.setattr(seams, "RELATE_DEFAULT_BIN", store.parent / "missing")
    r = invoke("serve", "--store", str(store))
    assert r.exit_code == 1
    assert "curl -sSfL https://relatedb.ai/install.sh | bash" in r.output


class _FakeProxy:
    calls: list[tuple[Path, list[str]]] = []

    def __init__(self, store: Path, command, out) -> None:
        self.store, self.command = store, command

    def run(self, inp) -> int:
        _FakeProxy.calls.append((self.store, self.command(Path("/snap.rl"))))
        return 0


def test_serve_runs_relate_read_only_on_a_snapshot(store: Path, monkeypatch) -> None:
    import seams.serve

    _FakeProxy.calls = []
    monkeypatch.setattr(seams.shutil, "which", lambda _: "/bin/relate")
    monkeypatch.setattr(seams.serve, "Proxy", _FakeProxy)
    assert invoke("serve", "--store", str(store)).exit_code == 0
    assert _FakeProxy.calls == [(store, ["/bin/relate", "serve", "--mcp", "stdio",
                                         "--database", "/snap.rl", "--read-only"])]


def test_serve_finds_relate_off_path(store: Path, tmp_path: Path, monkeypatch) -> None:
    import seams.serve

    fake = tmp_path / "relate"
    fake.write_text("")
    _FakeProxy.calls = []
    monkeypatch.setattr(seams.shutil, "which", lambda _: None)
    monkeypatch.setattr(seams, "RELATE_DEFAULT_BIN", fake)
    monkeypatch.setattr(seams.serve, "Proxy", _FakeProxy)
    assert invoke("serve", "--store", str(store)).exit_code == 0
    assert _FakeProxy.calls[0][1][0] == str(fake)


def test_version_json() -> None:
    assert json.loads(invoke("version", "--json").output)["seams"] == seams.__version__
