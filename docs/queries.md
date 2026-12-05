# Cypher queries for agents

Run these through the Relate MCP server (`seams serve`, or `.mcp.json` in this repo). The store
is read-only. Parameters are written `$name`; the comment above each query lists example values.
`tests/test_queries.py` runs every query on this page against a store built from the fixtures,
so they stay correct.

Read `DATABASE.md` first: it lists the hazards to apply to whatever these queries return.

## 1. Join path between two collections

Cheapest route over `JOINS` edges, ignoring weak references. Each hop costs `1 - confidence`.
`shortestPath()` is not used because it counts hops and ignores confidence.

<!-- params: {"from": "batch_jobs", "to": "workflow_qc_results"} -->
```cypher
MATCH p = (a:Collection {name: $from})-[:JOINS*1..5]-(b:Collection {name: $to})
WHERE all(r IN relationships(p) WHERE r.class <> 'weak')
RETURN [n IN nodes(p) | n.name] AS hops,
       [r IN relationships(p) | r.field] AS fields,
       reduce(c = 0.0, r IN relationships(p) | c + 1 - r.confidence) AS cost
ORDER BY cost, size(hops)
LIMIT 1
```

## 2. All hazards for a collection

<!-- params: {"collection": "batch_jobs"} -->
```cypher
MATCH (h:Hazard {collection: $collection})
RETURN h.type AS type, h.severity AS severity, h.path AS path, h.guidance AS guidance
ORDER BY CASE h.severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, h.id
```

## 3. Collections reachable within two hops

<!-- params: {"name": "batch_jobs"} -->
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
