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
from triagelab.core import actions, baseline, clock, faults, guide, progress, scenarios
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
    _drop_test(store)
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
    _drop_test(store)
    node = baseline.initialize(store)
    console.print(f"[green]Reset[/green] node [bold]{node.node_id}[/bold] to healthy baseline.")


def _drop_test(store: Store) -> None:
    """A reset in the middle of a skills test ends the test."""
    try:
        with store.transaction() as tx:
            if progress.abandon_test(tx, clock.now()):
                err.print("[yellow]Skills test abandoned.[/yellow]")
    except StoreNotInitialized:
        pass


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
    t.add_row("BIOS", s.bios_version)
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
    action: Annotated[str, typer.Argument(help=f"status, ac-cycle or one of: {', '.join(_POWER)}")],
) -> None:
    """Control host power (like pressing the buttons on the front of the server)."""
    if action == "status":
        with _session(audit=False) as ses:
            console.print(f"Host power is {ses.node.system.power_state.value}")
        return
    if action == "ac-cycle":
        with _session() as ses:
            _done(ses.record(actions.ac_cycle(ses.tx, ses.node, ses.now)))
        return
    if action not in _POWER:
        choices = ", ".join(["status", *_POWER, "ac-cycle"])
        err.print(f"[red]Unknown power action[/red] {action!r}. Use one of: {choices}")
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


# learning aids (no spoilers, fine during a scenario or a test)


@app.command("map")
def map_cmd(
    part: Annotated[
        str | None, typer.Argument(help="A part, e.g. BMC, HOST, PSU1, SLOT2, CPU0_MEM2")
    ] = None,
) -> None:
    """How the node fits together: which computer sees which part, and how."""
    with _session(audit=False) as ses:
        if part is None:
            console.print("\n".join(guide.node_map(ses.node)), highlight=False, markup=False)
            return
        info = guide.part_info(ses.node, part)
    if info is None:
        err.print(
            f"[red]No part called {part}.[/red] lab map shows the whole node, "
            "lab hw parts lists the parts you can touch."
        )
        raise typer.Exit(code=1)
    console.print(f"[bold]{part.upper()}[/bold]")
    console.print(info.what, highlight=False)
    console.print(f"\n[bold]Who sees it[/bold]\n{info.seen_by}", highlight=False)
    console.print("\n[bold]How to check it[/bold]")
    for line in info.check:
        console.print(f"  {line}", highlight=False, markup=False)
    console.print(f"\n[bold]Hands on[/bold]\n{info.hands_on}", highlight=False)


@app.command("guide")
def guide_cmd(
    number: Annotated[int | None, typer.Argument(help="Symptom number from the list")] = None,
) -> None:
    """Where to look first: BMC or host, by symptom."""
    if number is None:
        console.print(f"[bold]Rule one[/bold]\n{guide.FIRST_RULE}\n", highlight=False)
        console.print("[bold]What are you seeing?[/bold]")
        for i, sym in enumerate(guide.SYMPTOMS, 1):
            console.print(f"  {i}. {sym.title}", highlight=False)
        console.print("\n[dim]lab guide N for the steps. lab map for how the parts connect.[/dim]")
        return
    if not 1 <= number <= len(guide.SYMPTOMS):
        n = len(guide.SYMPTOMS)
        err.print(f"[red]Pick a number from 1 to {n}.[/red] lab guide lists them.")
        raise typer.Exit(code=1)
    sym = guide.SYMPTOMS[number - 1]
    console.print(f"[bold]{sym.title}[/bold]", highlight=False)
    console.print(f"\n[bold]Start at:[/bold] {sym.start}", highlight=False)
    console.print("\n[bold]Steps[/bold]")
    for i, step in enumerate(sym.steps, 1):
        console.print(f"  {i}. {step}", highlight=False, markup=False)
    console.print("\n[bold]Usual causes[/bold]")
    for c in sym.causes:
        console.print(f"  - {c}", highlight=False, markup=False)
    console.print(f"\n[dim]{guide.FIRST_RULE}[/dim]", highlight=False)


# dev tools (these give away the answers)


def _spoiler_check() -> None:
    """During a scenario the dev commands cost points, so ask first."""
    try:
        with _store().transaction() as tx:
            sid = tx.get_meta(scenarios.ACTIVE)
            testing = progress.active_test(tx) is not None
    except StoreNotInitialized:
        return
    if testing:
        err.print("[red]Not during a skills test.[/red] (lab test abandon ends it)")
        raise typer.Exit(code=1)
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
            stats = progress.per_ticket(progress.attempts(tx))
    except StoreNotInitialized:
        done, stats = {}, {}
    t = Table("Name", "Difficulty", "Title", "Par", "Tries", "Best")
    for sc in scenarios.builtin():
        best = done.get(sc.id, {}).get("best")
        tries = stats[sc.id].tries if sc.id in stats else 0
        t.add_row(
            sc.id,
            sc.difficulty,
            sc.title,
            f"{sc.par_minutes:g}m",
            str(tries) if tries else "",
            "" if best is None else str(best),
        )
    console.print(t)
    console.print(
        "[dim]Your history: lab progress. Timed run of harder tickets: lab test start[/dim]"
    )


@scenario_app.command("start")
def scenario_start(
    name: Annotated[str, typer.Argument(help="Scenario name, or a path to a .yaml file")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask.")] = False,
) -> None:
    """Rebuild the node, break it the way the scenario says, and show the ticket."""
    _not_in_test("start another scenario")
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
        "\n[dim]New to this? lab map shows what talks to what, "
        "lab guide says where to look first.\n"
        "Every command you can use: lab scenario commands\n"
        f"Stuck? lab scenario hint ({_hint_price(sc)}). "
        "Done? lab scenario submit.[/dim]"
    )


def _test_state() -> dict | None:
    try:
        with _store().transaction() as tx:
            return progress.active_test(tx)
    except StoreNotInitialized:
        return None


def _not_in_test(what: str) -> None:
    if _test_state() is not None:
        err.print(
            f"[red]Can't {what} during a skills test.[/red] lab test status shows where you "
            "are, lab test skip skips this ticket, lab test abandon ends the test."
        )
        raise typer.Exit(code=1)


def _hint_price(sc: scenarios.Scenario) -> str:
    return f"{sc.hint_cost} points each" if sc.hint_cost else "free on this one"


CHEAT_SHEET = """\
[bold]0. Lost? Not sure where to look?[/bold]
  lab map                      the node: BMC vs host, and which wires go where
  lab map PART                 one part: who sees it, how to check it
  lab guide                    symptoms, and whether to start at the BMC or the host

[bold]1. Your normal terminal: the ticket[/bold]
  lab scenario status          show the ticket again
  lab scenario hint            next hint
  lab scenario submit          done: answer the root cause question, get graded
  lab scenario abandon         give up and see the answer
  lab status                   power, boot progress, POST code at a glance
  lab test status              in a skills test: which ticket, time against par
  lab test skip | abandon      in a skills test: skip this ticket / end the test

[bold]2. Your normal terminal: your hands at the rack[/bold]
  lab power status             is the host on or off
  lab power on | off           power button (off = clean shutdown)
  lab power force-off          hold the power button
  lab power cycle | restart    off and on again / reset button
  lab power ac-cycle           pull both power cords, wait, plug back in (BMC too)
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
  dmesg                        the BMC's own kernel: dead chips, PSU and GPU alerts
  i2cdetect -y BUS             which chips answer on a bus (-- = nothing there)
  i2cget / i2cdump             read a chip's registers
  ipmitool mc info             BMC firmware version
  ipmitool lan print 1         BMC IP, gateway, VLAN
  curl http://fwrepo.lab/      firmware repo: images and RELEASE-NOTES.txt

[bold]4. lab console host[/bold]  (login host / host, type exit to leave)
  lspci                        PCIe devices
  lspci -vv -s 3b:00.0         one device in detail, LnkCap vs LnkSta = link width
  dmesg                        kernel log (dmesg --level=err,warn for problems)
  efibootmgr -v                boot entries and boot order
  lsblk / nvme list            disks the kernel can see
  nvme smart-log /dev/nvme0    drive health
  edac-util -v                 memory errors per location since this boot
  sbxgpu                       the four GPUs: temps, clocks, HBM errors, row remap, job
  sbxgpu -q -i N               one GPU in detail; sbxgpu reset -i N resets just that GPU
  ipmitool sel elist           the BMC's event log, from the host side
  reboot / poweroff
  During POST: F2 or s = Setup, F11 or b = Boot Manager (UEFI shell is in there)

[bold]5. Redfish, from inside lab console bmc[/bold]
  curl -k -u admin:admin https://localhost/redfish/v1/Systems/1
  .../redfish/v1/Managers/1/LogServices/SEL/Entries   event log (same as sel elist)
  .../redfish/v1/Chassis/1/Sensors                    sensors, Sensors/NAME for thresholds
  .../redfish/v1/Systems/1/PCIeDevices/SLOT2          LanesInUse vs MaxLanes
  .../redfish/v1/Systems/1/Processors/GPU0            a GPU: health, clocks, throttling
  .../redfish/v1/Systems/1/Memory/GPU0_HBM/MemoryMetrics   HBM errors, row remapping
  .../redfish/v1/UpdateService/FirmwareInventory      every firmware version
  .../redfish/v1/Managers/1/LogServices/UpdateHistory/Entries   who flashed what
  POST .../UpdateService/Actions/UpdateService.SimpleUpdate
       -d '{"ImageURI": "http://fwrepo.lab/FAMILY/IMAGE"}'   flash, then watch TaskService
  POST with -X POST -H 'Content-Type: application/json' -d '{...}'
  Counts the same as the ipmitool / lspci reads. More in docs/REDFISH.md

Full reference: docs/COMMANDS.md. Walkthrough: docs/TUTORIAL.md. Basics: docs/HOW_IT_WORKS.md\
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
    test = _test_state()
    if test is not None:
        sid = progress.current(test).id
        err.print(
            "[red]No hints in a skills test[/red], it's graded on what you find yourself.\n"
            f"Want hints on this one? Practice it on its own afterwards: lab scenario start {sid}"
        )
        raise typer.Exit(code=1)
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
    test = _test_state()
    with _session(audit=False) as ses:
        g = scenarios.grade(ses.tx, sc, ses.node, ses.view, ses.now, cause, timed=bool(test))
        scenarios.save_score(ses.tx, g, ses.now)
        attempt = progress.record(ses.tx, g, ses.now, "test" if test else "practice")
        scenarios.end(ses.tx)
        now = ses.now
    _report(g)
    if test:
        _next_in_test(test, attempt, now)


def _next_in_test(test: dict, attempt: dict, now: datetime) -> None:
    nxt = progress.finish_ticket(_store(), test, attempt, now)
    if nxt is None:
        _test_report(test)
        return
    n, total = test["index"] + 1, len(test["queue"])
    console.print(f"\n[bold]--- Skills test: ticket {n} of {total} ---[/bold]  "
                  f"(par {nxt.par_minutes:g} min, the clock is running)\n")  # fmt: skip
    _brief(nxt)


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
    """Give up and see the answer. In a skills test this ends the whole test."""
    if _test_state() is not None:
        test_abandon(yes)
        return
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


# progress


@app.command("progress")
def progress_cmd(
    clear: Annotated[
        bool, typer.Option("--clear", help="Forget every attempt, score and test.")
    ] = False,
) -> None:
    """Your history: tickets, skills, habits that cost you points, skills tests."""
    store = _store()
    if clear:
        typer.confirm("Forget all your scores, attempts and skills tests?", abort=True)
        with store.transaction() as tx:
            progress.clear(tx)
        console.print("History cleared.")
        return
    try:
        with store.transaction() as tx:
            rows = progress.attempts(tx)
            done_tests = progress.tests(tx)
    except StoreNotInitialized:
        rows, done_tests = [], []
    catalog = scenarios.builtin()
    if not rows:
        console.print("Nothing yet. Start with [bold]lab scenario list[/bold].")
        return

    stats = progress.per_ticket(rows)
    fixed = sum(st.fixed for st in stats.values())
    console.print(
        f"[bold]{len(rows)} attempts[/bold] on {len(stats)} of {len(catalog)} tickets, "
        f"{fixed} fixed\n"
    )
    t = Table("Ticket", "Tier", "Tries", "Best", "Last", "Avg time", "Par", title="Tickets")
    for sc in catalog:
        st = stats.get(sc.id)
        if st is None:
            continue
        slow = st.avg_minutes > sc.par_minutes
        avg = f"{st.avg_minutes:.0f}m" + (" [yellow](slow)[/yellow]" if slow else "")
        t.add_row(sc.id, sc.difficulty, str(st.tries), _score(st.best), _score(st.last), avg,
                  f"{sc.par_minutes:g}m")  # fmt: skip
    console.print(t)

    t = Table("Skill", "Covered", "Avg best", "What it is", title="Skills")
    for skill, ss in progress.per_skill(rows, catalog).items():
        avg = "-" if ss.best_avg is None else _score(round(ss.best_avg))
        t.add_row(skill, f"{ss.tried}/{ss.tickets}", avg, scenarios.SKILLS[skill])
    console.print(t)

    hb = progress.habits(rows)
    if hb:
        last = min(len(rows), 20)
        t = Table("Habit", "Tickets", "Points lost", title=f"What cost you points (last {last})")
        for name, n, pts in hb[:6]:
            t.add_row(name, str(n), str(pts))
        console.print(t)

    if done_tests:
        t = Table("When", "Tier", "Tickets", "Scores", "Average", "Result", title="Skills tests")
        for x in done_tests[-8:]:
            res = "[green]pass[/green]" if x["passed"] else "[red]fail[/red]"
            if x["how"] == "abandoned":
                res += " (abandoned)"
            t.add_row(x["started"][:16].replace("T", " "), x["tier"], str(len(x["tickets"])),
                      " ".join(str(v) for v in x["scores"]), f"{x['average']:g}", res)  # fmt: skip
        console.print(t)


def _score(v: int) -> str:
    color = "green" if v >= 90 else "yellow" if v >= 70 else "red"
    return f"[{color}]{v}[/{color}]"


# skills test

test_app = typer.Typer(
    help="Skills test: harder tickets back to back, timed, no hints.", no_args_is_help=True
)
app.add_typer(test_app, name="test")


@test_app.command("start")
def test_start(
    tier: Annotated[
        str, typer.Option(help="hard (hard+expert), medium (medium+hard) or all")
    ] = "hard",
    count: Annotated[int, typer.Option(help="How many tickets.")] = 3,
    seed: Annotated[int | None, typer.Option(help="Same seed, same tickets.")] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask.")] = False,
) -> None:
    """Start a skills test."""
    _not_in_test("start another test")
    try:
        chosen = progress.pick(tier, count, seed)
    except progress.ExamError as e:
        err.print(f"[red]{e}[/red]")
        raise typer.Exit(code=2) from None
    par = sum(sc.par_minutes for sc in chosen)
    console.print(
        f"[bold]Skills test[/bold]: {len(chosen)} tickets, {tier} tier, par {par:g} min total.\n"
        "Rules: no hints, no dev commands. Every minute over a ticket's par costs "
        f"{scenarios.OVERTIME_PER_MIN} points (up to {scenarios.OVERTIME_MAX}). "
        "lab scenario submit moves to the next ticket, lab test skip skips one (0 points), "
        "lab test abandon ends the test.\n"
        f"Pass: average {progress.PASS_AVG}+ and every ticket fixed."
    )
    if not yes:
        typer.confirm("Ready? The clock starts now", abort=True)
    test, first = progress.start_test(_store(), clock.now(), tier, count, seed)
    console.print(f"\n[bold]--- Skills test: ticket 1 of {len(test['queue'])} ---[/bold]  "
                  f"(par {first.par_minutes:g} min)\n")  # fmt: skip
    _brief(first)
    console.print(
        "\n[dim]lab scenario commands for the cheat sheet. lab test status any time, "
        "lab test skip to skip a ticket, lab test abandon to end the test.[/dim]"
    )


@test_app.command("status")
def test_status() -> None:
    """Where you are in the skills test."""
    with _session(audit=False) as ses:
        test = progress.active_test(ses.tx)
        started = ses.tx.get_meta(scenarios.STARTED)
        now = ses.now
    if test is None:
        console.print("No skills test running. [bold]lab test start[/bold] to begin.")
        return
    sc = progress.current(test)
    on = (now - datetime.fromisoformat(started)).total_seconds() / 60 if started else 0
    total = (now - datetime.fromisoformat(test["started"])).total_seconds() / 60
    over = " [red](over par)[/red]" if on > sc.par_minutes else ""
    console.print(
        f"Ticket {test['index'] + 1} of {len(test['queue'])}: [bold]{sc.title}[/bold] "
        f"({sc.difficulty})\n{on:.0f} of {sc.par_minutes:g} min{over}, "
        f"{total:.0f} min into the test"
    )
    for r in test["results"]:
        console.print(f"  done: {scenarios.find(r['id']).title}  {r['score']}/100")


@test_app.command("abandon")
def test_abandon(
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask.")] = False,
) -> None:
    """End the skills test now. Tickets not done score 0. (lab test stop does the same.)"""
    if _test_state() is None:
        console.print("No skills test running.")
        return
    if not yes:
        typer.confirm("End the whole skills test? Tickets not done score 0", abort=True)
    with _store().transaction() as tx:
        test = progress.abandon_test(tx, clock.now())
    if test is None:
        console.print("No skills test running.")
        return
    console.print("Skills test ended.")
    _test_report(test)


@test_app.command("stop", hidden=True)
def test_stop(
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask.")] = False,
) -> None:
    """Same as lab test abandon."""
    test_abandon(yes)


@test_app.command("skip")
def test_skip(
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask.")] = False,
) -> None:
    """Give up on this ticket only (0 points) and go to the next one."""
    test = _test_state()
    if test is None:
        console.print("No skills test running.")
        return
    if not yes:
        typer.confirm("Skip this ticket? It scores 0 and the test moves on", abort=True)
    with _session(audit=False) as ses:
        sc = _active(ses.tx)
        g = scenarios.Grade(sc, fixed=False, problems=["skipped"])
        g.lines.append(scenarios.Line(-100, "skipped", "not_fixed"))
        started = ses.tx.get_meta(scenarios.STARTED) or test["started"]
        g.minutes = (ses.now - datetime.fromisoformat(started)).total_seconds() / 60
        attempt = progress.record(ses.tx, g, ses.now, "test")
        scenarios.end(ses.tx)
        now = ses.now
    console.print(f"Skipped {sc.title}.")
    _next_in_test(test, attempt, now)


def _test_report(test: dict) -> None:
    rep = progress.report(test)
    console.print("\n[bold]=== Skills test report ===[/bold]")
    t = Table("Ticket", "Tier", "Score", "Time", "Par", "Verdict")
    for r in test["results"]:
        sc = scenarios.find(r["id"])
        t.add_row(sc.title, sc.difficulty, _score(r["score"]), f"{r['minutes']:.0f}m",
                  f"{r['par']:g}m", r["verdict"])  # fmt: skip
    console.print(t)
    t = Table("Skill", "Score", title="By skill")
    for skill, v in rep["skills"].items():
        t.add_row(skill, _score(round(v)))
    console.print(t)
    result = "[green]PASS[/green]" if rep["passed"] else "[red]FAIL[/red]"
    console.print(
        f"Average {rep['average']:g}/100, {rep['minutes']:.0f} min against a par of "
        f"{rep['par']:g}. {result}"
    )
    weak = [k for k, v in rep["skills"].items() if v < progress.PASS_AVG]
    if weak:
        console.print(f"Work on: {', '.join(weak)}. lab scenario list shows tickets for each.")


if __name__ == "__main__":
    app()
