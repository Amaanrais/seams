"""render_pipeline tests with hand-built JoinPath and Hazard objects."""

from __future__ import annotations

from seams.models import Hazard, JoinPath, PathStep
from seams.pipeline import render_pipeline


def _step(frm: str, to: str, local: str, foreign: str = "_id", hazards: list[str] | None = None,
          ref_id: str = "r") -> PathStep:
    return PathStep(from_collection=frm, to_collection=to, local_field=local,
                    foreign_field=foreign, reference_id=ref_id, confidence=0.9,
                    hazards=hazards or [])


def test_empty_path_gives_empty_pipeline() -> None:
    assert render_pipeline(JoinPath(start="a", end="a"), []) == []


def test_single_hop_lookup_then_unwind() -> None:
    path = JoinPath(start="assets", end="jobs", steps=[_step("assets", "jobs", "job_id")])
    assert render_pipeline(path, []) == [
        {"$lookup": {"from": "jobs", "localField": "job_id", "foreignField": "_id", "as": "jobs"}},
        {"$unwind": {"path": "$jobs", "preserveNullAndEmptyArrays": False}},
    ]


def test_second_hop_uses_dotted_field_from_previous_alias() -> None:
    path = JoinPath(start="a", end="c", steps=[
        _step("a", "b", "b_id", ref_id="r1"),
        _step("b", "c", "c_id", ref_id="r2"),
    ])
    stages = render_pipeline(path, [])
    assert [list(s)[0] for s in stages] == ["$lookup", "$unwind", "$lookup", "$unwind"]
    assert stages[2]["$lookup"]["localField"] == "b.c_id"
    assert stages[2]["$lookup"]["as"] == "c"


def test_orphan_preserves_unmatched_rows() -> None:
    path = JoinPath(start="a", end="b", steps=[_step("a", "b", "b_id", ref_id="r1")])
    orphan = Hazard(id="ORPHAN:a.b_id", type="ORPHAN", severity="high", collection="a",
                    path="b_id", reference_id="r1")
    stages = render_pipeline(path, [orphan])
    assert stages[1]["$unwind"]["preserveNullAndEmptyArrays"] is True


def test_orphan_on_other_hop_does_not_leak() -> None:
    path = JoinPath(start="a", end="c", steps=[
        _step("a", "b", "b_id", ref_id="r1"),
        _step("b", "c", "c_id", ref_id="r2"),
    ])
    orphan = Hazard(id="ORPHAN:b.c_id", type="ORPHAN", severity="high", collection="b",
                    path="c_id", reference_id="r2")
    stages = render_pipeline(path, [orphan])
    assert stages[1]["$unwind"]["preserveNullAndEmptyArrays"] is False
    assert stages[3]["$unwind"]["preserveNullAndEmptyArrays"] is True


def test_mixed_type_scalar_gets_safe_object_id_cast() -> None:
    path = JoinPath(start="a", end="b", steps=[_step("a", "b", "b_id", hazards=["MIXED_TYPE"])])
    stages = render_pipeline(path, [])
    assert stages[0] == {"$addFields": {"b_id": {"$convert": {"input": "$b_id", "to": "objectId", "onError": None}}}}
    assert "$lookup" in stages[1]


def test_mixed_type_array_gets_map_convert_on_error_null() -> None:
    step = _step("a", "r", "run_ids", hazards=["MIXED_TYPE"])
    step.is_array = True
    path = JoinPath(start="a", end="r", steps=[step])
    coerce = render_pipeline(path, [])[0]["$addFields"]["run_ids"]["$map"]
    assert coerce["input"] == "$run_ids"
    assert coerce["in"]["$convert"] == {"input": "$$v", "to": "objectId", "onError": None}


def test_array_name_without_flag_is_still_scalar() -> None:
    step = _step("a", "r", "run_ids", hazards=["MIXED_TYPE"])
    stage = render_pipeline(JoinPath(start="a", end="r", steps=[step]), [])[0]
    assert stage == {"$addFields": {"run_ids": {"$convert": {"input": "$run_ids", "to": "objectId", "onError": None}}}}


def test_mixed_type_found_via_hazard_list_and_dotted_on_later_hop() -> None:
    path = JoinPath(start="a", end="c", steps=[
        _step("a", "b", "b_id", ref_id="r1"),
        _step("b", "c", "c_id", ref_id="r2"),
    ])
    mixed = Hazard(id="MIXED_TYPE:b.c_id", type="MIXED_TYPE", severity="medium",
                   collection="b", path="c_id")
    stages = render_pipeline(path, [mixed])
    assert stages[2] == {"$addFields": {"b.c_id": {"$convert": {"input": "$b.c_id", "to": "objectId", "onError": None}}}}


def test_backward_mixed_type_matches_both_id_forms() -> None:
    step = _step("clients", "projects", "_id", "client_id", hazards=["MIXED_TYPE"])
    step.forward = False
    stages = render_pipeline(JoinPath(start="clients", end="projects", steps=[step]), [])
    assert stages[0] == {"$addFields": {"_seams_key": ["$_id", {"$toString": "$_id"}]}}
    assert stages[1]["$lookup"]["localField"] == "_seams_key"
    assert stages[1]["$lookup"]["foreignField"] == "client_id"
    assert stages[-1] == {"$unset": "_seams_key"}


def test_repeated_collection_gets_unique_alias() -> None:
    path = JoinPath(start="a", end="a", steps=[
        _step("a", "b", "b_id", ref_id="r1"),
        _step("b", "a", "a_id", ref_id="r2"),
    ])
    stages = render_pipeline(path, [])
    assert stages[2]["$lookup"]["as"] == "a_2"


def test_orphan_on_backward_hop_is_not_preserved_and_is_noted() -> None:
    from seams.pipeline import pipeline_notes

    step = _step("b", "a", "_id", foreign="b_id", ref_id="r1")
    step.forward = False
    path = JoinPath(start="b", end="a", steps=[step])
    orphan = Hazard(id="ORPHAN:a.b_id", type="ORPHAN", severity="medium", collection="a",
                    path="b_id", reference_id="r1", count=15, ratio=0.03)
    assert render_pipeline(path, [orphan])[1]["$unwind"]["preserveNullAndEmptyArrays"] is False
    notes = pipeline_notes(path, [orphan])
    assert len(notes) == 1 and "3.0% of a documents" in notes[0] and "will not appear" in notes[0]


def test_no_notes_without_orphans_or_on_forward_hops() -> None:
    from seams.pipeline import pipeline_notes

    path = JoinPath(start="a", end="b", steps=[_step("a", "b", "b_id", ref_id="r1")])
    orphan = Hazard(id="ORPHAN:a.b_id", type="ORPHAN", severity="high", collection="a",
                    path="b_id", reference_id="r1", ratio=0.2)
    assert pipeline_notes(path, [orphan]) == [] and pipeline_notes(path, []) == []
