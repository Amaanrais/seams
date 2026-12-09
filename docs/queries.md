# Cypher queries for agents

Run these through the Relate MCP server (`seams serve`, or `.mcp.json` in this repo). The store
is read-only. Parameters are written `$name`; the comment above each query lists example values.
`tests/test_queries.py` runs every query on this page against a store built from the fixtures,
so they stay correct.

Read `DATABASE.md` first: it lists the hazards to apply to whatever these queries return.

## 1. Join recipes between two collections

Precomputed at scan time for every ordered pair: up to 5 paths drawn from the 5 cheapest and the
5 cheapest narrow ones (so zero-cost broad routes cannot crowd out a narrow route), plus any direct
reference between the two. A hop costs `1 - path_confidence`: confidence without its type-mix term, because
the pipelines coerce mixed ids. Weak references are excluded. Use this instead of writing your own
path query. `rank` is not a recommendation. `recommended` is true only on rank 1 of an unambiguous
pair; when `ambiguous` is true, `recommended` is false on every candidate and `rank` lists narrow
ones first, then fewer hops, then fewer `est_rows_per_start`, then cost: choose by meaning (read
every `meaning` and pick the one that matches the question). `pipeline_json` is a ready aggregation
pipeline as a JSON string (parse it).

`broad` is true when the path goes up a reference (a single id or an array of ids) and later
comes back down from that collection, so it also returns other records' rows; `shared_parents`
names those collections. Prefer narrow recipes unless the question asks for the wider set.
`est_rows_per_start` estimates the result rows for one start document, from average fan-out
(`Reference.fanout`) and array lengths. Hazards for each hop hang off its reference:
`(:Hazard)-[:ON_REFERENCE]->(:Reference)`; the `USES` edges lead to those references.

<!-- params: {"from": "orders", "to": "feedback"} -->
```cypher
MATCH (r:JoinRecipe {from: $from, to: $to})
RETURN r.rank AS rank, r.hops AS hops, r.cost AS cost, r.ambiguous AS ambiguous,
       r.recommended AS recommended, r.broad AS broad, r.shared_parents AS shared_parents,
       r.est_rows_per_start AS est_rows_per_start,
       r.meaning AS meaning, r.hazard_types AS hazard_types, r.pipeline_json AS pipeline_json
ORDER BY r.rank
```

## 2. All hazards for a collection

<!-- params: {"collection": "orders"} -->
```cypher
MATCH (h:Hazard {collection: $collection})
RETURN h.type AS type, h.severity AS severity, h.path AS path, h.guidance AS guidance
ORDER BY CASE h.severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, h.id
```

## 3. Collections reachable within two hops

<!-- params: {"name": "orders"} -->
```cypher
MATCH p = (a:Collection {name: $name})-[:JOINS*1..2]-(b:Collection)
WHERE b.name <> a.name AND all(r IN relationships(p) WHERE r.class <> 'weak')
RETURN b.name AS collection, min(size(relationships(p))) AS hops
ORDER BY hops, collection
```

## 4. References below a confidence threshold

<!-- params: {"threshold": 0.99} -->
```cypher
MATCH (r:Reference)
WHERE r.confidence < $threshold
RETURN r.id AS reference, r.confidence AS confidence, r.class AS class, r.overlap AS overlap
ORDER BY r.confidence, r.id
```

## 5. Fields with mixed types

Ignores `null`, so a field that is sometimes missing is not reported. `type_names` and
`type_counts` are parallel lists.

<!-- params: {} -->
```cypher
MATCH (f:Field)
WHERE size([t IN f.type_names WHERE t <> 'null']) > 1
RETURN f.key AS field, f.type_names AS type_names, f.type_counts AS type_counts
ORDER BY f.key
```
