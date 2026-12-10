# Seams

**A MongoDB join map for AI agents: Seams infers how collections reference each other, flags the hazards that break joins, and stores it all as one Relate graph file agents can query over MCP.**

> Entry for the [Relate by Neo4j Hackathon](https://relate.devpost.com/).

## By the numbers

| | |
|---|---|
| Rows a plain `$lookup` silently drops | **12%** (Seams: 0) |
| Planted references and hazards found | **14/14** and **6/6** |
| Broken references caught in real data | **18%** of `sample_mflix` comments |
| Scan time, 75,000 documents | **~1 s** |
| Documents your AI agent sees | **0** |

```mermaid
flowchart LR
    Q["Ask: sessions booked<br/>on each order"] --> A["Agent guesses<br/>plain $lookup"]
    Q --> S["Agent asks Seams"]
    A --> X["1,058 rows<br/>144 missing"]
    S --> OK["1,202 rows<br/>all of them"]
    style X fill:#fde2e1,stroke:#d93025,color:#000
    style OK fill:#e6f4ea,stroke:#188038,color:#000
```

12% of `tickets.session_ids` are strings, not ObjectIds, so the plain join skips them without
an error. Seams flags the mixed types and adds the fix to the pipeline.

## Use case

MongoDB has no foreign keys. A field such as `order_id` holds another collection's `_id`, but
nothing in the database records that link. Coding agents guess the joins and get them wrong in
predictable ways:

| Hazard | What goes wrong |
|---|---|
| `MIXED_TYPE` | The same id is an ObjectId in some documents and a string in others, so `$lookup` silently misses rows |
| `ORPHAN` | References point at deleted documents |
| `NAMING_DRIFT` | One target, many names: `organizer` here, `organizer_id` there |
| `ARRAY_INDEX` | An integer like `section_index` points at a position in an array, not at an id |

**Who it is for:** developers who run coding agents (Claude Code, Cursor) against a MongoDB
codebase with no ODM.

**What Seams does:** it samples each collection, proposes references from field names and
value types, and confirms each one by checking how many values actually resolve in the target
collection. Every reference gets a confidence score, and every hazard gets counts. The result is
a graph in one Relate file that agents query to get a join route plus an aggregation pipeline
with the type fixes already in it.

**Does it matter?** Ask for the sessions booked on each order
(`orders ← tickets.order_id`, then `tickets.session_ids → sessions`). Measured on a real MongoDB
9.0.8 loaded with the bundled sample, Seams' pipeline returns **1,202 rows** and a plain `$lookup`
chain returns **1,058**. The plain join silently drops 144 rows because 12% of
`tickets.session_ids` are strings.

## How it uses Relate

- **Mode:** single file (`data/seams.rl`).
- **Why this mode:** one file can be committed to git, opened read-only by judges and agents,
  and served over MCP with no server to run. Seams stores only schema and statistics, never
  document bodies or raw id values, so the file is small and safe to commit.
- **What the graph models:**
  - Nodes: `Scan`, `Collection`, `Field`, `Reference` (confidence, overlap, cardinality,
    class, fan-out), `Hazard` (type, severity, count, guidance), `JoinRecipe` (precomputed routes and
    pipelines), `Guide` (one node of text telling agents how to use the recipes).
  - Relationships: `(Collection)-[:HAS_FIELD]->(Field)`, `(Reference)-[:FROM]->(Field)`,
    `(Reference)-[:TO]->(Collection)`, `(Hazard)-[:ON_FIELD|ON_REFERENCE]->`, and
    `(Collection)-[:JOINS]->(Collection)` for path finding.
- **What runs in Cypher:** join path search, costed as the sum of `1 - confidence` (leaving
  out the type-mix term, which the pipelines fix) over variable-length `JOINS` paths (`shortestPath` counts hops and ignores confidence), plus hazard
  lookups and recipe reads.
- **How recipes are ranked:** when the candidates for a pair are close in cost, or the cheapest
  is broad while a narrow route without weak hops exists, the pair is ambiguous: narrow routes come
  first, then fewer hops, then fewer estimated rows per start document, then lower cost. Otherwise
  the cheapest route is first and marked `recommended`. The cheapest narrow routes are always
  searched, so cheaper broad routes cannot push them out of the candidate list.

**The join map** (`seams graph --format html`, one offline HTML file). Arrows are references
labelled with field and confidence; red marks mixed id types, orange marks orphans. Pick two
collections to light up the join route and see its pipeline:

![Seams join map: the own-records route from orders to feedback highlighted, with its orphan hop in orange](docs/graph.png)

The same graph in Mermaid (edge labels are field and confidence):

```mermaid
flowchart LR
    checkins -->|"session_id 1.00"| sessions
    checkins -->|"ticket_id 1.00"| tickets
    events -->|"host_id 1.00"| hosts
    events -->|"organizer_id 0.99"| organizers
    feedback -->|"checkin_id 0.97"| checkins
    hosts -->|"organizer_id 1.00"| organizers
    orders -->|"event_id 1.00"| events
    orders -->|"organizer_id 0.88"| organizers
    seating_charts -->|"event_id 1.00"| events
    seating_charts -->|"organizer 1.00"| organizers
    sessions -->|"event_id 1.00"| events
    sessions -->|"host_id 1.00"| hosts
    tickets -->|"order_id 1.00"| orders
    tickets -->|"session_ids 0.98"| sessions
    email_logs
```

## Install with pip

Seams is on PyPI as [`mg-seams`](https://pypi.org/project/mg-seams/). It needs Python 3.12 or newer.
The package is called `mg-seams`, but the command it installs is `seams`.

Install it into a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install mg-seams
seams --help
```

If you run `pip3 install mg-seams` without a virtual environment, you may see
`error: externally-managed-environment`. This happens on macOS with Homebrew Python and on
recent Linux distributions, which block system-wide `pip` installs. Use the virtual environment
above, or install Seams as a standalone tool:

```bash
pipx install mg-seams              # or: uv tool install mg-seams
```

For the raw Relate graph view (`seams graph --format viz`), install the extra:
`pip install "mg-seams[viz]"`.

**Use it**

Run these in the folder where you want the results. Seams writes the store to `data/seams.rl`,
plus `DATABASE.md` and `docs/graph.html`, relative to the current folder.

```bash
seams demo                                         # try it on the bundled sample data, offline
seams scan --from-json path/to/exports             # or scan a folder of mongoexport files
seams scan --uri mongodb://localhost:27017 --db shop   # or a live MongoDB (read-only)
seams path orders feedback                         # join route and its aggregation pipeline
seams hazards                                      # join hazards, high severity first
seams context                                      # write DATABASE.md for your agent
```

To give an AI agent the map over MCP, install the Relate CLI (see Prerequisites below) and add
this to your project's `.mcp.json`. Use the full path to `seams` if the virtual environment
is not active when the agent starts:

```json
{
  "mcpServers": {
    "seams": { "command": "seams", "args": ["serve"] }
  }
}
```

The full command list is under **Commands** below.

## Setup and run (from source)

**Prerequisites**

- [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 for you)
- For MCP only: the Relate CLI, `curl -sSfL https://relatedb.ai/install.sh | bash`
  (it installs to `~/.local/bin`; `seams serve` finds it there even if that folder is not on your PATH)

**Run the demo** (offline, no MongoDB, about 3 seconds)

```bash
git clone https://github.com/Amaanrais/seams.git
cd seams
uv sync
uv run seams demo
```

It scans the 10 bundled collections (a synthetic event-ticketing platform), finds 14 confirmed references and all planted hazards,
shows a join path, and writes `DATABASE.md` and the join map (`docs/graph.html`; open it in a browser).

**Commands**

| Command | What it does |
|---|---|
| `seams scan --from-json DIR` or `--uri URI --db NAME` | Scan a folder of `mongoexport` files (one per collection, any layout) or a live MongoDB (read-only) and write the store |
| `seams path A B [--via C]` | Join route from A to B and its aggregation pipeline |
| `seams hazards [--type T]` | Hazards, high severity first |
| `seams explain C` | A collection's fields, references in and out, and hazards |
| `seams context` | Write `DATABASE.md`, a briefing to paste into `CLAUDE.md` or `AGENTS.md` |
| `seams graph --format html\|mermaid\|json` | Interactive join map (HTML), Mermaid, or JSON |
| `seams serve` | Serve the store read-only over MCP |

Every command takes `--json`.

**Use it from Claude Code (MCP)**

The repo ships [`.mcp.json`](.mcp.json). Open the repo in Claude Code and the `seams` server
starts, giving the agent `get_schema` and `read_cypher` on the store. Then ask: *"How do I join
orders to feedback?"* Five ready queries are in
[`docs/queries.md`](docs/queries.md).

On connect, `seams serve` gives the agent instructions that point it at the `JoinRecipe` nodes.
When routes are close in cost, narrow ones are listed before broad ones (routes that climb to a
shared parent and back down, returning other records' rows). In our runs Claude Code answered
*"which sessions did each order book?"* with `orders ← tickets → sessions`, including the `$convert`,
and *"orders to feedback"* with `orders ← tickets ← checkins ← feedback`. Before these changes, a
run picked the broad route through `events`.

Rescans need no restart: `seams serve` runs Relate's server on a private copy of the store,
and after a new `seams scan` the agent's next query sees the new map in the same session.

**Tests**

```bash
uv run pytest -q                         # offline, no MongoDB needed
uv run python scripts/live_check.py      # needs MongoDB on localhost:27017
```

`live_check.py` loads the fixtures into a scratch database, checks that the live scan matches
the fixture scan, and runs every stored join pipeline against MongoDB.

Measured on a real MongoDB 9.0.8, it passed:

| Check | Result |
|---|---|
| References, live scan vs fixture scan | 14 vs 14 |
| Hazards, live scan vs fixture scan | 7 vs 7 |
| Stored join pipelines run | 346 |
| Sessions booked on each order: Seams vs plain `$lookup` chain | 1,202 vs 1,058 rows |

## Reproduce the video

The video's database is in this repo: [`examples/payments_db/`](examples/payments_db/), 30 collections
and 7,900 synthetic documents. You do not need MongoDB.

**1. See the graph**

```bash
git clone https://github.com/Amaanrais/seams && cd seams && uv sync

uv run seams scan --from-json examples/payments_db --store data/demo.rl
uv run seams hazards --store data/demo.rl
uv run seams path payments users --via orders --pipeline --store data/demo.rl
uv run seams graph --format html --out docs/demo_map.html --store data/demo.rl   # then open it
```

You should see 30 collections, 54 references and 26 hazards. The top hazard is
`MIXED_TYPE payments.order_id (141 docs, 29.4%)`, and the join pipeline for
`payments → users` includes a `$convert` stage that fixes it.

**2. Check the 339 vs 480 rows (optional, needs MongoDB)**

```bash
uv run python scripts/load_demo_db.py     # loads database "seams_large"; open it in Compass
```

141 of the 480 payments store `order_id` as a string. A plain `$lookup` into `orders`, then
`$match` and `$count`, returns **339**. With `$convert` on `order_id` first, it returns **480**.

**3. Connect an agent over MCP**

```json
{ "mcpServers": { "seams": { "command": "uv", "args": ["run", "--quiet", "seams", "serve", "--store", "data/demo.rl"] } } }
```

Ask: *"Join each payment to its user. Use the seams MCP server and check hazards first."*
`tests/test_demo_db.py` checks these numbers on every test run.

## Where the data lives

- Relate store: [`data/seams.rl`](data/seams.rl) (committed, single file)
- Agent briefing: [`DATABASE.md`](DATABASE.md) (generated from the store)
- Fixtures: [`src/seams/sample/collections/`](src/seams/sample/collections/) (synthetic, generated in-repo, shipped inside the package),
  with the planted answers in [`src/seams/sample/ground_truth.json`](src/seams/sample/ground_truth.json)

Inspect the store directly:

```bash
relate --database data/seams.rl --read-only "MATCH (c:Collection) RETURN count(c)"   # 10
```

## Tested on data we did not create

[`sample_mflix`](https://www.mongodb.com/docs/atlas/sample-data/sample-mflix/), MongoDB's public
sample database (5 collections, 75,000 documents; we used the copy at
[neelabalan/mongodb-sample-dataset](https://github.com/neelabalan/mongodb-sample-dataset)). Scanned
live with `--uri` in about 1 second, and from plain `mongoexport` files with the same result.

| Real relationship | Seams |
|---|---|
| `comments.movie_id → movies._id` | Found, confirmed (0.89) |
| `comments.email → users.email` | Missed: Seams only resolves references to `_id` |
| `sessions.user_id → users.email` | Weak edge to `users`: right target, but the values are emails, not ids |

- **Precision:** 1 of 1 confirmed edges is correct. One more weak edge (`theaters.theaterId`) is
  a false candidate; weak edges are kept out of join paths.
- **Recall:** 1 of 1 `_id` references; 1 of 3 counting references by other keys.
- **Finding:** 18% of comments point at movies that do not exist in this copy (9,224 of
  50,304). Seams flagged it as a high-severity `ORPHAN` and estimated 18.8% from a 500-document
  sample.

## Security

Seams only reads, but it can read whatever its credentials allow.

- **Your AI agent never sees your data.** It gets only the map (collection names, field names, links, hazard counts), never a document or a value.
- Use a database user with only the `read` role, and pass the URI via `MONGODB_URI`, not `--uri`.
- For production, scan a secondary or staging copy, or scan `mongoexport` files instead.
- The store holds structure only, so it is safe to commit and share.
- The `relate` CLI sends anonymous usage metrics; `relate telemetry off` disables them.

## AI tools used

- **Claude Code** (Anthropic, Sonnet 5.5) wrote most of the code, tests and docs, run as parallel
  agents in separate git worktrees. I wrote the PRD, designed the graph model and inference rules,
  reviewed and merged every change, made the trade-off decisions (e.g. ranking narrow join routes
  first), and ran the live MongoDB and MCP checks.
- **Claude** (claude.ai) helped review the PRD, test Relate's behaviour before building, and plan
  the work.
- **At runtime:** none. Seams needs no API key or model; agents reach it through Relate's MCP server.

## License

Apache-2.0. See [LICENSE](LICENSE).
