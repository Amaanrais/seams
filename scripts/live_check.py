"""Check Seams against a real MongoDB using the bundled fixtures.

Loads fixtures/collections into a scratch database, scans it with `seams scan --uri`,
compares the result with the fixture-mode scan, then runs every stored join recipe as a
real aggregation and reports its row count next to a naive pipeline without type fixes.

Usage: uv run python scripts/live_check.py [--uri mongodb://localhost:27017] [--db seams_live_check]
The database named by --db is dropped and reloaded, so it must start with "seams_".
"""

from __future__ import annotations

import argparse
import copy
import subprocess
import sys
import tempfile
from itertools import permutations
from pathlib import Path

from bson import json_util
from pymongo import MongoClient

from seams.pipeline import render_pipeline
from seams.store import list_hazards, list_references, read_recipes

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures" / "collections"


def load(client: MongoClient, db: str) -> list[str]:
    client.drop_database(db)
    names = []
    for file in sorted(FIXTURES.glob("*.json")):
        docs = json_util.loads(file.read_text(encoding="utf-8"))
        client[db][file.stem].insert_many(docs)
        names.append(file.stem)
    return names


def scan(store: Path, *source: str) -> None:
    subprocess.run(["seams", "scan", *source, "--sample", "100000", "--store", str(store)], check=True,
                   stdout=subprocess.DEVNULL)


def summary(store: Path) -> tuple[dict[str, str], dict[str, int]]:
    refs = {r.id: r.cls for r in list_references(store)}
    hazards = {h.id: h.count for h in list_hazards(store)}
    return refs, hazards


def compare(live: Path, fixture: Path) -> bool:
    (lr, lh), (fr, fh) = summary(live), summary(fixture)
    ok = lr == fr and lh.keys() == fh.keys()
    print(f"references: live {len(lr)}, fixture {len(fr)}")
    print(f"hazards:    live {len(lh)}, fixture {len(fh)}")
    for k in sorted(lr.keys() ^ fr.keys()):
        print(f"  reference only in {'live' if k in lr else 'fixture'}: {k}")
    for k in sorted(k for k in lr.keys() & fr.keys() if lr[k] != fr[k]):
        print(f"  reference class differs: {k} live={lr[k]} fixture={fr[k]}")
    for k in sorted(lh.keys() ^ fh.keys()):
        print(f"  hazard only in {'live' if k in lh else 'fixture'}: {k}")
    for k in sorted(k for k in lh.keys() & fh.keys() if lh[k] != fh[k]):
        print(f"  hazard count differs: {k} live={lh[k]} fixture={fh[k]}")
    return ok


def run_recipes(client: MongoClient, db: str, store: Path, names: list[str]) -> bool:
    hazards = list_hazards(store)
    ok, ran = True, 0
    for a, b in permutations(names, 2):
        for path in read_recipes(store, a, b).paths:
            ran += 1
            label = " -> ".join([path.start] + [s.to_collection for s in path.steps])
            try:
                rows = len(list(client[db][a].aggregate(render_pipeline(path, hazards))))
            except Exception as e:  # noqa: BLE001
                ok = False
                print(f"ERROR  {label}: {e}")
                continue
            naive_path = copy.deepcopy(path)
            for s in naive_path.steps:
                s.hazards = []
            naive = len(list(client[db][a].aggregate(render_pipeline(naive_path, []))))
            if rows == 0:
                ok = False
                print(f"EMPTY  {label}")
            elif rows != naive:
                print(f"FIXED  {label}: {rows} rows (naive pipeline: {naive})")
    print(f"recipes run: {ran}")
    return ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--uri", default="mongodb://localhost:27017")
    ap.add_argument("--db", default="seams_live_check")
    args = ap.parse_args()
    if not args.db.startswith("seams_"):
        sys.exit("--db must start with 'seams_': this script drops it")

    client: MongoClient = MongoClient(args.uri, serverSelectionTimeoutMS=3000)
    try:
        names = load(client, args.db)
        with tempfile.TemporaryDirectory() as tmp:
            live, fixture = Path(tmp) / "live.rl", Path(tmp) / "fixture.rl"
            scan(live, "--uri", args.uri, "--db", args.db)
            scan(fixture, "--from-json", str(FIXTURES))
            same = compare(live, fixture)
            runs = run_recipes(client, args.db, live, names)
    finally:
        client.close()
    print("PASS" if same and runs else "FAIL")
    return 0 if same and runs else 1


if __name__ == "__main__":
    sys.exit(main())
