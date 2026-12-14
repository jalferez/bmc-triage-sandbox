"""lab command line."""

from __future__ import annotations

import json
import shlex
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from triagelab import __version__
from triagelab.core import actions, baseline, clock, faults, scenarios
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
def _session(audit: bool | str = True) -> Iterator[Session]:
    # audit=True logs what was typed, a string logs that instead
    if isinstance(audit, str):
        command: str | None = audit
    else:
        command = shlex.join(["lab", *sys.argv[1:]]) if audit else None
    try:
        with session(_store(), "lab" if audit else None, command) as s:
            yield s
    except StoreNotInitialized as e:
        err.print(f"[red]{e}[/red]")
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
        scenario = ses.tx.get_meta(scenarios.ACTIVE) or "none"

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
    except StoreNotInitialized as e:
        err.print(f"[red]{e}[/red]")
        raise typer.Exit(code=1) from None
    raise typer.Exit(code=code)


@app.command()
def serve(
    host: Annotated[str, typer.Option(help="Address to listen on")] = "127.0.0.1",
    port: Annotated[int, typer.Option(help="Port to listen on")] = 8000,
) -> None:
    """Run the BMC's Redfish service (Ctrl+C to stop)."""
    store = _store()
    if not store.is_initialized():
        err.print("[red]No node yet, run `lab init` first.[/red]")
        raise typer.Exit(code=1)
    import uvicorn

    from triagelab.redfish.app import create_app

    url = f"http://{host}:{port}/redfish/v1"
    console.print(f"Redfish service on [bold]{url}[/bold]  (login admin / admin)")
    console.print(f"  try: curl -s -u admin:admin {url}/Systems/1 | python3 -m json.tool")
    console.print("  docs: docs/REDFISH.md, API browser at /docs. Ctrl+C to stop.\n")
    uvicorn.run(create_app(store), host=host, port=port, log_level="warning")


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
        info = actions.hw_describe(ses.node)
    t = Table("Part", "What's on it", "Hot-swap")
    for name, hot in sorted(targets.items()):
        t.add_row(name, info.get(name, ""), "yes" if hot else "no, power off first")
    console.print(t)
    console.print(
        "[dim]lab hw reseat PART = pull it out and push it back in (fixes bad contact). "
        "lab hw replace PART = swap in a new one (fixes a dead part).[/dim]"
    )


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


def _spoiler_check() -> None:
    """During a scenario the dev commands cost points, so ask first."""
    try:
        with _store().transaction() as tx:
            sid = tx.get_meta(scenarios.ACTIVE)
    except StoreNotInitialized:
        return
    if sid:
        console.print(
            f"[yellow]Scenario {sid} is running.[/yellow] This shows you the answer "
            "and costs 25 points when you submit."
        )
        typer.confirm("Go ahead anyway?", abort=True)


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
    """Inject a fault, e.g. `lab fault inject coolant_leak CPU0_PLATE`."""
    _spoiler_check()
    with _session(f"lab fault inject {fault_type} {target}") as ses:
        try:
            f = faults.inject(ses.node, fault_type, target, ses.now, _parse_params(param or []))
        except faults.FaultError as e:
            err.print(f"[red]Error:[/red] {e}")
            raise typer.Exit(code=2) from None
    console.print(f"Injected {f.id}: {f.type} on {f.target}")


@fault_app.command("list")
def fault_list() -> None:
    """Show all faults, active and resolved."""
    _spoiler_check()
    with _session("lab fault list") as ses:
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
    _spoiler_check()
    with _session("lab debug sensors") as ses:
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
    _spoiler_check()
    with _session(f"lab debug log {name}") as ses:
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
    _spoiler_check()
    with _session(f"lab debug state {subsystem or ''}".strip()) as ses:
        doc = ses.node.model_dump(mode="json")
    if subsystem:
        if subsystem not in NodeState.SUBSYSTEMS:
            err.print(f"[red]Unknown subsystem[/red] {subsystem!r}")
            raise typer.Exit(code=2)
        doc = doc[subsystem]
    print(json.dumps(doc, indent=2))


# scenarios

scenario_app = typer.Typer(
    help="Practice tickets: something is broken, find it and fix it.", no_args_is_help=True
)
app.add_typer(scenario_app, name="scenario")


def _active(tx) -> scenarios.Scenario:
    sc = scenarios.active(tx)
    if sc is None:
        err.print("No scenario running. Start one with [bold]lab scenario start NAME[/bold].")
        raise typer.Exit(code=1)
    return sc


def _brief(sc: scenarios.Scenario) -> None:
    console.print(f"[bold]{sc.title}[/bold]  ({sc.id}, {sc.difficulty})\n")
    console.print(sc.brief.rstrip())


@scenario_app.command("list")
def scenario_list() -> None:
    """Show the scenarios you can play."""
    try:
        with _store().transaction() as tx:
            done = scenarios.scores(tx)
    except StoreNotInitialized:
        done = {}
    t = Table("Name", "Difficulty", "Title", "Best")
    for sc in scenarios.builtin():
        best = done.get(sc.id, {}).get("best")
        t.add_row(sc.id, sc.difficulty, sc.title, "" if best is None else str(best))
    console.print(t)


@scenario_app.command("start")
def scenario_start(
    name: Annotated[str, typer.Argument(help="Scenario name, or a path to a .yaml file")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask.")] = False,
) -> None:
    """Rebuild the node, break it the way the scenario says, and show the ticket."""
    try:
        sc = scenarios.find(name)
    except scenarios.ScenarioError as e:
        err.print(f"[red]{e}[/red]")
        raise typer.Exit(code=1) from None
    store = _store()
    if store.is_initialized() and not yes:
        try:
            with store.transaction() as tx:
                running = tx.get_meta(scenarios.ACTIVE)
        except StoreNotInitialized:
            running = None
        if running:
            typer.confirm(f"Scenario {running} is still running. Drop it?", abort=True)
    try:
        scenarios.start(store, sc, clock.now())
    except scenarios.ScenarioError as e:
        err.print(f"[red]{e}[/red]")
        raise typer.Exit(code=1) from None
    _brief(sc)
    console.print(
        "\n[dim]Every command you can use: lab scenario commands\n"
        f"Stuck? lab scenario hint ({_hint_price(sc)}). "
        "Done? lab scenario submit.[/dim]"
    )


def _hint_price(sc: scenarios.Scenario) -> str:
    return f"{sc.hint_cost} points each" if sc.hint_cost else "free on this one"


CHEAT_SHEET = """\
[bold]1. Your normal terminal: the ticket[/bold]
  lab scenario status          show the ticket again
  lab scenario hint            next hint
  lab scenario submit          done: answer the root cause question, get graded
  lab scenario abandon         give up and see the answer
  lab status                   power, boot progress, POST code at a glance

[bold]2. Your normal terminal: your hands at the rack[/bold]
  lab power status             is the host on or off
  lab power on | off           power button (off = clean shutdown)
  lab power force-off          hold the power button
  lab power cycle | restart    off and on again / reset button
  lab bmc reset                reboot the BMC (host stays up)
  lab hw parts                 every part, what's on it, and if it's hot-swap
  lab hw reseat PART           pull it out, push it back in (bad contact)
  lab hw replace PART          swap in a new one (dead part)
  Parts that aren't hot-swap need the host off first.

[bold]3. lab console bmc[/bold]  (login admin / admin, type exit to leave)
  ipmitool sel elist           event log: what happened and when. Read this first
  ipmitool sdr elist           every sensor and its reading
  ipmitool sdr type "Cooling Device"   coolant flow, pressure, leak sensors
  ipmitool sensor              sensors with thresholds
  ipmitool chassis status      power and fault flags
  journalctl                   BMC daemon logs (journalctl -p warning for problems)
  i2cdetect -y BUS             which chips answer on a bus (-- = nothing there)
  i2cget / i2cdump             read a chip's registers

[bold]4. lab console host[/bold]  (login host / host, type exit to leave)
  lspci                        PCIe devices
  lspci -vv -s 3b:00.0         one device in detail, LnkCap vs LnkSta = link width
  dmesg                        kernel log (dmesg --level=err,warn for problems)
  efibootmgr -v                boot entries and boot order
  lsblk / nvme list            disks the kernel can see
  nvme smart-log /dev/nvme0    drive health
  edac-util -v                 memory errors per DIMM since this boot
  ipmitool sel elist           the BMC's event log, from the host side
  reboot / poweroff
  During POST: F2 = Setup, F11 = Boot Manager (UEFI shell is in there)

[bold]5. lab serve[/bold]  (Redfish on http://127.0.0.1:8000, login admin / admin)
  Run it in a second terminal, then from any terminal:
  curl -su admin:admin localhost:8000/redfish/v1/Systems/1
  .../Managers/1/LogServices/SEL/Entries     event log (same as sel elist)
  .../Chassis/1/Sensors                      sensors, .../Sensors/NAME for thresholds
  .../Systems/1/PCIeDevices                  slots, LanesInUse vs MaxLanes
  Counts the same as the ipmitool / lspci reads. More in docs/REDFISH.md

Full reference: docs/COMMANDS.md. Walkthrough: docs/TUTORIAL.md\
"""


@scenario_app.command("commands")
def scenario_commands() -> None:
    """Cheat sheet: every command you can use to work a ticket."""
    console.print(CHEAT_SHEET, highlight=False)


@scenario_app.command("status")
def scenario_status() -> None:
    """Show the ticket again."""
    with _session(audit=False) as ses:
        sc = _active(ses.tx)
        started = ses.tx.get_meta(scenarios.STARTED)
        hints = int(ses.tx.get_meta(scenarios.HINTS, "0") or 0)
        now = ses.now
    _brief(sc)
    mins = (now - datetime.fromisoformat(started)).total_seconds() / 60 if started else 0
    console.print(f"\n[dim]{mins:.0f} min in, {hints}/{len(sc.hints)} hints used[/dim]")


@scenario_app.command("hint")
def scenario_hint() -> None:
    """Get the next hint (costs points, except in the tutorial)."""
    with _session(audit=False) as ses:
        sc = _active(ses.tx)
        h = scenarios.next_hint(ses.tx, sc)
    if h is None:
        console.print("No more hints for this one.")
        return
    n, text = h
    console.print(f"[bold]Hint {n}/{len(sc.hints)}:[/bold] {text}")
    if sc.hint_cost:
        console.print(f"[dim](-{sc.hint_cost} points)[/dim]")


def _ask_cause(sc: scenarios.Scenario) -> int | None:
    rc = sc.root_cause
    if rc is None:
        return None
    console.print(f"\n[bold]{rc.question}[/bold]")
    for i, c in enumerate(rc.choices, 1):
        console.print(f"  {i}) {c}")
    while True:
        raw = typer.prompt("Answer")
        if raw.isdigit() and 1 <= int(raw) <= len(rc.choices):
            return int(raw)
        console.print(f"Pick a number from 1 to {len(rc.choices)}.")


@scenario_app.command("submit")
def scenario_submit(
    cause: Annotated[
        int | None, typer.Option("--cause", "-c", help="Root cause choice, skips the question")
    ] = None,
    force: Annotated[
        bool, typer.Option("--force", help="Grade now even if the host is still booting")
    ] = False,
) -> None:
    """Close the ticket and get graded."""
    with _session(audit=False) as ses:
        sc = _active(ses.tx)
        if scenarios.booting(ses.view) and not force:
            console.print(
                f"The host is still booting ({ses.view.boot_progress.value}). Give it a minute "
                "and submit again, or use --force."
            )
            return
    if cause is None and sc.root_cause is not None:
        cause = _ask_cause(sc)
    elif cause is not None and sc.root_cause and not 1 <= cause <= len(sc.root_cause.choices):
        err.print(f"[red]--cause must be 1 to {len(sc.root_cause.choices)}[/red]")
        raise typer.Exit(code=2)
    with _session(audit=False) as ses:
        g = scenarios.grade(ses.tx, sc, ses.node, ses.view, ses.now, cause)
        scenarios.save_score(ses.tx, g, ses.now)
        scenarios.end(ses.tx)
    _report(g)


def _report(g: scenarios.Grade) -> None:
    sc = g.scenario
    color = "green" if g.fixed and g.score >= 70 else "yellow" if g.fixed else "red"
    console.print(f"\n[bold]{sc.title}[/bold]")
    console.print(f"[{color}]{g.verdict}: {g.score}/100[/{color}]  ({g.minutes:.0f} min)\n")
    t = Table("Points", "Why", box=None)
    for ln in g.lines:
        t.add_row(f"{ln.points:+d}" if ln.points else "0", ln.text)
    console.print(t)
    if sc.root_cause and g.cause_ok is not None:
        right = sc.root_cause.choices[sc.root_cause.answer - 1]
        mark = "[green]right[/green]" if g.cause_ok else "[red]wrong[/red]"
        console.print(f"\nRoot cause: {mark}. It was: {right}")
    if sc.debrief:
        console.print(f"\n[bold]What happened[/bold]\n{sc.debrief.rstrip()}")


@scenario_app.command("abandon")
def scenario_abandon(
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask.")] = False,
) -> None:
    """Give up and see the answer. The node stays broken so you can poke at it."""
    if not yes:
        typer.confirm("Give up and show the answer?", abort=True)
    with _session(audit=False) as ses:
        sc = _active(ses.tx)
        rows = list(ses.node.faults)
        scenarios.end(ses.tx)
    console.print(f"[bold]{sc.title}[/bold]: answer\n")
    t = Table("Fault", "Target", "State", "Fixed by")
    for f in rows:
        state = "fixed" if f.resolved else "still broken"
        t.add_row(f.type, f.target, state, ", ".join(f.fixed_by))
    if rows:
        console.print(t)
    if sc.root_cause:
        console.print(f"Root cause: {sc.root_cause.choices[sc.root_cause.answer - 1]}")
    if sc.debrief:
        console.print(f"\n{sc.debrief.rstrip()}")


if __name__ == "__main__":
    app()
