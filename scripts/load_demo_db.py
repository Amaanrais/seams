"""Load the demo database from examples/payments_db into a local MongoDB.

This is the 30-collection database shown in the demo video. All data is synthetic.
Load it to browse it in MongoDB Compass, or to scan it live with `seams scan --uri`.

Usage: uv run python scripts/load_demo_db.py [--uri mongodb://localhost:27017] [--db seams_large]
The database named by --db is dropped and reloaded, so it must start with "seams_".
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from bson import json_util
from pymongo import MongoClient

DEMO_DIR = Path(__file__).resolve().parent.parent / "examples" / "payments_db"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--uri", default="mongodb://localhost:27017")
    parser.add_argument("--db", default="seams_large")
    args = parser.parse_args()
    if not args.db.startswith("seams_"):
        print(f"refusing to drop {args.db!r}: the database name must start with 'seams_'", file=sys.stderr)
        return 2
    files = sorted(DEMO_DIR.glob("*.json"))
    if not files:
        print(f"no <collection>.json files in {DEMO_DIR}", file=sys.stderr)
        return 2
    client = MongoClient(args.uri, serverSelectionTimeoutMS=5000)
    client.drop_database(args.db)
    total = 0
    for file in files:
        docs = json_util.loads(file.read_text(encoding="utf-8"))
        client[args.db][file.stem].insert_many(docs)
        total += len(docs)
    print(f"Loaded {len(files)} collections, {total} documents into {args.uri}/{args.db}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
