# Seams: instructions for coding agents

Seams is a Python CLI that samples a MongoDB database (or a folder of JSON exports),
infers which fields reference which collections, detects join hazards, and stores the
result as a graph in a single Relate file (`data/seams.rl`). Agents query that file over
MCP. Entry for the Relate by Neo4j Hackathon, deadline 11 Dec 2026, 18:00 Pacific.

## Commands

- Install: `uv sync`
- Tests: `uv run pytest -q` (must pass before every commit)
- CLI: `uv run seams --help`

## Ground rules

1. **Stay in your lane.** Each task owns specific files (see "Module ownership"). Do not
   edit files owned by another task. If you need a change to `src/seams/models.py`,
   make the smallest additive change (new optional field with a default), and say so in
   your final summary. Never rename or remove anything in `models.py`.
2. **Code against `src/seams/models.py`.** It is the contract between modules. Pass these
   dataclasses between modules, not dicts.
3. **Tests are required.** Every public function gets a pytest test in `tests/`. Tests
   use no network and no MongoDB server. Use `tmp_path` for any `.rl` file.
4. **Deterministic.** Anything random takes a `seed` argument (default 42) and uses
   `random.Random(seed)`, never the global `random` module.
5. **Python 3.12, type hints everywhere, standard library first.** Do not add a dependency
   without saying why in your final summary.
6. **Commit small, on your own branch.** Never commit to `main` and never push. The human
   reviews and merges.
7. **Never commit secrets** or real/production data. Fixtures are synthetic.

## Relate facts (tested against relate-db 1.5.0, see tests/test_relate_spike.py)

- API: `relate.connect(path, read_only=False)`, then `con.execute(cypher, params)`;
  results via `cur.fetchall()` as dicts keyed by column name. Call `con.commit()` when
  `con.autocommit` is false, then `con.close()`.
- **Map properties are rejected.** Store a type histogram as two parallel lists:
  `type_names: list[str]` and `type_counts: list[int]`.
- **A writer cannot open a store while any reader holds it** ("storage locked").
  Always close connections. Only `store.py` opens `.rl` files. So `write_scan` builds a
  temp file beside the store and `os.replace`s it in (keep the `.rl` suffix: without it
  Relate makes a directory store), and `seams serve` (`serve.py`) runs Relate's MCP server
  on a snapshot copy, restarting it on a fresh copy when the store file changes.
- `shortestPath()` counts hops and ignores confidence. For join paths use a
  variable-length match, filter out weak edges, and order by
  `reduce(c = 0.0, r IN relationships(p) | c + 1 - r.path_confidence)`.
  `path_confidence` is confidence without the type-consistency term (pipelines coerce mixed
  ids); report `confidence`, cost paths with `path_confidence`.
- Bulk writes: `UNWIND $rows AS row MERGE ...`. Never one query per row.

## Graph model in Relate

Nodes (key in brackets):
- `(:Scan {scanned_at})` with `source, sample_size, collections, duration_ms`
- `(:Collection {name})` with `doc_count, sampled`
- `(:Field {key})` where key is `"<collection>.<path>"`; with `collection, path,
  type_names, type_counts, presence, is_array`
- `(:Reference {id})` with `source_collection, source_path, target_collection,
  target_key, confidence, overlap, name_match, type_match, cardinality, class, path_confidence`
- `(:Hazard {id})` with `type, severity, count, ratio, guidance`
- `(:Evidence {id})` with `kind, file, line, snippet, hit_ratio`

Relationships:
- `(Scan)-[:PRODUCED]->(Collection)`
- `(Collection)-[:HAS_FIELD]->(Field)`
- `(Reference)-[:FROM]->(Field)` and `(Reference)-[:TO]->(Collection)`
- `(Reference)-[:EVIDENCED_BY]->(Evidence)`
- `(Hazard)-[:ON_FIELD]->(Field)`, `(Hazard)-[:ON_REFERENCE]->(Reference)`
- `(Collection)-[:JOINS {ref_id, field, confidence, path_confidence, class}]->(Collection)`: a
  denormalised copy of every Reference (weak ones too, filtered by `class` at query
  time), used only for path finding.
  Direction: source collection -> target collection.

## Inference rules (summary; the PRD has full detail)

- Candidates: name suffix `_id, Id, _ids, Ids, Ref, _ref` with a stem matching a
  collection (singular/plural, snake/camel), OR >= 80% of present values are ObjectIds
  or 24-char hex strings.
- Confidence = 0.6 * overlap + 0.25 * name_match + 0.15 * type_consistency
  (+0.1 code evidence, cap 1.0). Class: confirmed >= 0.8, probable >= 0.5, else weak.
- Hazards: MIXED_TYPE (ObjectId and string each > 1%), ORPHAN (> 1% miss; high above
  10%), NAMING_DRIFT (2+ path names to the same target), ARRAY_INDEX (int field named
  like a sibling array, e.g. `section_index` beside `sections[]`), UNREFERENCED,
  LOW_CONFIDENCE (probable edge < 0.8).

## Module ownership

| File(s) | Owner task |
|---|---|
| `src/seams/models.py` | shared contract (additive changes only) |
| `src/seams/fixtures.py`, `src/seams/sample/` | fixtures |
| `src/seams/profile.py` | profiler |
| `src/seams/store.py` | store |
| `src/seams/infer.py` | inference (phase 2) |
| `src/seams/hazards.py` | hazards (phase 2) |
| `src/seams/pipeline.py`, `src/seams/context.py`, `src/seams/viz.py`, `src/seams/serve.py` | outputs (phase 2) |
| `src/seams/__init__.py` (CLI) | human, or the last merge |
