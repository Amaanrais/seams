# Seams

**A MongoDB join map for AI agents: Seams infers how collections reference each other, flags the hazards that break joins, and stores it all as one Relate graph file agents can query over MCP.**

> Entry for the [Relate by Neo4j Hackathon](https://relate.devpost.com/). Work in progress.

## Use case

<!-- TODO: The problem (MongoDB has no foreign keys; agents guess joins and get them wrong),
the user (a developer running coding agents against a MongoDB codebase), and which
relationships matter: collection -> collection references, with confidence, evidence and hazards
(mixed id types, orphans, naming drift, array-index references). -->

## How it uses Relate

- **Mode:** single file (`data/seams.rl`).
- **Why this mode:** <!-- TODO: one file can be committed to git, opened read-only by judges and agents, and served over MCP with no server to run. -->
- **What the graph models:** <!-- TODO: node labels (Collection, Field, Reference, Hazard, Evidence, Scan), relationship types, and which queries run in Cypher (weighted join paths, hazard traversal). -->

## Setup and run

**Prerequisites**

- [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 for you)
- Optional, for the MCP server: the Relate CLI (`curl -sSfL https://relatedb.ai/install.sh | bash`)

**Install and run**

```bash
git clone https://github.com/Amaanrais/seams.git
cd seams
uv sync
uv run seams demo
```

<!-- TODO: expected output, then `seams path`, `seams hazards`, and the MCP setup. -->

**Tests**

```bash
uv run pytest
```

## Where the data lives

- Relate store: [`data/seams.rl`](data/seams.rl) (committed, single file)
- Fixture data: [`fixtures/`](fixtures/) (synthetic, generated in-repo)

<!-- TODO: how to inspect the store, e.g.
relate --database data/seams.rl --read-only "MATCH (c:Collection) RETURN count(c)" -->

## AI tools used

<!-- TODO: required by the rules. List Claude Code for development, and any model used at runtime. -->

## License

Apache-2.0. See [LICENSE](LICENSE).
