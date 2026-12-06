"""Hazard detection. Owner: hazards task.

``detect_hazards(profiles, references)`` applies the six rules from CLAUDE.md and returns
``Hazard`` objects (ids as documented in models.py). Pure and deterministic: no I/O.

Notes on the rules:
- MIXED_TYPE and ORPHAN look only at fields that are the source of a non-weak reference.
- Counts are scaled from the sample to the collection (``doc_count / sampled``).
- ORPHAN is computed from per-value occurrences (``FieldProfile.value_counts``): ratio =
  occurrences of dangling values / occurrences of all kept values, which is how the fixtures'
  ground truth defines count. Only if a field has more than ``profile.MAX_VALUES`` distinct
  values is this a sample-based estimate. Profiles without ``value_counts`` fall back to
  treating every distinct value as occurring once.
- NAMING_DRIFT folds plural id suffixes into singular ones (``x_ids`` == ``x_id``).
- UNREFERENCED means a collection with no reference in or out.
"""

from __future__ import annotations

import re
from collections import defaultdict

from seams import profile
from seams.models import CollectionProfile, FieldProfile, Hazard, Reference

MIXED_MIN_SHARE = 0.01        # each of ObjectId / string must exceed this share
ORPHAN_MIN_RATIO = 0.01       # more than 1% missing
ORPHAN_HIGH_RATIO = 0.10      # high above 10%
LOW_CONFIDENCE_MAX = 0.8

_ID_TYPES = ("objectId", "string")
_INDEX_SUFFIX = re.compile(r"(_index|_idx|_pos|_position|Index|Idx|Pos|Position)$")

GUIDANCE: dict[str, str] = {
    "MIXED_TYPE": (
        "{path} mixes ObjectId and string values ({pct}% are strings): "
        "$toObjectId the string rows before $lookup."
    ),
    "ORPHAN": (
        "About {pct}% of {path} values point at {target} documents that do not exist: "
        "use $lookup then filter, and expect empty joins or rows dropped by inner joins."
    ),
    "NAMING_DRIFT": "{target} is referenced as {names}: query every name.",
    "ARRAY_INDEX": "{path} is a position in {array}[], not a document reference: do not $lookup on it.",
    "UNREFERENCED": (
        "{collection} has no inferred references in or out: do not assume it joins to "
        "anything; confirm with the data owner."
    ),
    "LOW_CONFIDENCE": (
        "{reference} is only {pct}% confident: verify with a sample $lookup before relying on it."
    ),
}


def detect_hazards(profiles: list[CollectionProfile], references: list[Reference]) -> list[Hazard]:
    """Return every hazard found, sorted by (type, id) for stable output."""
    by_name = {p.name: p for p in profiles}
    strong = [r for r in references if r.cls != "weak"]
    hazards: list[Hazard] = []
    for ref in strong:
        src = by_name.get(ref.source_collection)
        fp = _field(src, ref.source_path) if src else None
        if src is None or fp is None:
            continue
        hazards += _mixed_type(src, fp, ref)
        hazards += _orphan(src, fp, ref, by_name.get(ref.target_collection))
    hazards += _naming_drift(strong)
    for p in profiles:
        hazards += _array_index(p)
    hazards += _unreferenced(profiles, references)
    hazards += _low_confidence(references)
    return sorted(hazards, key=lambda h: (h.type, h.id))


def _field(cp: CollectionProfile, path: str) -> FieldProfile | None:
    return next((f for f in cp.fields if f.path == path), None)


def _scale(cp: CollectionProfile) -> float:
    return cp.doc_count / cp.sampled if cp.sampled else 1.0


def _type_counts(fp: FieldProfile) -> dict[str, int]:
    """Value-level type counts: element types for arrays, field types otherwise."""
    return fp.element_types if fp.is_array and fp.element_types else fp.types


def _mixed_type(cp: CollectionProfile, fp: FieldProfile, ref: Reference) -> list[Hazard]:
    counts = _type_counts(fp)
    oid, string = counts.get("objectId", 0), counts.get("string", 0)
    total = oid + string
    if not total or oid / total <= MIXED_MIN_SHARE or string / total <= MIXED_MIN_SHARE:
        return []
    ratio = string / total
    return [
        Hazard(
            id=f"MIXED_TYPE:{fp.key}",
            type="MIXED_TYPE",
            severity="high",
            collection=cp.name,
            path=fp.path,
            reference_id=ref.id,
            count=round(string * _scale(cp)),
            ratio=round(ratio, 4),
            guidance=GUIDANCE["MIXED_TYPE"].format(path=fp.path, pct=round(ratio * 100)),
        )
    ]


def _orphan(
    cp: CollectionProfile, fp: FieldProfile, ref: Reference, target: CollectionProfile | None
) -> list[Hazard]:
    if target is None or ref.target_key != "_id" or not target.id_values:
        return []
    if target.sampled < target.doc_count:
        # Only a sample of the target's ids is known here; the overlap was resolved
        # against the whole target collection, so it is the reliable miss rate.
        ratio = round(1.0 - ref.overlap, 4)
        base = sum(_type_counts(fp).get(t, 0) for t in _ID_TYPES)
        if ratio <= ORPHAN_MIN_RATIO or not base:
            return []
        return [_orphan_hazard(cp, fp, ref, ratio, base)]
    known = {v.lower() for v in target.id_values}
    weights = fp.value_counts if len(fp.value_counts) == len(fp.values) else None
    seen: list[str] = []
    occurrences: list[int] = []
    for i, (v, t) in enumerate(zip(fp.values, fp.value_types)):
        if t in _ID_TYPES:
            seen.append(str(v).lower())
            occurrences.append(weights[i] if weights else 1)
    if not seen:
        return []
    counts = _type_counts(fp)
    base = sum(counts.get(t, 0) for t in _ID_TYPES)
    if weights:
        # Occurrence-based: share of kept occurrences that dangle (exact unless truncated).
        total = sum(occurrences)
        ratio = sum(n for v, n in zip(seen, occurrences) if v not in known) / total
        if ratio <= ORPHAN_MIN_RATIO:
            return []
        base = base if len(seen) < profile.MAX_VALUES and base else total
        return [_orphan_hazard(cp, fp, ref, ratio, base)]
    missing = sum(1 for v in seen if v not in known)
    if len(seen) < profile.MAX_VALUES and base:
        # Every distinct value was kept: each dangling value occurs at least once, and
        # dangling ids are almost always unique, so this is a tight lower bound.
        ratio = min(missing / base, 1.0)
    else:
        # Truncated value list: extrapolate the share of missing distinct values.
        ratio = missing / len(seen)
    if ratio <= ORPHAN_MIN_RATIO:
        return []
    return [_orphan_hazard(cp, fp, ref, ratio, base)]


def _orphan_hazard(
    cp: CollectionProfile, fp: FieldProfile, ref: Reference, ratio: float, base: int
) -> Hazard:
    return Hazard(
        id=f"ORPHAN:{fp.key}",
        type="ORPHAN",
        severity="high" if ratio > ORPHAN_HIGH_RATIO else "medium",
        collection=cp.name,
        path=fp.path,
        reference_id=ref.id,
        count=round(ratio * base * _scale(cp)),
        ratio=round(ratio, 4),
        guidance=GUIDANCE["ORPHAN"].format(
            path=fp.path, pct=round(ratio * 100), target=ref.target_collection
        ),
    )


def _fold_name(path: str) -> str:
    """Last path segment with plural id suffixes folded: run_ids -> run_id, runIds -> runId."""
    name = path.rsplit(".", 1)[-1]
    return re.sub(r"(_|(?<=[a-z]))(ids|Ids|refs|Refs)$", lambda m: m.group(1) + m.group(2)[:-1], name)


def _naming_drift(refs: list[Reference]) -> list[Hazard]:
    names: dict[str, set[str]] = defaultdict(set)
    for r in refs:
        names[r.target_collection].add(_fold_name(r.source_path))
    out: list[Hazard] = []
    for target, found in sorted(names.items()):
        if len(found) < 2:
            continue
        aliases = sorted(found)
        out.append(
            Hazard(
                id=f"NAMING_DRIFT:{target}",
                type="NAMING_DRIFT",
                severity="medium",
                collection=target,
                count=len(aliases),
                ratio=0.0,
                guidance=GUIDANCE["NAMING_DRIFT"].format(
                    target=target, names=" and ".join(aliases) if len(aliases) == 2 else ", ".join(aliases)
                ),
                aliases=aliases,
            )
        )
    return out


def _array_index(cp: CollectionProfile) -> list[Hazard]:
    arrays = {f.path for f in cp.fields if f.is_array}
    out: list[Hazard] = []
    for fp in cp.fields:
        ints = fp.types.get("int", 0) + fp.types.get("long", 0)
        if fp.is_array or not ints or ints < sum(fp.types.values()) * 0.8:
            continue
        m = _INDEX_SUFFIX.search(fp.path)
        if not m:
            continue
        stem = fp.path[: m.start()]
        sibling = next((s for s in (stem + "s", stem + "es", stem) if s in arrays and s != fp.path), None)
        if sibling is None:
            continue
        out.append(
            Hazard(
                id=f"ARRAY_INDEX:{fp.key}",
                type="ARRAY_INDEX",
                severity="medium",
                collection=cp.name,
                path=fp.path,
                count=round(ints * _scale(cp)),
                ratio=round(fp.presence, 4),
                guidance=GUIDANCE["ARRAY_INDEX"].format(path=fp.path, array=sibling),
            )
        )
    return out


def _unreferenced(profiles: list[CollectionProfile], refs: list[Reference]) -> list[Hazard]:
    linked = {r.source_collection for r in refs} | {r.target_collection for r in refs}
    return [
        Hazard(
            id=f"UNREFERENCED:{p.name}",
            type="UNREFERENCED",
            severity="low",
            collection=p.name,
            guidance=GUIDANCE["UNREFERENCED"].format(collection=p.name),
        )
        for p in profiles
        if p.name not in linked
    ]


def _low_confidence(refs: list[Reference]) -> list[Hazard]:
    out: list[Hazard] = []
    for r in refs:
        if r.cls != "probable" or r.confidence >= LOW_CONFIDENCE_MAX:
            continue
        out.append(
            Hazard(
                id=f"LOW_CONFIDENCE:{r.source_collection}.{r.source_path}",
                type="LOW_CONFIDENCE",
                severity="medium",
                collection=r.source_collection,
                path=r.source_path,
                reference_id=r.id,
                ratio=round(r.confidence, 4),
                guidance=GUIDANCE["LOW_CONFIDENCE"].format(
                    reference=r.id, pct=round(r.confidence * 100)
                ),
            )
        )
    return out
