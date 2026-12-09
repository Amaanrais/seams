"""Relate store: the only module that opens .rl files. Owner: store task."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import inflection
import relate

from seams.models import (
    AMBIGUITY_MARGIN, CollectionProfile, Hazard, JoinPath, PathSearch, PathStep, Reference,
    ScanResult,
)

Row = dict[str, Any]


@contextmanager
def _connect(store_path: Path, read_only: bool) -> Iterator[Any]:
    """Open the store and always close it, committing on a clean write."""
    path = Path(store_path)
    if read_only and not path.exists():
        raise FileNotFoundError(f"No Seams store at {path}. Run `seams scan` first.")
    con = relate.connect(str(path), read_only=read_only)
    try:
        yield con
        if not read_only and not con.autocommit:
            con.commit()
    finally:
        con.close()


def _rows(con: Any, query: str, params: dict[str, Any] | None = None) -> list[Row]:
    cur = con.execute(query, params or {})
    return cur.fetchall() if cur.description else []


def write_scan(store_path: Path, scan: ScanResult) -> None:
    """Replace the store's contents with this scan (nodes and relationships per CLAUDE.md).

    Builds a new file beside the store and swaps it in with one rename, so readers (and
    `seams serve`) never see a half-written store and never block the scan.
    """
    final = Path(store_path)
    final.parent.mkdir(parents=True, exist_ok=True)
    path = final.with_name(f".{final.stem}.{os.getpid()}.tmp.rl")  # .rl keeps single-file mode
    path.unlink(missing_ok=True)
    try:
        _write_scan(path, scan)
        if final.exists() and graph_hash(path) == graph_hash(final):
            return  # same graph: leave the existing file untouched
        os.replace(path, final)
    finally:
        path.unlink(missing_ok=True)


def graph_hash(store_path: Path) -> str:
    """Hash of every node (labels, properties) and relationship, independent of file bytes."""
    with _connect(store_path, read_only=True) as con:
        nodes = _rows(con, "MATCH (n) RETURN labels(n) AS l, properties(n) AS p")
        rels = _rows(con, "MATCH (a)-[r]->(b) RETURN labels(a) AS al, properties(a) AS ap, "
                          "type(r) AS t, properties(r) AS rp, labels(b) AS bl, properties(b) AS bp")
    lines = sorted(json.dumps(r, sort_keys=True, default=str) for r in nodes)
    lines += sorted("R" + json.dumps(r, sort_keys=True, default=str) for r in rels)
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def _write_scan(path: Path, scan: ScanResult) -> None:

    collections = [
        {"name": c.name, "doc_count": c.doc_count, "sampled": c.sampled}
        for c in scan.collections
    ]
    fields = []
    for c in scan.collections:
        for f in c.fields:
            names = sorted(f.types)
            fields.append({
                "key": f.key,
                "collection": f.collection,
                "path": f.path,
                "type_names": names,
                "type_counts": [f.types[n] for n in names],
                "presence": f.presence,
                "is_array": f.is_array,
            })
    doc_counts = {c.name: c.doc_count for c in scan.collections}
    lengths = {f.key: f.avg_array_length
               for c in scan.collections for f in c.fields if f.is_array}

    def fanout(r: Reference) -> float:
        """Average source (child) documents per target (parent) document."""
        parents = doc_counts.get(r.target_collection, 0)
        per_child = lengths.get(f"{r.source_collection}.{r.source_path}", 1.0)
        return doc_counts.get(r.source_collection, 0) * per_child / parents if parents else 0.0

    refs = [
        {
            "id": r.id,
            "source_collection": r.source_collection,
            "source_path": r.source_path,
            "source_key": f"{r.source_collection}.{r.source_path}",
            "target_collection": r.target_collection,
            "target_key": r.target_key,
            "confidence": r.confidence,
            "path_confidence": (r.confidence if r.path_confidence is None
                                else r.path_confidence),
            "overlap": r.overlap,
            "name_match": r.name_match,
            "type_match": r.type_match,
            "cardinality": r.cardinality,
            "cls": r.cls,
            "fanout": fanout(r),
            "avg_array_length": lengths.get(f"{r.source_collection}.{r.source_path}", 0.0),
        }
        for r in scan.references
    ]
    evidence = [
        {
            "ref_id": r.id, "id": e.id, "kind": e.kind, "file": e.file,
            "line": e.line, "snippet": e.snippet, "hit_ratio": e.hit_ratio,
        }
        for r in scan.references for e in r.evidence
    ]
    hazards = [
        {
            "id": h.id,
            "type": h.type,
            "severity": h.severity,
            "collection": h.collection,
            "path": h.path,
            "field_key": f"{h.collection}.{h.path}" if h.path else None,
            "reference_id": h.reference_id,
            "count": h.count,
            "ratio": h.ratio,
            "guidance": h.guidance,
            "aliases": list(h.aliases),
        }
        for h in scan.hazards
    ]

    with _connect(path, read_only=False) as con:
        _rows(con, "MATCH (n) DETACH DELETE n")
        for label, key in [("Scan", "scanned_at"), ("Collection", "name"), ("Field", "key"),
                           ("Reference", "id"), ("Hazard", "id"), ("Evidence", "id")]:
            _rows(con, f"CREATE INDEX {label.lower()}_{key} IF NOT EXISTS "
                       f"FOR (n:{label}) ON (n.{key})")

        _rows(con, """
            MERGE (s:Scan {scanned_at: $scanned_at})
            SET s.source = $source, s.sample_size = $sample_size,
                s.collections = $names, s.duration_ms = $duration_ms
            """, {
            "scanned_at": scan.scanned_at, "source": scan.source,
            "sample_size": scan.sample_size, "duration_ms": scan.duration_ms,
            "names": [c.name for c in scan.collections],
        })
        _rows(con, """
            UNWIND $rows AS row
            MERGE (c:Collection {name: row.name})
            SET c.doc_count = row.doc_count, c.sampled = row.sampled
            WITH c
            MATCH (s:Scan)
            MERGE (s)-[:PRODUCED]->(c)
            """, {"rows": collections})
        _rows(con, """
            UNWIND $rows AS row
            MERGE (f:Field {key: row.key})
            SET f.collection = row.collection, f.path = row.path,
                f.type_names = row.type_names, f.type_counts = row.type_counts,
                f.presence = row.presence, f.is_array = row.is_array
            WITH f, row
            MATCH (c:Collection {name: row.collection})
            MERGE (c)-[:HAS_FIELD]->(f)
            """, {"rows": fields})
        _rows(con, """
            UNWIND $rows AS row
            MERGE (r:Reference {id: row.id})
            SET r.source_collection = row.source_collection,
                r.source_path = row.source_path,
                r.target_collection = row.target_collection,
                r.target_key = row.target_key,
                r.confidence = row.confidence, r.overlap = row.overlap,
                r.name_match = row.name_match, r.type_match = row.type_match,
                r.cardinality = row.cardinality, r.class = row.cls,
                r.fanout = row.fanout, r.avg_array_length = row.avg_array_length,
                r.path_confidence = row.path_confidence
            """, {"rows": refs})
        _rows(con, """
            UNWIND $rows AS row
            MATCH (r:Reference {id: row.id}), (f:Field {key: row.source_key})
            MERGE (r)-[:FROM]->(f)
            """, {"rows": refs})
        _rows(con, """
            UNWIND $rows AS row
            MATCH (r:Reference {id: row.id}), (c:Collection {name: row.target_collection})
            MERGE (r)-[:TO]->(c)
            """, {"rows": refs})
        _rows(con, """
            UNWIND $rows AS row
            MATCH (a:Collection {name: row.source_collection}),
                  (b:Collection {name: row.target_collection})
            MERGE (a)-[j:JOINS {ref_id: row.id}]->(b)
            SET j.field = row.source_path, j.confidence = row.confidence, j.class = row.cls,
                j.path_confidence = row.path_confidence
            """, {"rows": refs})
        _rows(con, """
            UNWIND $rows AS row
            MATCH (r:Reference {id: row.ref_id})
            MERGE (e:Evidence {id: row.id})
            SET e.kind = row.kind, e.file = row.file, e.line = row.line,
                e.snippet = row.snippet, e.hit_ratio = row.hit_ratio
            MERGE (r)-[:EVIDENCED_BY]->(e)
            """, {"rows": evidence})
        _rows(con, """
            UNWIND $rows AS row
            MERGE (h:Hazard {id: row.id})
            SET h.type = row.type, h.severity = row.severity, h.count = row.count,
                h.ratio = row.ratio, h.guidance = row.guidance,
                h.collection = row.collection, h.path = row.path,
                h.reference_id = row.reference_id, h.aliases = row.aliases
            """, {"rows": hazards})
        _rows(con, """
            UNWIND $rows AS row
            MATCH (h:Hazard {id: row.id}), (f:Field {key: row.field_key})
            MERGE (h)-[:ON_FIELD]->(f)
            """, {"rows": hazards})
        _rows(con, """
            UNWIND $rows AS row
            MATCH (h:Hazard {id: row.id}), (r:Reference {id: row.reference_id})
            MERGE (h)-[:ON_REFERENCE]->(r)
            """, {"rows": hazards})
        _rows(con, "CREATE (:Guide {text: $text})", {"text": GUIDE_TEXT})

    write_recipes(path, scan.hazards)


GUIDE_TEXT = (
    "This server is a MongoDB join map built by Seams. To join two collections, do NOT compute "
    "paths from JOINS or Reference yourself. Run: "
    "MATCH (r:JoinRecipe {from: $a, to: $b}) RETURN r ORDER BY r.rank. "
    "Each recipe has hops, cost, broad, shared_parents, est_rows_per_start, hazard_types, "
    "meaning and a ready aggregation pipeline in pipeline_json (a JSON string; parse it and use "
    "it as given, because it already contains the type fixes). r.broad is true when the path "
    "goes up a reference (single id or array of ids) and later comes back down from that "
    "collection, so it also returns other records' rows under the collections listed in "
    "r.shared_parents. r.est_rows_per_start estimates the result rows for one start document. "
    "Rank is not a recommendation: r.recommended is true only when the pair is unambiguous. "
    "When r.ambiguous is true, recommended is false on every candidate and rank lists narrow "
    "ones first, then fewer hops, then fewer est_rows_per_start, then cost: choose by meaning. "
    "Read every meaning and "
    "pick the one that matches the user's question, preferring narrow recipes (broad = false) "
    "over broad ones. Per-hop references: (r)-[u:USES]->(ref:Reference), ordered by u.step; "
    "ref.fanout is the average number of referencing documents per referenced document. "
    "Hazards hang off references: (:Hazard)-[:ON_REFERENCE]->(ref:Reference); read their "
    "guidance before running a pipeline."
)
MAX_RECIPES_PER_PAIR = 5  # plus any direct reference not among them


def _climbs(steps: list[PathStep], i: int) -> bool:
    """True when hop i comes back down from a collection the previous hop went up to."""
    prev = steps[i - 1] if i else None
    return (not steps[i].forward and prev is not None and prev.forward
            and prev.to_collection == steps[i].from_collection)


def shared_parents(path: JoinPath) -> list[str]:
    """Collections the path goes up to (scalar or array reference) and comes back down from."""
    return [s.from_collection for i, s in enumerate(path.steps) if _climbs(path.steps, i)]


def is_broad_path(path: JoinPath) -> bool:
    """True when the path returns rows under a shared parent, not only the start's own."""
    return bool(shared_parents(path))


def _estimate_rows(steps: list[PathStep], refs: dict[str, Row]) -> float:
    """Average result rows per start document: fan-out going down, array length going up."""
    rows = 1.0
    for s in steps:
        ref = refs.get(s.reference_id, {})
        if not s.forward:
            rows *= ref.get("fanout") or 0.0
        elif s.is_array:
            rows *= ref.get("avg_array_length") or 0.0
    return round(rows, 4)


def _records(start: str, steps: list[PathStep]) -> str:
    """Noun phrase for what the hops reach, e.g. "the sessions on this order's tickets"."""
    own = f"this {_singular(start)}"
    phrase = own
    for i, s in enumerate(steps):
        many, one = s.to_collection, _singular(s.to_collection)
        if _climbs(steps, i):
            phrase = f"every {one} at {phrase}"
        elif s.forward and s.is_array:
            phrase = f"the {many} on {phrase}"
        else:
            noun = one if s.forward else many
            phrase = f"{own}'s {noun}" if phrase == own else f"the {noun} of {phrase}"
    return phrase


def _path_meaning(path: JoinPath) -> str:
    """One sentence that tells candidate paths apart: scope first, then the route."""
    steps = path.steps
    route = f" Route: {' -> '.join([path.start] + [s.to_collection for s in steps])}."
    climbs = [i for i in range(len(steps)) if _climbs(steps, i)]
    if climbs:
        last = climbs[-1]
        scope = _records(path.start, steps[:last + 1])
        if last < len(steps) - 1:
            after = [s.to_collection for s in steps[last + 1:-1]]
            scope = f"{path.end} for {scope}" + (f", through {', '.join(after)}" if after else "")
        return f"{scope} (shared at: {', '.join(shared_parents(path))}).{route}"
    via = [s.to_collection for s in steps[:-1]]
    through = f", through {', '.join(via)}" if via else ""
    return (f"{path.end} for this {_singular(path.start)}'s own records only{through} "
            f"(narrow: never goes up a reference and back down).{route}")


def write_recipes(store_path: Path, hazards: list[Hazard], max_hops: int = 5) -> int:
    """Precompute JoinRecipe nodes for every ordered pair of connected collections: the
    MAX_RECIPES_PER_PAIR cheapest paths plus every direct reference between the two.

    Reads the finished graph first (a writer cannot open a store a reader holds), then
    writes the recipes in a second connection. Returns the number written.
    """
    from seams.pipeline import render_pipeline

    recipes: list[dict[str, Any]] = []
    uses: list[dict[str, Any]] = []
    with _connect(store_path, read_only=True) as con:
        names = sorted(r["name"] for r in _rows(con, "MATCH (c:Collection) RETURN c.name AS name"))
        for a in names:
            for b in names:
                if a == b:
                    continue
                search = _search(con, a, b, MAX_RECIPES_PER_PAIR, False, max_hops, None)
                for rank, p in enumerate(search.paths, 1):
                    rid = f"{a}->{b}#{rank}"
                    recipes.append({
                        "id": rid, "from": a, "to": b, "rank": rank, "hops": len(p.steps),
                        "cost": round(p.cost, 6), "ambiguous": search.ambiguous,
                        "recommended": not search.ambiguous and rank == 1, "broad": is_broad_path(p),
                        "shared_parents": p.shared_parents,
                        "est_rows_per_start": p.est_rows_per_start,
                        "meaning": p.meaning,
                        "pipeline_json": json.dumps(render_pipeline(p, hazards)),
                        "hazard_types": sorted({t for s in p.steps for t in s.hazards}),
                    })
                    uses += [
                        {"rid": rid, "ref_id": s.reference_id, "step": n, "from": s.from_collection,
                         "to": s.to_collection, "forward": s.forward, "is_array": s.is_array,
                         "meaning": s.meaning}
                        for n, s in enumerate(p.steps, 1)
                    ]
    if not recipes:
        return 0
    with _connect(store_path, read_only=False) as con:
        _rows(con, "CREATE INDEX joinrecipe_id IF NOT EXISTS FOR (n:JoinRecipe) ON (n.id)")
        _rows(con, """
            UNWIND $rows AS row
            MERGE (r:JoinRecipe {id: row.id})
            SET r.`from` = row.from, r.`to` = row.to, r.rank = row.rank, r.hops = row.hops,
                r.cost = row.cost, r.ambiguous = row.ambiguous,
                r.recommended = row.recommended, r.broad = row.broad, r.meaning = row.meaning,
                r.shared_parents = row.shared_parents,
                r.est_rows_per_start = row.est_rows_per_start,
                r.pipeline_json = row.pipeline_json, r.hazard_types = row.hazard_types
            """, {"rows": recipes})
        _rows(con, """
            UNWIND $rows AS row
            MATCH (r:JoinRecipe {id: row.id}), (c:Collection {name: row.from})
            MERGE (r)-[:STARTS_AT]->(c)
            """, {"rows": recipes})
        _rows(con, """
            UNWIND $rows AS row
            MATCH (r:JoinRecipe {id: row.id}), (c:Collection {name: row.to})
            MERGE (r)-[:ENDS_AT]->(c)
            """, {"rows": recipes})
        _rows(con, """
            UNWIND $rows AS row
            MATCH (r:JoinRecipe {id: row.rid}), (ref:Reference {id: row.ref_id})
            MERGE (r)-[u:USES {step: row.step}]->(ref)
            SET u.`from` = row.from, u.`to` = row.to, u.forward = row.forward,
                u.is_array = row.is_array, u.meaning = row.meaning
            """, {"rows": uses})
    return len(recipes)


def read_guide(store_path: Path) -> str | None:
    """The Guide node's text, or None if the store has no Guide."""
    with _connect(store_path, read_only=True) as con:
        got = _rows(con, "MATCH (g:Guide) RETURN g.text AS text LIMIT 1")
    return got[0]["text"] if got else None


def read_recipes(store_path: Path, start: str, end: str) -> PathSearch:
    """The JoinRecipe candidates for (start, end), rank order: what MCP agents see.

    Empty `paths` if the store holds no recipe for the pair (or predates recipes).
    """
    result = PathSearch(start=start, end=end)
    with _connect(store_path, read_only=True) as con:
        heads = _rows(con, """
            MATCH (r:JoinRecipe {`from`: $a, `to`: $b})
            RETURN r.id AS id, r.cost AS cost, r.ambiguous AS ambiguous, r.meaning AS meaning,
                   r.est_rows_per_start AS rows, r.shared_parents AS shared
            ORDER BY r.rank
            """, {"a": start, "b": end})
        if not heads:
            return result
        rows = _rows(con, """
            MATCH (r:JoinRecipe {`from`: $a, `to`: $b})-[u:USES]->(ref:Reference)
            OPTIONAL MATCH (h:Hazard)-[:ON_REFERENCE]->(ref)
            OPTIONAL MATCH (h2:Hazard)-[:ON_FIELD]->(:Field)<-[:FROM]-(ref)
            RETURN r.id AS rid, u.step AS step, u.`from` AS here, u.`to` AS there,
                   u.forward AS forward, u.is_array AS is_array, u.meaning AS meaning,
                   ref.id AS ref_id, ref.source_path AS source_path,
                   ref.target_key AS target_key, ref.confidence AS confidence,
                   collect(DISTINCT h.type) AS ref_hazards,
                   collect(DISTINCT h2.type) AS field_hazards
            ORDER BY rid, step
            """, {"a": start, "b": end})
    by_recipe: dict[str, list[PathStep]] = {}
    for r in rows:
        target_key = r["target_key"] or "_id"
        fwd = bool(r["forward"])
        by_recipe.setdefault(r["rid"], []).append(PathStep(
            from_collection=r["here"], to_collection=r["there"],
            local_field=r["source_path"] if fwd else target_key,
            foreign_field=target_key if fwd else r["source_path"],
            reference_id=r["ref_id"], confidence=r["confidence"],
            hazards=sorted(set(r["ref_hazards"]) | set(r["field_hazards"])),
            is_array=bool(r["is_array"]), forward=fwd, meaning=r["meaning"] or "",
        ))
    for h in heads:
        result.paths.append(JoinPath(start=start, end=end, steps=by_recipe.get(h["id"], []),
                                     cost=h["cost"], meaning=h["meaning"] or "",
                                     est_rows_per_start=h["rows"] or 0.0,
                                     shared_parents=list(h["shared"] or [])))
    result.ambiguous = bool(heads[0]["ambiguous"])
    return result


def _singular(name: str) -> str:
    return inflection.singularize(name)


def _describe_steps(steps: list[PathStep]) -> None:
    """Fill in PathStep.meaning from hop direction and collection names."""
    for i, s in enumerate(steps):
        child_one = _singular(s.from_collection)
        if s.forward:
            # child -> parent: each child points at its parent(s)
            target = s.to_collection if s.is_array else _singular(s.to_collection)
            s.meaning = f"each {child_one}'s {target}"
            continue
        field_name = s.foreign_field
        if _climbs(steps, i):
            # up a reference to a shared parent, then back down to all its children
            s.meaning = (f"every {_singular(s.to_collection)} of the same "
                         f"{_singular(s.from_collection)}")
        else:
            s.meaning = (f"every {_singular(s.to_collection)} whose {field_name} "
                         f"points at the {child_one}")


def find_join_paths(store_path: Path, start: str, end: str, k: int = MAX_RECIPES_PER_PAIR,
                    include_weak: bool = False, max_hops: int = 5,
                    via: str | None = None) -> PathSearch:
    """Up to k simple paths over JOINS edges, plus every direct reference, in Cypher.

    Candidates are the k cheapest paths and the k cheapest narrow ones, ranked, cut to k.

    A hop costs 1 - path_confidence, which ignores type mix (pipelines coerce it).
    `ambiguous` is set when the runner-up costs within AMBIGUITY_MARGIN of the best, or the
    best is broad while a narrow candidate without weak hops exists; the candidates are then ordered narrow before broad, then by fewer hops, fewer estimated
    rows per start document, and cost.
    `via` keeps only paths that pass through that collection.
    This computes live; `read_recipes` returns the same answer precomputed at scan time.
    """
    with _connect(store_path, read_only=True) as con:
        return _search(con, start, end, k, include_weak, max_hops, via)


def _search(con: Any, start: str, end: str, k: int, include_weak: bool, max_hops: int,
            via: str | None) -> PathSearch:
    max_hops = max(1, int(max_hops))
    k = max(1, int(k))
    result = PathSearch(start=start, end=end, via=via)
    wanted = [start, end] + ([via] if via else [])
    exists = _rows(con, "MATCH (c:Collection) WHERE c.name IN $names RETURN c.name AS name",
                   {"names": wanted})
    if {r["name"] for r in exists} != set(wanted):
        return result
    if start == end:
        result.paths = [JoinPath(start=start, end=end, steps=[], cost=0.0)]
        return result

    def match(hops: int, limit: str, narrow_only: bool = False) -> list[Row]:
        # Hop bound cannot be a parameter in a pattern, so it is inlined as a checked int.
        # Narrow: no interior node is the JOINS target of both its edges, i.e. the path never
        # goes up a reference and back down (the Cypher form of is_broad_path).
        narrow = """
          AND none(i IN range(1, size(relationships(p)) - 1)
                   WHERE endNode(relationships(p)[i - 1]) = nodes(p)[i]
                     AND endNode(relationships(p)[i]) = nodes(p)[i])""" if narrow_only else ""
        return _rows(con, f"""
        MATCH p = (a:Collection {{name: $a}})-[:JOINS*1..{hops}]-(b:Collection {{name: $b}})
        WHERE ($include_weak OR all(r IN relationships(p) WHERE r.class <> 'weak'))
          AND all(n IN nodes(p) WHERE size([m IN nodes(p) WHERE m = n]) = 1)
          AND ($via IS NULL OR any(n IN nodes(p) WHERE n.name = $via)){narrow}
        RETURN [n IN nodes(p) | n.name] AS hops,
               [r IN relationships(p) | [startNode(r).name, r.ref_id, r.field, r.confidence]] AS steps,
               reduce(c = 0.0, r IN relationships(p) | c + 1 - r.path_confidence) AS cost,
               reduce(t = '', r IN relationships(p) | t + r.ref_id + ';') AS tiebreak,
               all(r IN relationships(p) WHERE r.class <> 'weak') AS strong
        ORDER BY cost, size(hops), tiebreak
        {limit}
        """, {"a": start, "b": end, "include_weak": include_weak, "via": via})

    # The k cheapest paths can all be broad (zero-cost climbs through confirmed edges), which
    # would hide a slightly less confident narrow path, so the k cheapest narrow ones join in.
    cheapest = match(max_hops, f"LIMIT {k}")
    narrowest = match(max_hops, f"LIMIT {k}", narrow_only=True)
    unique = {row["tiebreak"]: row for row in cheapest + narrowest + match(1, "")}
    got = sorted(unique.values(),
                 key=lambda row: (row["cost"], len(row["hops"]), row["tiebreak"]))
    if not got:
        return result

    ref_ids = sorted({s[1] for row in got for s in row["steps"]})
    details = {
        r["id"]: r for r in _rows(con, """
            MATCH (r:Reference) WHERE r.id IN $ids
            OPTIONAL MATCH (h:Hazard)-[:ON_REFERENCE]->(r)
            OPTIONAL MATCH (h2:Hazard)-[:ON_FIELD]->(:Field)<-[:FROM]-(r)
            RETURN r.id AS id, r.target_key AS target_key, r.fanout AS fanout,
                   r.avg_array_length AS avg_array_length,
                   collect(DISTINCT h.type) AS ref_hazards,
                   collect(DISTINCT h2.type) AS field_hazards
            """, {"ids": ref_ids})
    }
    local_keys = sorted({
        f"{row['hops'][i]}.{s[2]}" for row in got for i, s in enumerate(row["steps"])
        if s[0] == row["hops"][i]
    })
    array_keys = {
        r["key"] for r in _rows(
            con, "MATCH (f:Field) WHERE f.key IN $keys AND f.is_array = true "
                 "RETURN f.key AS key", {"keys": local_keys})
    }

    strong_narrow = False  # a narrow candidate with no weak hop
    for row in got:
        steps: list[PathStep] = []
        for i, (src, ref_id, field_name, confidence) in enumerate(row["steps"]):
            here, there = row["hops"][i], row["hops"][i + 1]
            d = details.get(ref_id, {})
            target_key = d.get("target_key") or "_id"
            # JOINS runs source -> target. Walking against it swaps local and foreign.
            forward = src == here
            steps.append(PathStep(
                from_collection=here,
                to_collection=there,
                local_field=field_name if forward else target_key,
                foreign_field=target_key if forward else field_name,
                reference_id=ref_id,
                confidence=confidence,
                hazards=sorted(set(d.get("ref_hazards", [])) | set(d.get("field_hazards", []))),
                is_array=forward and f"{here}.{field_name}" in array_keys,
                forward=forward,
            ))
        _describe_steps(steps)
        found = JoinPath(start=start, end=end, steps=steps, cost=row["cost"],
                         est_rows_per_start=_estimate_rows(steps, details))
        found.shared_parents = shared_parents(found)
        found.meaning = _path_meaning(found)
        result.paths.append(found)
        if row["strong"] and not found.shared_parents:
            strong_narrow = True
    # A broad cheapest path answers a different question than a narrow one, so it never
    # makes the choice clear-cut while a narrow candidate without weak hops exists.
    result.ambiguous = any(
        p.cost - result.paths[0].cost <= AMBIGUITY_MARGIN + 1e-9 for p in result.paths[1:]
    ) or (is_broad_path(result.paths[0]) and strong_narrow)
    if result.ambiguous:  # stable: equal rows and cost keep the Cypher order
        result.paths.sort(key=lambda p: (
            is_broad_path(p), len(p.steps), p.est_rows_per_start, round(p.cost, 6)))
    # Keep k candidates, plus any direct reference that ranked below them.
    kept = result.paths[:k]
    result.paths = kept + [p for p in result.paths[k:] if len(p.steps) == 1]
    return result


def find_join_path(store_path: Path, start: str, end: str, include_weak: bool = False,
                   max_hops: int = 5) -> JoinPath | None:
    """The single lowest-cost path, or None (see find_join_paths for alternatives)."""
    found = find_join_paths(store_path, start, end, k=1, include_weak=include_weak,
                            max_hops=max_hops)
    return min(found.paths, key=lambda p: p.cost, default=None)


def _hazard_from_row(r: Row) -> Hazard:
    return Hazard(
        id=r["id"], type=r["type"], severity=r["severity"], collection=r["collection"],
        path=r["path"], reference_id=r["reference_id"], count=r["count"] or 0,
        ratio=r["ratio"] or 0.0, guidance=r["guidance"] or "", aliases=list(r["aliases"] or []),
    )


_HAZARD_COLUMNS = """h.id AS id, h.type AS type, h.severity AS severity,
    h.collection AS collection, h.path AS path, h.reference_id AS reference_id,
    h.count AS count, h.ratio AS ratio, h.guidance AS guidance, h.aliases AS aliases"""
_SEVERITY_ORDER = """CASE h.severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END"""


def list_hazards(store_path: Path, hazard_type: str | None = None) -> list[Hazard]:
    """All hazards, high severity first."""
    with _connect(store_path, read_only=True) as con:
        got = _rows(con, f"""
            MATCH (h:Hazard)
            WHERE $type IS NULL OR h.type = $type
            RETURN {_HAZARD_COLUMNS}
            ORDER BY {_SEVERITY_ORDER}, h.id
            """, {"type": hazard_type})
    return [_hazard_from_row(r) for r in got]


def explain_collection(store_path: Path, name: str) -> dict:
    """Fields, inbound and outbound references, and hazards for one collection.

    Raises KeyError if the collection is not in the store.
    """
    with _connect(store_path, read_only=True) as con:
        coll = _rows(con, "MATCH (c:Collection {name: $n}) "
                          "RETURN c.doc_count AS doc_count, c.sampled AS sampled", {"n": name})
        if not coll:
            raise KeyError(f"Unknown collection: {name}")
        fields = _rows(con, """
            MATCH (:Collection {name: $n})-[:HAS_FIELD]->(f:Field)
            RETURN f.path AS path, f.type_names AS type_names, f.type_counts AS type_counts,
                   f.presence AS presence, f.is_array AS is_array
            ORDER BY f.path
            """, {"n": name})
        ref_columns = """r.id AS id, r.source_collection AS source_collection,
            r.source_path AS source_path, r.target_collection AS target_collection,
            r.target_key AS target_key, r.confidence AS confidence, r.overlap AS overlap,
            r.cardinality AS cardinality, r.class AS class, r.fanout AS fanout"""
        outbound = _rows(con, f"MATCH (r:Reference {{source_collection: $n}}) "
                              f"RETURN {ref_columns} ORDER BY r.confidence DESC, r.id", {"n": name})
        inbound = _rows(con, f"MATCH (r:Reference {{target_collection: $n}}) "
                             f"RETURN {ref_columns} ORDER BY r.confidence DESC, r.id", {"n": name})
        hazards = _rows(con, f"""
            MATCH (h:Hazard {{collection: $n}})
            RETURN {_HAZARD_COLUMNS}
            ORDER BY {_SEVERITY_ORDER}, h.id
            """, {"n": name})

    return {
        "name": name,
        "doc_count": coll[0]["doc_count"],
        "sampled": coll[0]["sampled"],
        "fields": [
            {
                "path": f["path"],
                "types": dict(zip(f["type_names"], f["type_counts"])),
                "presence": f["presence"],
                "is_array": f["is_array"],
            }
            for f in fields
        ],
        "outbound": outbound,
        "inbound": inbound,
        "hazards": [_hazard_from_row(h).__dict__ for h in hazards],
    }


def list_references(store_path: Path, include_weak: bool = True) -> list[Reference]:
    """Every reference, highest confidence first (evidence is not loaded)."""
    with _connect(store_path, read_only=True) as con:
        got = _rows(con, """
            MATCH (r:Reference)
            WHERE $include_weak OR r.class <> 'weak'
            RETURN r.id AS id, r.source_collection AS source_collection,
                   r.source_path AS source_path, r.target_collection AS target_collection,
                   r.target_key AS target_key, r.confidence AS confidence,
                   r.overlap AS overlap, r.name_match AS name_match,
                   r.type_match AS type_match, r.cardinality AS cardinality,
                   r.class AS cls, r.fanout AS fanout,
                   r.avg_array_length AS avg_array_length,
                   r.path_confidence AS path_confidence
            ORDER BY r.confidence DESC, r.id
            """, {"include_weak": include_weak})
    return [
        Reference(
            id=r["id"], source_collection=r["source_collection"],
            source_path=r["source_path"], target_collection=r["target_collection"],
            target_key=r["target_key"] or "_id", confidence=r["confidence"] or 0.0,
            overlap=r["overlap"] or 0.0, name_match=bool(r["name_match"]),
            type_match=bool(r["type_match"]), cardinality=r["cardinality"] or "unknown",
            cls=r["cls"] or "weak", fanout=r["fanout"] or 0.0,
            avg_array_length=r["avg_array_length"] or 0.0,
            path_confidence=r["path_confidence"],
        )
        for r in got
    ]


def read_scan_header(store_path: Path) -> ScanResult:
    """Scan metadata plus collection sizes. Fields, references and hazards are left empty."""
    with _connect(store_path, read_only=True) as con:
        scan = _rows(con, """
            MATCH (s:Scan)
            RETURN s.scanned_at AS scanned_at, s.source AS source,
                   s.sample_size AS sample_size, s.duration_ms AS duration_ms
            LIMIT 1
            """)
        colls = _rows(con, """
            MATCH (c:Collection)
            RETURN c.name AS name, c.doc_count AS doc_count, c.sampled AS sampled
            ORDER BY c.name
            """)
    if not scan:
        raise KeyError("Store has no Scan node")
    s = scan[0]
    return ScanResult(
        source=s["source"] or "", scanned_at=s["scanned_at"] or "",
        sample_size=s["sample_size"] or 0, duration_ms=s["duration_ms"] or 0,
        collections=[
            CollectionProfile(name=c["name"], doc_count=c["doc_count"] or 0,
                              sampled=c["sampled"] or 0)
            for c in colls
        ],
    )


def visualization_graph(store_path: Path) -> Any:
    """A neo4j-viz graph of the store, minus the denormalised JOINS copies.

    Raises ImportError (with install hints from relate) if neo4j-viz is missing.
    """
    from relate.viz import to_visualization_graph

    with _connect(store_path, read_only=True) as con:
        cur = con.execute(
            "MATCH (a)-[r]->(b) WHERE type(r) <> 'JOINS' RETURN a, r, b", {})
        return to_visualization_graph(cur)
