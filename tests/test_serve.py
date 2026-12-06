"""The `seams serve` proxy: serves a snapshot and picks up rescans without a reconnect."""

from __future__ import annotations

import io
import json
import os
import queue
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
import relate

from seams.serve import JOIN_HINT, Proxy
from seams.store import GUIDE_TEXT

FAKE_SERVER = r"""
import json, sys
content = open(sys.argv[1], errors="replace").read()
initialized = False
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("method") == "notifications/initialized":
        initialized = True
    if "id" not in msg:
        continue
    if msg["method"] == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "fake"}}
    elif msg["method"] == "tools/list":
        result = {"tools": [{"name": "read_cypher", "description": "Run Cypher."},
                            {"name": "get_schema", "description": "Get the schema."}]}
    else:
        result = {"store": content, "initialized": initialized}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
"""


class Session:
    """An agent talking to a Proxy over pipes, with timeouts so a bug cannot hang the suite."""

    def __init__(self, tmp_path: Path, store: Path) -> None:
        script = tmp_path / "fake_server.py"
        script.write_text(FAKE_SERVER)
        in_r, in_w = os.pipe()
        out_r, out_w = os.pipe()
        self.proxy = Proxy(store, lambda db: [sys.executable, str(script), str(db)],
                           os.fdopen(out_w, "wb"), log=io.StringIO())
        self.writer = os.fdopen(in_w, "wb")
        self.lines: queue.Queue[bytes] = queue.Queue()
        self.result: list[int] = []
        reader = os.fdopen(out_r, "rb")
        threading.Thread(target=lambda: [self.lines.put(x) for x in reader], daemon=True).start()
        self.thread = threading.Thread(
            target=lambda: self.result.append(self.proxy.run(os.fdopen(in_r, "rb"))), daemon=True)
        self.thread.start()
        self.next_id = 0

    def send(self, msg: dict[str, Any]) -> None:
        self.writer.write(json.dumps(msg).encode() + b"\n")
        self.writer.flush()

    def request(self, method: str) -> dict[str, Any]:
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": {}})
        reply = json.loads(self.lines.get(timeout=20))
        assert reply["id"] == self.next_id
        return reply["result"]

    def handshake(self) -> None:
        self.initialize_result = self.request("initialize")
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def close(self) -> None:
        self.writer.close()
        self.thread.join(timeout=20)


@pytest.fixture
def session(tmp_path: Path):
    store = tmp_path / "seams.rl"
    store.write_text("scan 1")
    s = Session(tmp_path, store)
    s.handshake()
    yield s, store
    s.close()


def _rescan(store: Path, text: str) -> None:
    tmp = store.with_name("next.rl")
    tmp.write_text(text)
    os.replace(tmp, store)


def test_serves_a_snapshot_not_the_store(session) -> None:
    s, store = session
    assert s.request("tools/call") == {"store": "scan 1", "initialized": True}
    assert s.proxy.child is not None and s.proxy.child.snapshot != store


def test_rescan_is_picked_up_on_the_next_request(session) -> None:
    s, store = session
    s.request("tools/call")
    old = s.proxy.child.snapshot
    _rescan(store, "scan 2")
    assert s.request("tools/call") == {"store": "scan 2", "initialized": True}
    assert not old.exists()


def test_in_place_write_is_picked_up(session) -> None:
    s, store = session
    s.request("tools/call")
    store.write_text("scan 2, written in place")
    assert s.request("tools/call")["store"] == "scan 2, written in place"


def test_no_switch_while_a_request_is_in_flight(session) -> None:
    s, store = session
    s.proxy.inflight.add('"pending"')
    _rescan(store, "scan 2")
    assert s.request("tools/call")["store"] == "scan 1"
    s.proxy.inflight.discard('"pending"')
    assert s.request("tools/call")["store"] == "scan 2"


def test_closing_removes_snapshots(tmp_path: Path) -> None:
    store = tmp_path / "seams.rl"
    store.write_text("scan 1")
    s = Session(tmp_path, store)
    s.handshake()
    s.request("tools/call")
    s.close()
    assert s.result == [0]
    assert not s.proxy.dir.exists()


def _descriptions(result: dict[str, Any]) -> dict[str, str]:
    return {t["name"]: t["description"] for t in result["tools"]}


def test_initialize_result_carries_instructions(session) -> None:
    s, _ = session  # the fake store is not a Relate file, so this is the fallback
    assert s.initialize_result["instructions"] == GUIDE_TEXT
    assert s.initialize_result["serverInfo"] == {"name": "fake"}


def test_instructions_come_from_the_snapshots_guide(tmp_path: Path) -> None:
    store = tmp_path / "seams.rl"
    con = relate.connect(str(store))
    con.execute("CREATE (:Guide {text: 'guide from the store'})", {})
    if not con.autocommit:
        con.commit()
    con.close()
    s = Session(tmp_path, store)
    try:
        s.handshake()
        assert s.initialize_result["instructions"] == "guide from the store"
    finally:
        s.close()


def test_read_cypher_description_points_at_join_recipes(session) -> None:
    s, _ = session
    assert _descriptions(s.request("tools/list")) == {
        "read_cypher": "Run Cypher." + JOIN_HINT, "get_schema": "Get the schema."}


def test_nothing_is_duplicated_after_a_reload(session) -> None:
    s, store = session
    s.request("tools/list")
    _rescan(store, "scan 2")
    # `request` checks the next line answers this id, so a leaked replayed reply would fail it.
    assert _descriptions(s.request("tools/list"))["read_cypher"] == "Run Cypher." + JOIN_HINT
    assert s.request("tools/call")["store"] == "scan 2"
    s.close()
    assert s.lines.empty()
    assert s.proxy.annotate == {}
