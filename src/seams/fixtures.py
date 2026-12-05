"""Synthetic fixture generator. Owner: fixtures task.

Writes one JSON file per collection (MongoDB Extended JSON, so ObjectIds survive as
{"$oid": "..."}) plus ground_truth.json describing every planted reference and hazard.
"""

from __future__ import annotations

from pathlib import Path

from seams.models import GroundTruth


def generate(out_dir: Path, seed: int = 42) -> GroundTruth:
    """Write 10 collections and ground_truth.json to out_dir; return the ground truth.

    Must plant at least 12 confirmed references and exactly these 6 hazards:
    2 MIXED_TYPE, 2 ORPHAN, 1 NAMING_DRIFT, 1 ARRAY_INDEX. Same seed -> identical files.
    """
    raise NotImplementedError


def load_ground_truth(path: Path) -> GroundTruth:
    """Read ground_truth.json back into a GroundTruth."""
    raise NotImplementedError
