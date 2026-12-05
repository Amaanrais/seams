"""Render a JoinPath as a MongoDB aggregation pipeline. Owner: outputs task."""

from __future__ import annotations

from typing import Any

from seams.models import Hazard, JoinPath, PathStep

Stage = dict[str, Any]


def _matching(step: PathStep, hazards: list[Hazard], kind: str) -> list[Hazard]:
    """Hazards of `kind` recorded against this hop's reference or its fields."""
    return [
        h for h in hazards
        if h.type == kind and (
            (h.reference_id is not None and h.reference_id == step.reference_id)
            or (h.path is not None and (
                (h.collection == step.from_collection and h.path == step.local_field)
                or (h.collection == step.to_collection and h.path == step.foreign_field)))
        )
    ]


def _has_hazard(step: PathStep, hazards: list[Hazard], kind: str) -> bool:
    """True if `kind` applies to this hop, from the step itself or the hazard list."""
    return kind in step.hazards or bool(_matching(step, hazards, kind))


def _keeps_orphans(step: PathStep, hazards: list[Hazard]) -> bool:
    """Only a forward hop (child -> parent) can keep orphans: the child is the row we hold.

    Walking backward, an orphan child has no parent to be reached from, so it cannot
    appear in the result whatever `preserveNullAndEmptyArrays` says.
    """
    return step.forward and _has_hazard(step, hazards, "ORPHAN")


def pipeline_notes(path: JoinPath, hazards: list[Hazard]) -> list[str]:
    """Caveats for rendered pipelines: orphan children dropped on backward hops."""
    notes: list[str] = []
    for step in path.steps:
        if step.forward or not _has_hazard(step, hazards, "ORPHAN"):
            continue
        child, ref = step.to_collection, step.foreign_field
        found = _matching(step, hazards, "ORPHAN")
        share = (f"{found[0].ratio:.1%} of {child} documents ({found[0].count} docs)"
                 if found else f"Some {child} documents")
        notes.append(
            f"{share} are orphans: {child}.{ref} points at no {step.from_collection} "
            f"document, so they will not appear in this result.")
    return notes


def _coercion_stage(local_field: str, is_array: bool) -> Stage:
    """Cast a mixed ObjectId/string field to ObjectId in place."""
    ref = f"${local_field}"
    if is_array:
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
    local field comes from `PathStep.is_array`.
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
            stages.append(_coercion_stage(local, step.is_array))
        stages.append({"$lookup": {
            "from": step.to_collection,
            "localField": local,
            "foreignField": step.foreign_field,
            "as": alias,
        }})
        stages.append({"$unwind": {
            "path": f"${alias}",
            "preserveNullAndEmptyArrays": _keeps_orphans(step, hazards),
        }})
        prefix = f"{alias}."
    return stages
