"""Seams: a MongoDB join map for AI agents, stored in Relate."""

import functools
import json
import shutil
import sys
import time
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Callable, get_args
from urllib.parse import urlsplit, urlunsplit

import typer

from seams.fixtures import SAMPLE_DIR
from seams.models import (
    AMBIGUITY_MARGIN, Hazard, HazardType, JoinPath, PathSearch, Reference, ScanResult,
)

__version__ = "0.1.0"

app = typer.Typer(
    help="Infer how MongoDB collections reference each other and store the map in Relate.",
    no_args_is_help=True,
)

DEFAULT_STORE = Path("data/seams.rl")
FIXTURES_DIR = SAMPLE_DIR / "collections"
FIXTURES_LABEL = "bundled sample (seams/sample/collections)"
FIXTURE_SCANNED_AT = "2026-12-05T00:00:00Z"
RELATE_INSTALL = "curl -sSfL https://relatedb.ai/install.sh | bash"
RELATE_DEFAULT_BIN = Path.home() / ".local" / "bin" / "relate"


def _find_relate() -> str | None:
    """The relate CLI on PATH, else where its installer puts it (often not on PATH)."""
    found = shutil.which("relate")
    if found is None and RELATE_DEFAULT_BIN.is_file():
        found = str(RELATE_DEFAULT_BIN)
    return found
LOCKED_HINT = "close the program holding the store open, then retry"

StoreOpt = Annotated[Path, typer.Option("--store", help="Relate store file.")]
JsonOpt = Annotated[bool, typer.Option("--json", help="Print machine-readable JSON.")]


class CliError(Exception):
    """A user-facing failure: what went wrong, and what to do next."""

    def __init__(self, message: str, hint: str) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint


def _handled(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Turn expected failures into `error:` / `next:` output and exit code 1."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except CliError as e:
            err = e
        except FileNotFoundError as e:
            err = CliError(str(e), "run `seams scan` or `seams demo` to create the store")
        except Exception as e:  # relate.Error and pymongo errors are not worth importing eagerly
            kind = type(e).__module__.split(".")[0]
            if kind == "relate" and "locked" in str(e).lower():
                err = CliError("the Relate store is locked by another process", LOCKED_HINT)
            elif kind == "relate":
                err = CliError(f"Relate error: {e}", "check the store path, or rescan with `seams scan`")
            elif kind == "pymongo":
                err = CliError(f"MongoDB error: {e}",
                               "check --uri and --db, and that the server is reachable")
            else:
                raise
        if kwargs.get("json_out"):
            typer.echo(json.dumps({"error": err.message, "next": err.hint}, indent=2))
        else:
            typer.echo(f"error: {err.message}", err=True)
            typer.echo(f"next: {err.hint}", err=True)
        raise typer.Exit(code=1)

    return wrapper


def _emit(data: Any) -> None:
    typer.echo(json.dumps(data, indent=2, default=str))


def _ref_dict(r: Reference) -> dict[str, Any]:
    d = asdict(r)
    d["class"] = d.pop("cls")
    return d


def _path_dict(p: JoinPath) -> dict[str, Any]:
    return asdict(p)


def _count_by(items: list[Any], attr: str) -> dict[str, int]:
    return dict(sorted(Counter(getattr(i, attr) for i in items).items()))


def _hazard_line(h: Hazard, guidance: bool = False) -> str:
    where = f"{h.collection}.{h.path}" if h.path else h.collection
    if h.aliases:
        extra = f" (names: {', '.join(h.aliases)})"
    else:
        extra = f" ({h.count} docs, {h.ratio:.1%})" if h.count else ""
    line = f"[{h.severity}] {h.type} {where}{extra}"
    return f"{line}\n    {h.guidance}" if guidance and h.guidance else line


def _strip_credentials(uri: str) -> str:
    parts = urlsplit(uri)
    if "@" not in parts.netloc:
        return uri
    return urlunsplit(parts._replace(netloc=parts.netloc.rsplit("@", 1)[1]))


def _require_store(store: Path) -> None:
    if not Path(store).exists():
        raise CliError(f"no Seams store at {store}", "run `seams scan` or `seams demo` first")


def _known_collections(store: Path) -> list[str]:
    from seams.store import read_scan_header

    return [c.name for c in read_scan_header(store).collections]


def _run_scan(
    from_json: Path | None, uri: str | None, db: str | None, sample: int, store: Path,
) -> ScanResult:
    """Profile, infer, detect hazards and write the store."""
    from seams.hazards import detect_hazards
    from seams.infer import JsonIdResolver, MongoIdResolver, infer_references
    from seams.profile import ExportFormatError, profile_json_dir, profile_mongo
    from seams.store import write_scan

    if (from_json is None) == (uri is None):
        raise CliError("give exactly one source: --from-json DIR, or --uri with --db",
                       "e.g. `seams scan --from-json src/seams/sample/collections`")
    started = time.monotonic()
    fixed = False  # bundled fixtures get a fixed timestamp so reruns are byte-identical
    if from_json is not None:
        if not from_json.is_dir() or not any(from_json.glob("*.json")):
            raise CliError(f"no <collection>.json files in {from_json}",
                           "point --from-json at a folder of Extended JSON exports")
        try:
            profiles = profile_json_dir(from_json, sample=sample)
            refs = infer_references(profiles, JsonIdResolver(from_json))
        except ExportFormatError as e:
            raise CliError(str(e), "export with `mongoexport`, either as is or with --jsonArray") from None
        fixed = from_json.resolve() == FIXTURES_DIR.resolve()
        source = FIXTURES_LABEL if fixed else str(from_json)
    else:
        if not db:
            raise CliError("--uri needs --db", "add `--db <database name>`")
        from pymongo import MongoClient

        profiles = profile_mongo(uri, db, sample=sample)
        client: MongoClient = MongoClient(uri)
        try:
            refs = infer_references(profiles, MongoIdResolver(client[db]))
        finally:
            client.close()
        source = f"{_strip_credentials(uri)}/{db}"

    scan = ScanResult(
        source=source, scanned_at=FIXTURE_SCANNED_AT if fixed else _now(), sample_size=sample,
        collections=profiles, references=refs, hazards=detect_hazards(profiles, refs),
        duration_ms=0 if fixed else int((time.monotonic() - started) * 1000),
    )
    write_scan(store, scan)
    return scan


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _scan_summary(scan: ScanResult, store: Path) -> dict[str, Any]:
    return {
        "source": scan.source,
        "scanned_at": scan.scanned_at,
        "store": str(store),
        "collections": [c.name for c in scan.collections],
        "references": _count_by(scan.references, "cls"),
        "hazards": _count_by(scan.hazards, "type"),
    }


def _print_scan_summary(s: dict[str, Any]) -> None:
    refs = ", ".join(f"{n} {c}" for c, n in s["references"].items()) or "none"
    hazards = ", ".join(f"{n} {t}" for t, n in s["hazards"].items()) or "none"
    typer.echo(f"Scanned {s['source']}")
    typer.echo(f"  collections: {len(s['collections'])} ({', '.join(s['collections'])})")
    typer.echo(f"  references:  {refs}")
    typer.echo(f"  hazards:     {hazards}")
    typer.echo(f"  store:       {s['store']}")


@app.command()
def version(json_out: JsonOpt = False) -> None:
    """Print the Seams and Relate versions."""
    import relate

    if json_out:
        _emit({"seams": __version__, "relate-db": relate.__version__})
    else:
        typer.echo(f"seams {__version__} (relate-db {relate.__version__})")


@app.command()
@_handled
def scan(
    from_json: Annotated[Path | None, typer.Option("--from-json", help="Folder of <collection>.json exports.")] = None,
    uri: Annotated[str | None, typer.Option("--uri", envvar="MONGODB_URI", help="MongoDB URI (or set MONGODB_URI).")] = None,
    db: Annotated[str | None, typer.Option("--db", help="Database name (with --uri).")] = None,
    sample: Annotated[int, typer.Option("--sample", min=1, help="Documents sampled per collection.")] = 500,
    store: StoreOpt = DEFAULT_STORE,
    json_out: JsonOpt = False,
) -> None:
    """Profile a database or JSON folder, infer references and hazards, write the store."""
    if from_json is not None:  # an explicit folder wins over MONGODB_URI from the environment
        uri = None
    summary = _scan_summary(_run_scan(from_json, uri, db, sample, store), store)
    if json_out:
        _emit(summary)
    else:
        _print_scan_summary(summary)
        typer.echo("Next: `seams hazards`, `seams path A B`, `seams context`, `seams serve`")


def _path_text(p: JoinPath) -> list[str]:
    chain = " -> ".join([p.start] + [s.to_collection for s in p.steps])
    lines = [f"{chain}  ({len(p.steps)} hops, cost {p.cost:.2f}, "
             f"~{p.est_rows_per_start:.1f} rows per start document)"]
    if p.meaning:
        lines.append(f"  {p.meaning}")
    for s in p.steps:
        flags = f"  [{', '.join(s.hazards)}]" if s.hazards else ""
        lines.append(f"  {s.from_collection}.{s.local_field} -> "
                     f"{s.to_collection}.{s.foreign_field}  conf {s.confidence:.2f}{flags}")
        if s.meaning:
            lines.append(f"      = {s.meaning}")
    return lines


def _distinguishing(p: JoinPath, shown: JoinPath) -> list[str]:
    """Intermediate collections on `p` that `shown` does not pass through."""
    mine = [s.to_collection for s in p.steps[:-1]]
    other = {s.to_collection for s in shown.steps}
    return [c for c in mine if c not in other] or mine


def _ambiguity_lines(search: PathSearch) -> list[str]:
    """The warning printed when no single candidate path is clearly right."""
    shown = search.paths[0]
    lines = [f"WARNING: {search.start} -> {search.end} is ambiguous: {len(search.paths)} "
             f"candidate paths: the runner-up is within {AMBIGUITY_MARGIN} cost of the cheapest, "
             "or the cheapest is broad while a narrow one exists. "
             "A path that goes up a reference and back down also returns other records' "
             "rows. Choose by meaning or use --via."]
    for i, p in enumerate(search.paths, 1):
        lines.append(f"  {i}. " + _path_text(p)[0])
        lines.append("     " + ("listed first, not a recommendation" if i == 1
                                else "via " + ", ".join(_distinguishing(p, shown))))
        if p.meaning:
            lines.append(f"     {p.meaning}")
        lines += [f"     - {s.meaning}" for s in p.steps]
    seen = {s.to_collection for s in shown.steps}
    alt = next((s.to_collection for p in search.paths[1:] for s in p.steps[:-1]
                if s.to_collection not in seen), "COLLECTION")
    lines.append("Shown below: candidate 1 only because it is listed first (narrow routes first, then "
                 "fewer hops and rows; not a recommendation). To pick another, force a collection onto the "
                 f"path, e.g. `seams path {search.start} {search.end} --via {alt}`.")
    return lines


def _path_search(store: Path, a: str, b: str, include_weak: bool,
                 via: str | None = None) -> PathSearch:
    from seams.store import find_join_paths, read_recipes

    _require_store(store)
    names = _known_collections(store)
    for n in (a, b) + ((via,) if via else ()):
        if n not in names:
            raise CliError(f"unknown collection '{n}'", f"pick from: {', '.join(names)}")
    # The default question is answered from the JoinRecipe nodes agents query over MCP.
    # --via and --include-weak ask something the stored recipes do not cover: compute live.
    found = read_recipes(store, a, b) if via is None and not include_weak else None
    if found is None or not found.paths:
        found = find_join_paths(store, a, b, include_weak=include_weak, via=via)
    if not found.paths:
        if via:
            raise CliError(f"no join path from {a} to {b} through {via}",
                           "try another --via, or drop it to see all candidates")
        hint = ("no weak edges connect them either; they likely do not join"
                if include_weak else "retry with --include-weak to allow weak edges")
        raise CliError(f"no join path from {a} to {b}", hint)
    return found


def _path_payload(search: PathSearch, shown: JoinPath,
                  stages: list[dict] | None, notes: list[str] | None) -> dict[str, Any]:
    out = _path_dict(shown)
    out.update(ambiguous=search.ambiguous, recommended=not search.ambiguous, via=search.via,
               candidates=[_path_dict(p) for p in search.paths])
    if stages is not None:
        out["pipeline"] = stages
        out["notes"] = notes or []
    return out


@app.command()
@_handled
def path(
    a: Annotated[str, typer.Argument(help="Start collection.")],
    b: Annotated[str, typer.Argument(help="End collection.")],
    via: Annotated[str | None, typer.Option("--via", help="Force the path through this collection.")] = None,
    include_weak: Annotated[bool, typer.Option("--include-weak", help="Allow weak references.")] = False,
    pipeline: Annotated[bool, typer.Option("--pipeline", help="Print the aggregation pipeline.")] = False,
    store: StoreOpt = DEFAULT_STORE,
    json_out: JsonOpt = False,
) -> None:
    """Find the most confident join path between two collections (several candidates if unclear)."""
    from seams.pipeline import pipeline_notes, render_pipeline
    from seams.store import list_hazards

    search = _path_search(store, a, b, include_weak, via)
    found = search.paths[0]
    stages = notes = None
    if pipeline:
        all_hazards = list_hazards(store)
        stages, notes = render_pipeline(found, all_hazards), pipeline_notes(found, all_hazards)
    if json_out:
        _emit(_path_payload(search, found, stages, notes))
        return
    if search.ambiguous and via is None:
        typer.echo("\n".join(_ambiguity_lines(search)) + "\n")
    typer.echo("\n".join(_path_text(found)))
    if stages is not None:
        typer.echo(f"\ndb.{a}.aggregate(")
        typer.echo(json.dumps(stages, indent=2))
        typer.echo(")")
        for n in notes or []:
            typer.echo(f"Note: {n}")


@app.command()
@_handled
def hazards(
    type_: Annotated[str | None, typer.Option("--type", help="Only this hazard type, e.g. ORPHAN.")] = None,
    store: StoreOpt = DEFAULT_STORE,
    json_out: JsonOpt = False,
) -> None:
    """List hazards, high severity first."""
    from seams.store import list_hazards

    valid = list(get_args(HazardType))
    if type_ is not None:
        type_ = type_.upper()
        if type_ not in valid:
            raise CliError(f"unknown hazard type '{type_}'", f"use one of: {', '.join(valid)}")
    _require_store(store)
    found = list_hazards(store, type_)
    if json_out:
        _emit([asdict(h) for h in found])
        return
    if not found:
        typer.echo("No hazards found.")
        return
    for h in found:
        typer.echo(_hazard_line(h, guidance=True))


@app.command()
@_handled
def explain(
    collection: Annotated[str, typer.Argument(help="Collection name.")],
    store: StoreOpt = DEFAULT_STORE,
    json_out: JsonOpt = False,
) -> None:
    """Show a collection's fields, references in and out, and hazards."""
    from seams.store import explain_collection

    _require_store(store)
    try:
        info = explain_collection(store, collection)
    except KeyError:
        raise CliError(f"unknown collection '{collection}'",
                       f"pick from: {', '.join(_known_collections(store))}") from None
    if json_out:
        _emit(info)
        return
    typer.echo(f"{info['name']}: {info['doc_count']} documents, {info['sampled']} sampled")
    typer.echo("Fields:")
    for f in info["fields"]:
        total = sum(f["types"].values()) or 1
        mix = ", ".join(f"{t} {n / total:.0%}" for t, n in sorted(f["types"].items(), key=lambda x: -x[1]))
        typer.echo(f"  {f['path']}  {mix}{' (array)' if f['is_array'] else ''}  presence {f['presence']:.0%}")
    for title, rows, fmt in (
        ("References out:", info["outbound"],
         lambda r: f"{r['source_path']} -> {r['target_collection']}.{r['target_key']}"),
        ("References in:", info["inbound"],
         lambda r: f"{r['source_collection']}.{r['source_path']} -> {r['target_key']}"),
    ):
        typer.echo(title + ("" if rows else " none"))
        for r in rows:
            typer.echo(f"  {fmt(r)}  conf {r['confidence']:.2f} ({r['class']}, {r['cardinality']})")
    typer.echo("Hazards:" + ("" if info["hazards"] else " none"))
    for h in info["hazards"]:
        typer.echo("  " + _hazard_line(Hazard(**h), guidance=True).replace("\n", "\n  "))


@app.command()
@_handled
def context(
    out: Annotated[Path, typer.Option("--out", help="Where to write the Markdown.")] = Path("DATABASE.md"),
    recipes: Annotated[int, typer.Option("--recipes", min=0, help="Join recipes to include.")] = 5,
    store: StoreOpt = DEFAULT_STORE,
    json_out: JsonOpt = False,
) -> None:
    """Write DATABASE.md, the briefing an agent reads before querying."""
    from seams.context import write_database_md

    _require_store(store)
    write_database_md(store, out, recipes=recipes)
    if json_out:
        _emit({"out": str(out), "recipes": recipes})
    else:
        typer.echo(f"Wrote {out}")


def _mermaid(store: Path) -> str:
    from seams.store import list_references, read_scan_header

    lines = ["flowchart LR"]
    for c in read_scan_header(store).collections:
        lines.append(f"    {c.name}")
    for r in sorted(list_references(store), key=lambda r: r.id):
        arrow = "-.->" if r.cls == "weak" else "-->"
        lines.append(f'    {r.source_collection} {arrow}|"{r.source_path} {r.confidence:.2f}"| '
                     f"{r.target_collection}")
    return "\n".join(lines) + "\n"


def _graph_json(store: Path) -> dict[str, Any]:
    from seams.store import list_hazards, list_references, read_scan_header

    head = read_scan_header(store)
    return {
        "source": head.source,
        "scanned_at": head.scanned_at,
        "collections": [{"name": c.name, "doc_count": c.doc_count, "sampled": c.sampled}
                        for c in head.collections],
        "references": [_ref_dict(r) for r in list_references(store)],
        "hazards": [asdict(h) for h in list_hazards(store)],
    }


@app.command()
@_handled
def graph(
    format_: Annotated[str, typer.Option("--format", help="mermaid, json, html (join map) or viz (raw Relate graph, needs neo4j-viz).")] = "mermaid",
    out: Annotated[Path | None, typer.Option("--out", help="Write to a file (html defaults to docs/graph.html).")] = None,
    store: StoreOpt = DEFAULT_STORE,
    json_out: JsonOpt = False,
) -> None:
    """Export the collection graph as Mermaid, JSON or an interactive HTML join map."""
    fmt = "json" if json_out else format_.lower()
    if fmt not in ("mermaid", "json", "html", "viz"):
        raise CliError(f"unknown format '{format_}'", "use --format mermaid, json, html or viz")
    _require_store(store)
    if fmt in ("html", "viz"):
        if fmt == "html":
            from seams.viz import render_html

            html = render_html(store)
        else:
            from seams.store import visualization_graph

            try:
                html = visualization_graph(store).render().data
            except ImportError:
                raise CliError("the raw graph view needs neo4j-viz, which is not installed",
                               "run `uv sync --extra viz`, or use `--format html`") from None
        target = out or Path("docs/graph.html")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(html, encoding="utf-8")
        typer.echo(f"Wrote {target}")
        return
    text = _mermaid(store) if fmt == "mermaid" else json.dumps(_graph_json(store), indent=2) + "\n"
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        typer.echo(f"Wrote {out}")
    else:
        typer.echo(text, nl=False)


@app.command()
@_handled
def serve(
    store: StoreOpt = DEFAULT_STORE,
    json_out: JsonOpt = False,
) -> None:
    """Serve the store to agents over MCP (stdio, read-only); rescans are picked up automatically."""
    relate_bin = _find_relate()
    if relate_bin is None:
        typer.echo("error: the `relate` CLI is not installed", err=True)
        typer.echo(f"next: install it with `{RELATE_INSTALL}`", err=True)
        raise typer.Exit(code=1)
    _require_store(store)
    from seams.serve import Proxy, relate_command

    # Nothing may be printed to stdout here: it carries the MCP protocol.
    code = Proxy(store, relate_command(relate_bin), sys.stdout.buffer).run(sys.stdin.buffer)
    raise typer.Exit(code=code)


@app.command()
@_handled
def demo(
    store: StoreOpt = DEFAULT_STORE,
    out: Annotated[Path, typer.Option("--out", help="Where to write DATABASE.md.")] = Path("DATABASE.md"),
    map_out: Annotated[Path, typer.Option("--map", help="Where to write the HTML join map.")] = Path("docs/graph.html"),
    json_out: JsonOpt = False,
) -> None:
    """Scan the bundled fixtures; show hazards, an ambiguous join, a type-fixed join, DATABASE.md and the map. Offline."""
    from seams.context import write_database_md
    from seams.viz import render_html
    from seams.pipeline import pipeline_notes, render_pipeline
    from seams.store import list_hazards

    if not FIXTURES_DIR.is_dir():
        raise CliError(f"bundled fixtures not found at {FIXTURES_DIR}",
                       "run the demo from a Seams source checkout")
    start, end = "orders", "feedback"       # the ambiguity example
    booked, via = "sessions", "tickets"      # sessions booked on an order: needs the type fix
    scan_result = _run_scan(FIXTURES_DIR, None, None, 500, store)
    ambiguous = _path_search(store, start, end, include_weak=False)
    search = _path_search(store, start, booked, include_weak=False, via=via)
    found = search.paths[0]
    all_hazards = list_hazards(store)
    stages = render_pipeline(found, all_hazards)
    notes = pipeline_notes(found, all_hazards)
    write_database_md(store, out)
    map_out.parent.mkdir(parents=True, exist_ok=True)
    map_out.write_text(render_html(store), encoding="utf-8")
    summary = _scan_summary(scan_result, store)

    if json_out:
        payload = _path_payload(search, found, stages, notes)
        payload["ambiguity"] = _path_payload(ambiguous, ambiguous.paths[0], None, None)
        _emit({"scan": summary, "hazards": [asdict(h) for h in all_hazards],
               "path": payload, "database_md": str(out), "map": str(map_out)})
        return
    _print_scan_summary(summary)
    typer.echo("\nHazards:")
    for h in all_hazards:
        typer.echo("  " + _hazard_line(h))
    typer.echo(f"\n$ seams path {start} {end}")
    typer.echo("\n".join("  " + line for line in _ambiguity_lines(ambiguous)))
    typer.echo(f"\n# {booked} booked on an order")
    typer.echo(f"$ seams path {start} {booked} --via {via} --pipeline")
    typer.echo("\n".join("  " + line for line in _path_text(found)))
    typer.echo(f"\ndb.{start}.aggregate(")
    typer.echo(json.dumps(stages, indent=2))
    typer.echo(")")
    for n in notes:
        typer.echo(f"Note: {n}")
    typer.echo(f"\nWrote {out} and {map_out} (open it in a browser to see the join map).")
    typer.echo("Next: `seams serve` to give agents the map over MCP.")


def main() -> None:
    app()
