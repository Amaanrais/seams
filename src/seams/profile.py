"""Field profiler. Owner: profiler task."""

from __future__ import annotations

from pathlib import Path

from seams.models import CollectionProfile


def profile_json_dir(directory: Path, sample: int = 500, seed: int = 42) -> list[CollectionProfile]:
    """Profile every <collection>.json (Extended JSON array) in directory."""
    raise NotImplementedError


def profile_mongo(uri: str, db: str, sample: int = 500) -> list[CollectionProfile]:
    """Profile a live database read-only with $sample. Never stores document bodies."""
    raise NotImplementedError
