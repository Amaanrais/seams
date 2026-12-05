"""Relate store: the only module that opens .rl files. Owner: store task."""

from __future__ import annotations

from pathlib import Path

from seams.models import Hazard, JoinPath, ScanResult


def write_scan(store_path: Path, scan: ScanResult) -> None:
    """Replace the store's contents with this scan (nodes and relationships per CLAUDE.md)."""
    raise NotImplementedError


def find_join_path(store_path: Path, start: str, end: str, include_weak: bool = False,
                   max_hops: int = 5) -> JoinPath | None:
    """Lowest-cost path (sum of 1 - confidence) over JOINS edges, computed in Cypher."""
    raise NotImplementedError


def list_hazards(store_path: Path, hazard_type: str | None = None) -> list[Hazard]:
    """All hazards, high severity first."""
    raise NotImplementedError


def explain_collection(store_path: Path, name: str) -> dict:
    """Fields, inbound and outbound references, and hazards for one collection."""
    raise NotImplementedError
