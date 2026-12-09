"""Reference inference. Owner: inference task.

Turns field profiles into `Reference` objects: finds candidate fields (by name or by
ObjectId-like values), measures overlap against the *full* set of target `_id`s through an
`IdResolver` (never only the sampled ids), scores, classifies and sets cardinality.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable, Protocol

import inflection
from bson import ObjectId

from seams.models import (
    CollectionProfile,
    Evidence,
    FieldProfile,
    Reference,
)
from seams.profile import load_json_docs

HEX_RATIO_MIN = 0.8
MIN_OVERLAP = 0.2          # below this a named candidate is forced weak; unnamed is dropped
MONGO_BATCH = 200
ONE_TO_ONE_MIN_VALUES = 10

_HEX24 = re.compile(r"^[0-9a-fA-F]{24}$")
_SUFFIX = re.compile(r"^(?P<stem>.+?)(?:_ids?|_refs?|Ids?|Refs?)$")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SCALAR_ID_TYPES = ("objectId", "string", "int", "long")


class IdResolver(Protocol):
    """Looks up which of `values` exist as `_id` in `collection` (all docs, not a sample)."""

    def resolve(self, collection: str, values: Iterable[Any]) -> set[Any]:
        """Return the subset of `values` that is present as an `_id` in `collection`."""
        ...


def _norm(value: Any) -> str:
    text = str(value)
    return text.lower() if _HEX24.match(text) else text


class JsonIdResolver:
    """Resolver backed by a folder of `<collection>.json` Extended JSON exports."""

    def __init__(self, directory: Path) -> None:
        self._ids: dict[str, set[str]] = {}
        for file in sorted(Path(directory).glob("*.json")):
            docs = load_json_docs(file)
            self._ids[file.stem] = {
                _norm(d["_id"]) for d in docs if isinstance(d, dict) and "_id" in d
            }

    def resolve(self, collection: str, values: Iterable[Any]) -> set[Any]:
        ids = self._ids.get(collection, set())
        return {v for v in values if _norm(v) in ids}


class MongoIdResolver:
    """Resolver backed by a live `pymongo.database.Database`, using batched `$in` queries."""

    def __init__(self, database: Any, batch_size: int = MONGO_BATCH) -> None:
        self._db = database
        self._batch = batch_size

    def resolve(self, collection: str, values: Iterable[Any]) -> set[Any]:
        distinct = list(dict.fromkeys(values))
        found: set[str] = set()
        coll = self._db[collection]
        for i in range(0, len(distinct), self._batch):
            chunk = distinct[i : i + self._batch]
            probes: list[Any] = []
            for v in chunk:
                if isinstance(v, str) and _HEX24.match(v):
                    probes.append(ObjectId(v))   # hex strings coerced to ObjectId
                probes.append(v)
            for doc in coll.find({"_id": {"$in": probes}}, {"_id": 1}):
                found.add(_norm(doc["_id"]))
        return {v for v in distinct if _norm(v) in found}


# --- name handling -----------------------------------------------------------------------


def _forms(token: str) -> frozenset[str]:
    """The token and its singular, so movies matches movie and people matches person."""
    return frozenset({token, inflection.singularize(token)})


def _tokens(name: str) -> list[frozenset[str]]:
    snake = _CAMEL.sub("_", name).lower()
    return [_forms(t) for t in snake.split("_") if t]


def _same(a: list[frozenset[str]], b: list[frozenset[str]]) -> bool:
    return len(a) == len(b) and all(x & y for x, y in zip(a, b))


def _stem(path: str) -> str | None:
    """Stem of the last path segment if it has a reference suffix (x_id, xIds, xRef...)."""
    last = path.rsplit(".", 1)[-1]
    m = _SUFFIX.match(last)
    return m.group("stem") if m else None


def _name_tier(stem_tokens: list[frozenset[str]], collection: str) -> int | None:
    """0 = whole name, 1 = trailing tokens, 2 = leading tokens, 3 = inside,
    4 = role-qualified (stem ends with the whole name: shipping_address -> addresses);
    None = no match."""
    col = _tokens(collection)
    n = len(stem_tokens)
    if not n:
        return None
    if n > len(col):
        return 4 if _same(stem_tokens[-len(col):], col) else None
    if _same(stem_tokens, col):
        return 0
    if _same(col[-n:], stem_tokens):
        return 1
    if _same(col[:n], stem_tokens):
        return 2
    if any(_same(col[i : i + n], stem_tokens) for i in range(len(col) - n + 1)):
        return 3
    return None


def _name_tokens(path: str) -> list[frozenset[str]]:
    stem = _stem(path)
    return _tokens(stem if stem is not None else path.rsplit(".", 1)[-1])


# --- field analysis ----------------------------------------------------------------------


def _is_hex(value: Any, vtype: str) -> bool:
    return vtype == "objectId" or (
        vtype == "string" and isinstance(value, str) and bool(_HEX24.match(value))
    )


def _id_like_values(f: FieldProfile) -> list[tuple[Any, str]]:
    seen: dict[Any, str] = {}
    for v, t in zip(f.values, f.value_types):
        if t in _SCALAR_ID_TYPES:
            seen.setdefault(v, t)
    return list(seen.items())


def _type_counts(f: FieldProfile) -> dict[str, int]:
    counts: dict[str, int] = {}
    for src in (f.types, f.element_types):
        for t, c in src.items():
            if t not in ("array", "object", "null"):
                counts[t] = counts.get(t, 0) + c
    return counts


def _type_consistency(f: FieldProfile, hex_target: bool) -> float:
    counts = _type_counts(f)
    total = sum(counts.values())
    if not total:
        return 0.0
    if hex_target:
        return counts.get("objectId", 0) / total
    return max(counts.values()) / total


def _cardinality(f: FieldProfile, source: CollectionProfile, n_values: int) -> str:
    if f.is_array:
        return "many-to-many"
    non_null = sum(_type_counts(f).values())
    if (
        source.sampled == source.doc_count
        and non_null >= ONE_TO_ONE_MIN_VALUES
        and n_values == non_null
    ):
        return "one-to-one"
    return "one-to-many"


def _classify(confidence: float, overlap: float) -> str:
    if overlap < MIN_OVERLAP:
        return "weak"
    return "confirmed" if confidence >= 0.8 else "probable" if confidence >= 0.5 else "weak"


def infer_references(
    profiles: list[CollectionProfile],
    resolver: IdResolver,
    code_hits: dict[str, float] | None = None,
) -> list[Reference]:
    """Infer references between collections.

    `code_hits` optionally lists reference ids with code evidence (+0.1 confidence, capped
    at 1.0). Output is sorted by reference id.
    """
    by_name = {p.name: p for p in profiles}
    refs: list[Reference] = []
    for source in profiles:
        for f in source.fields:
            if f.path == "_id":
                continue
            ref = _infer_field(source, f, by_name, resolver)
            if ref is None:
                continue
            if code_hits and ref.id in code_hits:
                ref.confidence = min(1.0, round(ref.confidence + 0.1, 4))
                ref.path_confidence = min(1.0, round(ref.path_confidence + 0.1, 4))
                ref.cls = _classify(ref.confidence, ref.overlap)  # type: ignore[assignment]
            refs.append(ref)
    return sorted(refs, key=lambda r: r.id)


def _infer_field(
    source: CollectionProfile,
    f: FieldProfile,
    by_name: dict[str, CollectionProfile],
    resolver: IdResolver,
) -> Reference | None:
    pairs = _id_like_values(f)
    values = [v for v, _ in pairs]
    hex_ratio = (sum(_is_hex(v, t) for v, t in pairs) / len(pairs)) if pairs else 0.0
    is_hex = hex_ratio >= HEX_RATIO_MIN

    stem = _stem(f.path)
    stem_tokens = _name_tokens(f.path)
    # (collection, tier) for every collection the field name points at.
    named: list[tuple[str, int]] = []
    if stem is not None or is_hex:
        for name in by_name:
            tier = _name_tier(stem_tokens, name)
            if tier is not None:
                named.append((name, tier))
    name_candidate = stem is not None and bool(named)
    if not name_candidate and not is_hex:
        return None

    cache: dict[str, float] = {}

    def overlap_for(target: str) -> float:
        if target not in cache:
            hits = resolver.resolve(target, values) if values else set()
            cache[target] = len(hits) / len(values) if values else 0.0
        return cache[target]

    best: tuple[str, float, bool] | None = None   # target, overlap, name_match
    if name_candidate:
        ov, _, target = max((overlap_for(t), -tier, t) for t, tier in named)
        best = (target, ov, True)
    if (best is None or best[1] < MIN_OVERLAP) and is_hex:
        ov, _, target = max((overlap_for(t), _neg(t), t) for t in by_name)
        if ov >= MIN_OVERLAP:
            best = (target, ov, any(t == target for t, _ in named))
    if best is None:
        return None
    target, overlap, name_match = best

    ids = by_name[target].id_values
    target_hex = bool(ids) and all(_HEX24.match(i) for i in ids[:5])
    consistency = _type_consistency(f, target_hex)
    base = 0.6 * overlap + 0.25 * (1.0 if name_match else 0.0)
    confidence = round(min(1.0, base + 0.15 * consistency), 4)
    return Reference(
        id=f"{source.name}.{f.path}->{target}",
        source_collection=source.name,
        source_path=f.path,
        target_collection=target,
        target_key="_id",
        confidence=confidence,
        # overlap is measured after type coercion, so mixed types cost nothing here
        path_confidence=round(min(1.0, base + 0.15), 4),
        overlap=round(overlap, 4),
        name_match=name_match,
        type_match=consistency >= 0.8,
        cardinality=_cardinality(f, source, len(values)),  # type: ignore[arg-type]
        cls=_classify(confidence, overlap),  # type: ignore[arg-type]
        evidence=[
            Evidence(id=f"data:{source.name}.{f.path}", kind="data", hit_ratio=round(overlap, 4))
        ],
    )


def _neg(name: str) -> list[int]:
    """Sort key making the alphabetically first collection win ties under max()."""
    return [-ord(c) for c in name]
