"""lab command line."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from triagelab import __version__
from triagelab.core import baseline
from triagelab.core.models import LogName, NodeState
from triagelab.core.store import Store, StoreNotInitialized

app = typer.Typer(
    name="lab",
    help="BMC & server fault-injection / triage sandbox.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()
err = Console(stderr=True)


class _Ctx:
    db: Path | None = None


def _store() -> Store:
    return Store.open(_Ctx.db)


def _load(store: Store) -> NodeState:
    try:
        with store.transaction() as tx:
            return tx.load()
    except StoreNotInitialized:
        err.print("[red]No sandbox node found.[/red] Run [bold]lab init[/bold] first.")
        raise typer.Exit(code=1) from None


def _version(value: bool) -> None:
    if value:
        console.print(f"triagelab {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    db: Annotated[
        Path | None,
        typer.Option("--db", envvar="TRIAGELAB_DB", help="Path to the sandbox database."),
    ] = None,
    version: Annotated[
        bool, typer.Option("--version", callback=_version, is_eager=True, help="Show version.")
    ] = False,
) -> None:
    _Ctx.db = db


@app.command()
def init(
    force: Annotated[
        bool, typer.Option("--force", "-f", help="Overwrite an existing sandbox node.")
    ] = False,
) -> None:
    """Create a fresh, healthy sandbox node."""
    store = _store()
    if store.is_initialized() and not force:
        err.print(
            f"[yellow]A sandbox node already exists[/yellow] at {store.path}\n"
            "Use [bold]lab reset[/bold] to restore it to healthy, or "
            "[bold]lab init --force[/bold] to recreate it."
        )
        raise typer.Exit(code=1)
    node = baseline.initialize(store)
    console.print(f"[green]Initialized[/green] node [bold]{node.node_id}[/bold] at {store.path}")


@app.command()
def reset(
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask for confirmation.")] = False,
) -> None:
    """Restore the node to the healthy baseline (clears faults, logs and audit trail)."""
    store = _store()
    if not yes:
        typer.confirm("Reset node to healthy baseline? Logs and progress will be lost", abort=True)
    node = baseline.initialize(store)
    console.print(f"[green]Reset[/green] node [bold]{node.node_id}[/bold] to healthy baseline.")


@app.command()
def status() -> None:
    """Show a quick summary of the node."""
    store = _store()
    node = _load(store)
    with store.transaction() as tx:
        counts = {log: tx.count_log(log) for log in LogName}
        scenario = tx.get_meta("active_scenario", "none")

    s, m = node.system, node.manager
    t = Table(show_header=False, box=None, padding=(0, 2))
    t.add_column(style="bold cyan")
    t.add_column()
    t.add_row("Node", f"{node.node_id}  ({s.model})")
    t.add_row("Host power", s.power_state.value)
    t.add_row("Boot progress", s.boot_progress.value)
    t.add_row("BMC", f"{m.state.value}  fw {m.firmware_version}  @ {m.ip_address}")
    t.add_row("Scenario", scenario)
    t.add_row(
        "Logs",
        f"SEL {counts[LogName.SEL]}  |  dmesg {counts[LogName.DMESG]}  |  "
        f"event {counts[LogName.EVENT]}",
    )
    t.add_row("Database", str(store.path))
    console.print(t)


@app.command("state")
def state_cmd(
    subsystem: Annotated[
        str | None,
        typer.Argument(help=f"One of: {', '.join(NodeState.SUBSYSTEMS)}. Omit for everything."),
    ] = None,
) -> None:
    """Dump raw node state as JSON (debug, shows the answers)."""
    node = _load(_store())
    doc = node.model_dump(mode="json")
    if subsystem:
        if subsystem not in NodeState.SUBSYSTEMS:
            err.print(f"[red]Unknown subsystem[/red] {subsystem!r}")
            raise typer.Exit(code=2)
        doc = doc[subsystem]
    print(json.dumps(doc, indent=2))


if __name__ == "__main__":
    app()
