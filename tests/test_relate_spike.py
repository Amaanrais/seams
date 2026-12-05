"""Day-1 spike: pins down the Relate behaviour Seams depends on.

If a relate-db upgrade breaks any of these, Seams breaks too.
"""

import pytest
import relate

COLLECTIONS = [
    "batch_jobs",
    "batch_assets",
    "workflow_runs",
    "workflow_run_nodes",
    "workflow_qc_results",
]

# (source, target, field, confidence). The last edge is a weak 1-hop shortcut
# that hop-count shortest path would wrongly prefer.
EDGES = [
    ("batch_assets", "batch_jobs", "batch_id", 0.98),
    ("batch_assets", "workflow_runs", "run_ids", 0.95),
    ("workflow_run_nodes", "workflow_runs", "run_id", 0.99),
    ("workflow_qc_results", "workflow_run_nodes", "node_id", 0.91),
    ("batch_jobs", "workflow_qc_results", "shortcut_id", 0.30),
]

CORRECT_PATH = [
    "batch_jobs",
    "batch_assets",
    "workflow_runs",
    "workflow_run_nodes",
    "workflow_qc_results",
]


def rows(con, query, params=None):
    cur = con.execute(query, params or {})
    return cur.fetchall() if cur.description else []


@pytest.fixture
def store(tmp_path):
    """A single-file .rl store with the test graph, closed after writing."""
    path = str(tmp_path / "spike.rl")
    con = relate.connect(path)
    rows(con, "CREATE INDEX coll_name IF NOT EXISTS FOR (c:Collection) ON (c.name)")
    rows(con, "UNWIND $names AS n MERGE (:Collection {name: n})", {"names": COLLECTIONS})
    rows(
        con,
        """
        UNWIND $edges AS e
        MATCH (a:Collection {name: e[0]}), (b:Collection {name: e[1]})
        MERGE (a)-[r:JOINS {field: e[2]}]->(b)
        SET r.confidence = e[3],
            r.class = CASE WHEN e[3] >= 0.8 THEN 'confirmed'
                           WHEN e[3] >= 0.5 THEN 'probable' ELSE 'weak' END,
            r.type_names = ['objectId', 'string'],
            r.type_counts = [88, 12]
        """,
        {"edges": [list(e) for e in EDGES]},
    )
    if not con.autocommit:
        con.commit()
    con.close()
    return path


def test_store_is_single_file(store):
    import os

    assert os.path.isfile(store)


def test_list_properties_round_trip(store):
    con = relate.connect(store, read_only=True)
    got = rows(con, "MATCH ()-[r:JOINS {field: 'run_ids'}]->() RETURN r.type_names AS n, r.type_counts AS c")
    con.close()
    assert got[0]["n"] == ["objectId", "string"]
    assert got[0]["c"] == [88, 12]


def test_map_properties_are_rejected(tmp_path):
    """Relate, like Neo4j, refuses maps as property values. Store parallel lists instead."""
    con = relate.connect(str(tmp_path / "m.rl"))
    with pytest.raises(relate.Error):
        rows(con, "CREATE (:Field {types: {objectId: 1}})")
    con.close()


def test_hop_count_shortest_path_picks_weak_edge(store):
    """Documents the trap: built-in shortestPath ignores confidence."""
    con = relate.connect(store, read_only=True)
    got = rows(
        con,
        """
        MATCH p = shortestPath((a:Collection {name: 'batch_jobs'})-[:JOINS*..6]-(b:Collection {name: 'workflow_qc_results'}))
        RETURN [n IN nodes(p) | n.name] AS hops
        """,
    )
    con.close()
    assert got[0]["hops"] == ["batch_jobs", "workflow_qc_results"]


def test_weighted_path_in_cypher(store):
    """The query Seams will use: skip weak edges, rank by summed (1 - confidence)."""
    con = relate.connect(store, read_only=True)
    got = rows(
        con,
        """
        MATCH p = (a:Collection {name: $a})-[:JOINS*1..5]-(b:Collection {name: $b})
        WHERE all(r IN relationships(p) WHERE r.class <> 'weak')
        RETURN [n IN nodes(p) | n.name] AS hops,
               [r IN relationships(p) | [startNode(r).name, r.field, endNode(r).name]] AS steps,
               reduce(c = 0.0, r IN relationships(p) | c + 1 - r.confidence) AS cost
        ORDER BY cost LIMIT 1
        """,
        {"a": "batch_jobs", "b": "workflow_qc_results"},
    )
    con.close()
    assert got[0]["hops"] == CORRECT_PATH
    assert got[0]["steps"][0] == ["batch_assets", "batch_id", "batch_jobs"]
    assert got[0]["cost"] == pytest.approx(0.17)


def test_shortest_k_supported(store):
    con = relate.connect(store, read_only=True)
    got = rows(
        con,
        """
        MATCH p = SHORTEST 2 (a:Collection {name: 'batch_jobs'})-[:JOINS]-+(b:Collection {name: 'workflow_qc_results'})
        RETURN [n IN nodes(p) | n.name] AS hops
        """,
    )
    con.close()
    assert [r["hops"] for r in got] == [["batch_jobs", "workflow_qc_results"], CORRECT_PATH]


def test_read_only_refuses_writes(store):
    con = relate.connect(store, read_only=True)
    assert rows(con, "MATCH (c:Collection) RETURN count(c) AS n")[0]["n"] == len(COLLECTIONS)
    with pytest.raises(relate.Error):
        rows(con, "CREATE (:X)")
    con.close()


def test_writer_blocked_while_reader_open(store):
    """`seams scan` cannot run while `relate serve` holds the store. Stop the MCP server first."""
    reader = relate.connect(store, read_only=True)
    try:
        with pytest.raises(relate.Error, match="locked"):
            w = relate.connect(store)
            rows(w, "MERGE (:Collection {name: 'new_one'})")
    finally:
        reader.close()
