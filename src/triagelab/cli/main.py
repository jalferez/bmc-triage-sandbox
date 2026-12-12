"""lab command line."""

from __future__ import annotations

import json
import shlex
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from triagelab import __version__
from triagelab.core import actions, baseline, faults
from triagelab.core.actions import ActionError, ResetType
from triagelab.core.models import LogName, NodeState
from triagelab.core.runtime import Session, session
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


@contextmanager
def _session(audit: bool = True) -> Iterator[Session]:
    command = shlex.join(["lab", *sys.argv[1:]]) if audit else None
    try:
        with session(_store(), "lab" if audit else None, command) as s:
            yield s
    except StoreNotInitialized:
        err.print("[red]No sandbox node found.[/red] Run [bold]lab init[/bold] first.")
        raise typer.Exit(code=1) from None
    except ActionError as e:
        err.print(f"[red]Error:[/red] {e}")
        raise typer.Exit(code=1) from None


def _done(result: actions.Result) -> None:
    color = "yellow" if result.unsafe else "green"
    console.print(f"[{color}]{result.message}[/{color}]")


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
    with _session(audit=False) as ses:
        v, node = ses.view, ses.node
        counts = {log: ses.tx.count_log(log) for log in LogName}
        scenario = ses.tx.get_meta("active_scenario", "none")

    s, m = node.system, node.manager
    t = Table(show_header=False, box=None, padding=(0, 2))
    t.add_column(style="bold cyan")
    t.add_column()
    t.add_row("Node", f"{node.node_id}  ({s.model})")
    t.add_row("Host power", s.power_state.value)
    t.add_row("Boot progress", f"{v.boot_progress.value}  (POST code {v.post_code:#04x})")
    t.add_row("BMC", f"{m.state.value}  fw {m.firmware_version}  @ {m.ip_address}")
    if s.identify_forced or (s.identify_until and s.identify_until > ses.now):
        t.add_row("Identify LED", "blinking")
    t.add_row("Scenario", scenario)
    t.add_row(
        "Logs",
        f"SEL {counts[LogName.SEL]}  |  dmesg {counts[LogName.DMESG]}  |  "
        f"event {counts[LogName.EVENT]}",
    )
    t.add_row("Database", str(_store().path))
    console.print(t)


@app.command("console")
def console_cmd(
    target: Annotated[str, typer.Argument(help="bmc or host")],
) -> None:
    """Connect to the serial console of the BMC or the host."""
    if target not in ("bmc", "host"):
        err.print("[red]Console target must be bmc or host[/red]")
        raise typer.Exit(code=2)
    from triagelab.console.console import open_console

    try:
        code = open_console(_store(), target)
    except StoreNotInitialized:
        err.print("[red]No sandbox node found.[/red] Run [bold]lab init[/bold] first.")
        raise typer.Exit(code=1) from None
    raise typer.Exit(code=code)


# power / bmc

_POWER = {
    "on": ResetType.ON,
    "off": ResetType.GRACEFUL_SHUTDOWN,
    "force-off": ResetType.FORCE_OFF,
    "restart": ResetType.FORCE_RESTART,
    "cycle": ResetType.POWER_CYCLE,
}


@app.command()
def power(
    action: Annotated[str, typer.Argument(help=f"status or one of: {', '.join(_POWER)}")],
) -> None:
    """Control host power (like pressing the buttons on the front of the server)."""
    if action == "status":
        with _session(audit=False) as ses:
            console.print(f"Host power is {ses.node.system.power_state.value}")
        return
    if action not in _POWER:
        err.print(f"[red]Unknown power action[/red] {action!r}. Use one of: {', '.join(_POWER)}")
        raise typer.Exit(code=2)
    with _session() as ses:
        _done(ses.record(actions.reset_system(ses.tx, ses.node, ses.now, _POWER[action])))


bmc_app = typer.Typer(help="BMC controls.", no_args_is_help=True)
app.add_typer(bmc_app, name="bmc")


@bmc_app.command("reset")
def bmc_reset() -> None:
    """Reboot the BMC. The host keeps running."""
    with _session() as ses:
        _done(ses.record(actions.reset_bmc(ses.tx, ses.node, ses.now)))


# hands-on hardware

hw_app = typer.Typer(
    help="Physical work on the server: reseat or replace parts.", no_args_is_help=True
)
app.add_typer(hw_app, name="hw")


@hw_app.command("parts")
def hw_parts() -> None:
    """List the parts you can reseat or replace."""
    with _session(audit=False) as ses:
        targets = actions.hw_targets(ses.node)
    t = Table("Part", "Hot-swap")
    for name, hot in sorted(targets.items()):
        t.add_row(name, "yes" if hot else "no (power off first)")
    console.print(t)


@hw_app.command("reseat")
def hw_reseat(part: str) -> None:
    """Pull a part out and push it back in."""
    with _session() as ses:
        _done(ses.record(actions.hw(ses.tx, ses.node, ses.now, "reseat", part)))


@hw_app.command("replace")
def hw_replace(part: str) -> None:
    """Swap a part for a known good one."""
    with _session() as ses:
        _done(ses.record(actions.hw(ses.tx, ses.node, ses.now, "replace", part)))


# dev tools (these give away the answers)

fault_app = typer.Typer(help="[dev] Inject and inspect faults by hand.", no_args_is_help=True)
app.add_typer(fault_app, name="fault")


@fault_app.command("types")
def fault_types() -> None:
    """List fault types."""
    t = Table("Type", "What happens", "Default params")
    for ft in faults.FAULT_TYPES.values():
        t.add_row(ft.name, ft.summary, json.dumps(ft.defaults) if ft.defaults else "")
    console.print(t)


def _parse_params(raw: list[str]) -> dict:
    out = {}
    for item in raw:
        if "=" not in item:
            err.print(f"[red]Bad param[/red] {item!r}, expected key=value")
            raise typer.Exit(code=2)
        k, v = item.split("=", 1)
        try:
            out[k] = json.loads(v)
        except json.JSONDecodeError:
            out[k] = v
    return out


@fault_app.command("inject")
def fault_inject(
    fault_type: str,
    target: str,
    param: Annotated[list[str] | None, typer.Option("--param", "-p", help="key=value")] = None,
) -> None:
    """Inject a fault, e.g. `lab fault inject fan_failure FAN2`."""
    with _session(audit=False) as ses:
        try:
            f = faults.inject(ses.node, fault_type, target, ses.now, _parse_params(param or []))
        except faults.FaultError as e:
            err.print(f"[red]Error:[/red] {e}")
            raise typer.Exit(code=2) from None
    console.print(f"Injected {f.id}: {f.type} on {f.target}")


@fault_app.command("list")
def fault_list() -> None:
    """Show all faults, active and resolved."""
    with _session(audit=False) as ses:
        rows = list(ses.node.faults)
    t = Table("ID", "Type", "Target", "State", "Fixed by")
    for f in rows:
        t.add_row(
            f.id, f.type, f.target, "resolved" if f.resolved else "ACTIVE", ", ".join(f.fixed_by)
        )
    console.print(t)


debug_app = typer.Typer(help="[dev] Look at raw state, sensors and logs.", no_args_is_help=True)
app.add_typer(debug_app, name="debug")


@debug_app.command("sensors")
def debug_sensors() -> None:
    """Every sensor reading right now."""
    with _session(audit=False) as ses:
        v = ses.view
    t = Table("Sensor", "Reading", "Unit", "Status")
    for sensor in v.node.chassis.sensors:
        r = v.reading(sensor.id)
        val = "-" if r.value is None else f"{r.value:g}"
        style = "" if r.status in ("ok", "ns") else "bold red"
        t.add_row(
            sensor.name, val, sensor.unit, f"[{style}]{r.status}[/{style}]" if style else r.status
        )
    console.print(t)


@debug_app.command("log")
def debug_log(
    name: Annotated[str, typer.Argument(help="sel, dmesg or event")],
    tail: Annotated[int | None, typer.Option("--tail", "-n")] = None,
) -> None:
    """Print a log."""
    try:
        log = LogName(name)
    except ValueError:
        err.print("[red]Log must be sel, dmesg or event[/red]")
        raise typer.Exit(code=2) from None
    with _session(audit=False) as ses:
        entries = ses.tx.list_log(log, limit=tail)
    for e in entries:
        print(f"{e.id:>4}  {e.ts:%Y-%m-%d %H:%M:%S}  {e.severity.value:<8}  {e.message}")


@debug_app.command("state")
def debug_state(
    subsystem: Annotated[
        str | None,
        typer.Argument(help=f"One of: {', '.join(NodeState.SUBSYSTEMS)}. Omit for everything."),
    ] = None,
) -> None:
    """Dump raw node state as JSON."""
    with _session(audit=False) as ses:
        doc = ses.node.model_dump(mode="json")
    if subsystem:
        if subsystem not in NodeState.SUBSYSTEMS:
            err.print(f"[red]Unknown subsystem[/red] {subsystem!r}")
            raise typer.Exit(code=2)
        doc = doc[subsystem]
    print(json.dumps(doc, indent=2))


if __name__ == "__main__":
    app()
