"""Render a JoinPath as a MongoDB aggregation pipeline. Owner: outputs task."""

from __future__ import annotations

from typing import Any

from seams.models import Hazard, JoinPath, PathStep

Stage = dict[str, Any]

_ARRAY_SUFFIXES = ("_ids", "Ids", "_refs", "Refs")


def _looks_like_array(field_name: str) -> bool:
    """JoinPath does not record whether a field is an array, so go by the naming convention."""
    leaf = field_name.rsplit(".", 1)[-1]
    return leaf.endswith(_ARRAY_SUFFIXES) or leaf == "ids"


def _has_hazard(step: PathStep, hazards: list[Hazard], kind: str) -> bool:
    """True if `kind` applies to this hop, from the step itself or the hazard list."""
    if kind in step.hazards:
        return True
    for h in hazards:
        if h.type != kind:
            continue
        if h.reference_id is not None and h.reference_id == step.reference_id:
            return True
        if h.path is not None and (
            (h.collection == step.from_collection and h.path == step.local_field)
            or (h.collection == step.to_collection and h.path == step.foreign_field)
        ):
            return True
    return False


def _coercion_stage(local_field: str) -> Stage:
    """Cast a mixed ObjectId/string field to ObjectId in place."""
    ref = f"${local_field}"
    if _looks_like_array(local_field):
        value: Any = {"$map": {
            "input": ref, "as": "v",
            "in": {"$convert": {"input": "$$v", "to": "objectId", "onError": None}},
        }}
    else:
        value = {"$toObjectId": ref}
    return {"$addFields": {local_field: value}}


def render_pipeline(path: JoinPath, hazards: list[Hazard]) -> list[dict]:
    """One $lookup + $unwind per hop, with a coercion stage first on MIXED_TYPE hops.

    Each hop joins into a field named after the target collection, so later hops reach
    through it with dotted paths (e.g. "workflow_runs.batch_id"). Array-ness of a
    local field is inferred from its name (`*_ids`, `*Ids`).
    """
    stages: list[Stage] = []
    used: set[str] = set()
    prefix = ""
    for step in path.steps:
        alias, n = step.to_collection, 1
        while alias in used or alias == path.start:
            n += 1
            alias = f"{step.to_collection}_{n}"
        used.add(alias)

        local = f"{prefix}{step.local_field}"
        if _has_hazard(step, hazards, "MIXED_TYPE"):
            stages.append(_coercion_stage(local))
        stages.append({"$lookup": {
            "from": step.to_collection,
            "localField": local,
            "foreignField": step.foreign_field,
            "as": alias,
        }})
        stages.append({"$unwind": {
            "path": f"${alias}",
            "preserveNullAndEmptyArrays": _has_hazard(step, hazards, "ORPHAN"),
        }})
        prefix = f"{alias}."
    return stages
