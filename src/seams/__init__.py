"""Seams: a MongoDB join map for AI agents, stored in Relate."""

import typer

__version__ = "0.1.0"

app = typer.Typer(
    help="Infer how MongoDB collections reference each other and store the map in Relate.",
    no_args_is_help=True,
)


@app.command()
def version() -> None:
    """Print the Seams and Relate versions."""
    import relate

    typer.echo(f"seams {__version__} (relate-db {relate.__version__})")


@app.command()
def demo() -> None:
    """Run the full pipeline on the bundled fixtures (not implemented yet)."""
    typer.echo("demo: not implemented yet")
    raise typer.Exit(code=1)


def main() -> None:
    app()
