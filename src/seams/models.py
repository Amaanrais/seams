"""Shared data contract between Seams modules.

Every module passes these dataclasses, never raw dicts. Changes here must be additive:
add optional fields with defaults; never rename or remove.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

# BSON type names as reported by the profiler.
BsonType = Literal[
    "objectId", "string", "int", "long", "double", "decimal", "bool",
    "date", "null", "object", "array", "binData", "other",
]

RefClass = Literal["confirmed", "probable", "weak"]
Cardinality = Literal["one-to-one", "one-to-many", "many-to-many", "unknown"]
HazardType = Literal[
    "MIXED_TYPE", "ORPHAN", "NAMING_DRIFT", "ARRAY_INDEX", "UNREFERENCED", "LOW_CONFIDENCE",
]
Severity = Literal["high", "medium", "low"]
AMBIGUITY_MARGIN = 0.1


@dataclass
class FieldProfile:
    """One dot-notation path in one collection, from a sample of documents."""

    collection: str
    path: str                                   # e.g. "client_id", "meta.owner_id", "run_ids"
    types: dict[str, int] = field(default_factory=dict)          # BSON type -> count
    presence: float = 0.0                       # share of sampled docs that have the path
    is_array: bool = False
    element_types: dict[str, int] = field(default_factory=dict)  # for arrays: element type -> count
    # Up to 200 distinct values kept for overlap checks. ObjectIds are stored as their
    # 24-char hex string with type recorded in `value_types` at the same index.
    values: list[Any] = field(default_factory=list)
    value_types: list[str] = field(default_factory=list)
    # Occurrences of each kept value in the sample (parallel to `values`).
    value_counts: list[int] = field(default_factory=list)
    # For arrays (is_array): average values per sampled document that has the path.
    avg_array_length: float = 0.0

    @property
    def key(self) -> str:
        return f"{self.collection}.{self.path}"


@dataclass
class CollectionProfile:
    name: str
    doc_count: int
    sampled: int
    fields: list[FieldProfile] = field(default_factory=list)
    # Hex strings of every sampled _id, for overlap resolution in fixture mode.
    id_values: list[str] = field(default_factory=list)


@dataclass
class Evidence:
    id: str
    kind: Literal["data", "code"]
    hit_ratio: float | None = None
    file: str | None = None
    line: int | None = None
    snippet: str | None = None


@dataclass
class Reference:
    """An inferred link: source_collection.source_path -> target_collection.target_key."""

    id: str                                     # "<source_collection>.<source_path>-><target_collection>"
    source_collection: str
    source_path: str
    target_collection: str
    target_key: str = "_id"
    confidence: float = 0.0
    overlap: float = 0.0
    name_match: bool = False
    type_match: bool = False
    cardinality: Cardinality = "unknown"
    cls: RefClass = "weak"                      # stored in Relate as property `class`
    evidence: list[Evidence] = field(default_factory=list)
    fanout: float = 0.0                         # average source documents per target document
    avg_array_length: float = 0.0               # ids per document for array fields, else 0
    # Confidence used for path cost: leaves out type consistency, because pipelines coerce
    # mixed types. None means "same as confidence".
    path_confidence: float | None = None


@dataclass
class Hazard:
    id: str                                     # "<TYPE>:<collection>.<path>" or "<TYPE>:<collection>"
    type: HazardType
    severity: Severity
    collection: str
    path: str | None = None
    reference_id: str | None = None
    count: int = 0
    ratio: float = 0.0
    guidance: str = ""
    aliases: list[str] = field(default_factory=list)   # NAMING_DRIFT: every field name used


@dataclass
class PathStep:
    """One $lookup hop. Always expressed from the collection you are coming from."""

    from_collection: str
    to_collection: str
    local_field: str
    foreign_field: str
    reference_id: str
    confidence: float
    hazards: list[str] = field(default_factory=list)   # hazard types on this hop
    is_array: bool = False                      # local_field holds an array of ids
    forward: bool = True                        # walks a reference child -> parent (source -> target)
    meaning: str = ""                           # plain-English reading of the hop


@dataclass
class JoinPath:
    start: str
    end: str
    steps: list[PathStep] = field(default_factory=list)
    cost: float = 0.0                           # sum of (1 - path_confidence)
    meaning: str = ""                           # plain-English description of the whole path
    est_rows_per_start: float = 0.0             # estimated result rows per start document
    shared_parents: list[str] = field(default_factory=list)  # climbed to, then back down from


@dataclass
class PathSearch:
    """k cheapest paths plus direct references; if ambiguous: narrow, hops, rows, cost."""

    start: str
    end: str
    paths: list[JoinPath] = field(default_factory=list)
    ambiguous: bool = False                     # another path costs within AMBIGUITY_MARGIN of the best
    via: str | None = None                      # collection the paths were forced through


@dataclass
class ScanResult:
    source: str                                 # URI without credentials, or fixture dir
    scanned_at: str                             # ISO 8601 UTC
    sample_size: int
    collections: list[CollectionProfile] = field(default_factory=list)
    references: list[Reference] = field(default_factory=list)
    hazards: list[Hazard] = field(default_factory=list)
    duration_ms: int = 0


@dataclass
class GroundTruth:
    """What the fixture generator planted. Tests compare inference output against this."""

    references: list[Reference] = field(default_factory=list)
    hazards: list[Hazard] = field(default_factory=list)
