"""Field profiler. Owner: profiler task.

Both entry points stream documents through the same `_Accumulator`, so a JSON export and a
live database produce identical profiles. Only per-path statistics and up to
`MAX_VALUES` distinct sample values per path are kept; document bodies are discarded.
"""

from __future__ import annotations

import datetime as dt
import random
import re
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

from bson import Binary, Decimal128, ObjectId, json_util
from bson.int64 import Int64
from pymongo import MongoClient

from seams.models import CollectionProfile, FieldProfile

MAX_VALUES = 1000
BATCH_SIZE = 500

_HEX24 = re.compile(r"^[0-9a-fA-F]{24}$")
_INT32_MIN, _INT32_MAX = -(2**31), 2**31 - 1


def _bson_type(value: Any) -> str:
    """Map a Python/BSON value to a BsonType name from models.py."""
    if value is None:
        return "null"
    if isinstance(value, ObjectId):
        return "objectId"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, Int64):
        return "long"
    if isinstance(value, int):
        return "int" if _INT32_MIN <= value <= _INT32_MAX else "long"
    if isinstance(value, float):
        return "double"
    if isinstance(value, (Decimal128, Decimal)):
        return "decimal"
    if isinstance(value, str):
        return "string"
    if isinstance(value, dt.datetime):
        return "date"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, (list, tuple)):
        return "array"
    if isinstance(value, (Binary, bytes)):
        return "binData"
    return "other"


def _is_hexish(value: Any, type_name: str) -> bool:
    return type_name == "objectId" or (type_name == "string" and bool(_HEX24.match(value)))


def _storable(value: Any, type_name: str) -> Any | None:
    """JSON-friendly sample value, or None if this type is not worth keeping."""
    if type_name == "objectId":
        return str(value)
    if type_name in ("string", "int", "long", "double", "bool"):
        return int(value) if type_name == "long" else value
    if type_name == "date":
        return value.isoformat()
    if type_name == "decimal":
        return str(value)
    return None


def _id_hex(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


class _PathStats:
    __slots__ = ("types", "docs", "is_array", "element_types", "preferred", "other")

    def __init__(self) -> None:
        self.types: dict[str, int] = {}
        self.docs = 0
        self.is_array = False
        self.element_types: dict[str, int] = {}
        # Insertion-ordered distinct values: (value, type) pairs. ObjectId/hex values
        # are kept separately so they are never crowded out by other values.
        self.preferred: dict[tuple[Any, str], int] = {}
        self.other: dict[tuple[Any, str], int] = {}

    def add_value(self, value: Any, type_name: str) -> None:
        stored = _storable(value, type_name)
        if stored is None:
            return
        # Key includes the type so True/1 and "1"/1 stay distinct.
        key = (stored, type_name)
        bucket = self.preferred if _is_hexish(value, type_name) else self.other
        if key in bucket:
            bucket[key] += 1
        elif len(bucket) < MAX_VALUES:
            bucket[key] = 1


class _Accumulator:
    """Streams documents for one collection into per-path statistics."""

    def __init__(self, name: str, doc_count: int) -> None:
        self.name = name
        self.doc_count = doc_count
        self.sampled = 0
        self.paths: dict[str, _PathStats] = {}
        self.id_values: list[str] = []

    def add(self, doc: dict[str, Any]) -> None:
        self.sampled += 1
        hex_id = _id_hex(doc.get("_id"))
        if hex_id is not None:
            self.id_values.append(hex_id)
        present: set[str] = set()
        self._walk_object(doc, "", False, present)
        for path in present:
            self.paths[path].docs += 1

    def _stats(self, path: str) -> _PathStats:
        stats = self.paths.get(path)
        if stats is None:
            stats = self.paths[path] = _PathStats()
        return stats

    def _walk_object(self, obj: dict[str, Any], prefix: str, in_array: bool, present: set[str]) -> None:
        for key, value in obj.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            self._walk_value(value, path, in_array, present)

    def _walk_value(self, value: Any, path: str, in_array: bool, present: set[str]) -> None:
        type_name = _bson_type(value)
        stats = self._stats(path)
        present.add(path)
        stats.types[type_name] = stats.types.get(type_name, 0) + 1
        if in_array:
            stats.is_array = True
        if type_name == "object":
            self._walk_object(value, path, in_array, present)
        elif type_name == "array":
            stats.is_array = True
            self._walk_elements(value, path, stats, present)
        else:
            stats.add_value(value, type_name)

    def _walk_elements(self, items: Iterable[Any], path: str, stats: _PathStats, present: set[str]) -> None:
        for item in items:
            elem_type = _bson_type(item)
            stats.element_types[elem_type] = stats.element_types.get(elem_type, 0) + 1
            if elem_type == "object":
                self._walk_object(item, path, True, present)
            elif elem_type == "array":
                self._walk_elements(item, path, stats, present)
            else:
                stats.add_value(item, elem_type)

    def finish(self) -> CollectionProfile:
        fields: list[FieldProfile] = []
        denom = self.sampled or 1
        for path in sorted(self.paths):
            stats = self.paths[path]
            pairs = list(stats.preferred.items())
            pairs += list(stats.other.items())[: MAX_VALUES - len(pairs)]
            leaves = sum(
                n for counts in (stats.types, stats.element_types)
                for t, n in counts.items() if t not in ("array", "object", "null")
            )
            fields.append(
                FieldProfile(
                    collection=self.name,
                    path=path,
                    types=dict(stats.types),
                    presence=stats.docs / denom,
                    is_array=stats.is_array,
                    element_types=dict(stats.element_types),
                    values=[k[0] for k, _ in pairs],
                    value_types=[k[1] for k, _ in pairs],
                    value_counts=[n for _, n in pairs],
                    avg_array_length=leaves / stats.docs if stats.is_array else 0.0,
                )
            )
        return CollectionProfile(
            name=self.name,
            doc_count=self.doc_count,
            sampled=self.sampled,
            fields=fields,
            id_values=self.id_values,
        )


class ExportFormatError(ValueError):
    """A <collection>.json file that is not a JSON array or one document per line."""


def load_json_docs(file: Path) -> list[dict[str, Any]]:
    """Documents from a mongoexport file: a JSON array (--jsonArray), one document, or one per line."""
    text = Path(file).read_text(encoding="utf-8")
    try:
        docs = json_util.loads(text) if text.strip() else []
    except ValueError:
        docs = []
        for n, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                docs.append(json_util.loads(line))
            except ValueError as e:
                raise ExportFormatError(f"{file}: line {n} is not valid JSON ({e})") from None
    if isinstance(docs, dict):
        docs = [docs]
    if not isinstance(docs, list) or not all(isinstance(d, dict) for d in docs):
        raise ExportFormatError(f"{file}: expected JSON documents (objects)")
    return docs


def profile_json_dir(directory: Path, sample: int = 500, seed: int = 42) -> list[CollectionProfile]:
    """Profile every <collection>.json (mongoexport output, array or one doc per line) in directory."""
    profiles: list[CollectionProfile] = []
    for file in sorted(Path(directory).glob("*.json")):
        docs = load_json_docs(file)
        chosen = random.Random(seed).sample(docs, min(sample, len(docs)))
        acc = _Accumulator(file.stem, len(docs))
        for doc in chosen:
            acc.add(doc)
        profiles.append(acc.finish())
    return profiles


def profile_mongo(uri: str, db: str, sample: int = 500) -> list[CollectionProfile]:
    """Profile a live database read-only with $sample. Never stores document bodies."""
    client: MongoClient = MongoClient(uri)
    try:
        database = client[db]
        profiles: list[CollectionProfile] = []
        for name in sorted(database.list_collection_names()):
            if name.startswith("system."):
                continue
            coll = database[name]
            acc = _Accumulator(name, coll.count_documents({}))
            cursor = coll.aggregate(
                [{"$sample": {"size": sample}}], allowDiskUse=True, batchSize=BATCH_SIZE
            )
            for doc in cursor:  # streamed in batches; each doc is dropped after add()
                acc.add(doc)
            profiles.append(acc.finish())
        return profiles
    finally:
        client.close()
