"""Scenarios: a ticket, some hidden faults, and a grade at the end.

A scenario file says what broke and when. Starting one rebuilds the node from
the baseline at (now - elapsed), plays the events in order while the sim runs,
then runs the sim up to now. So a leak that happened at 2am is already in the
SEL with the power off right after it, just like walking up to a real box in
the morning.

Grading only looks at things the lab already records: the fault records, the
node state and the audit table (every command you ran, every part you touched).
"""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    field_validator,
    model_validator,
)

from triagelab.core import actions, baseline, faults, firmware, netcheck, sim, uefi
from triagelab.core.actions import ResetType
from triagelab.core.bootlog import journal
from triagelab.core.derive import View
from triagelab.core.models import BootProgress, LogEntry, LogName, NodeState, PowerState, Severity
from triagelab.core.store import Store, Tx

POWER = {
    "on": ResetType.ON,
    "off": ResetType.GRACEFUL_SHUTDOWN,
    "force-off": ResetType.FORCE_OFF,
    "restart": ResetType.FORCE_RESTART,
    "cycle": ResetType.POWER_CYCLE,
}

# meta keys
ACTIVE = "active_scenario"
STARTED = "scenario_started"
HINTS = "scenario_hints"
SOURCE = "scenario_source"  # built-in id or the path of the yaml it came from
SCORES = "scores"


class ScenarioError(ValueError):
    pass


def parse_duration(v: Any) -> float:
    """30, "30s", "45m", "8h", "1h30m", "2d" -> seconds."""
    if isinstance(v, int | float):
        return float(v)
    text = str(v).strip().lower()
    parts = re.findall(r"(\d+(?:\.\d+)?)\s*([dhms]?)", text)
    if not parts or "".join(n + u for n, u in parts) != text.replace(" ", ""):
        raise ValueError(f"bad duration {v!r}, use things like 90, 45s, 10m, 8h, 1h30m, 2d")
    mult = {"d": 86400, "h": 3600, "m": 60, "s": 1, "": 1}
    return sum(float(n) * mult[u] for n, u in parts)


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FaultSpec(_M):
    type: str
    target: str
    params: dict[str, Any] = Field(default_factory=dict)


class FirmwareSpec(_M):
    component: str
    version: str
    # update: a real SimpleUpdate that runs from here (BMC reboots, BIOS stages...)
    # factory: the box shipped with it, no history
    via: str = "update"

    @model_validator(mode="after")
    def _known(self) -> FirmwareSpec:
        if self.component not in firmware.COMPONENTS:
            raise ValueError(f"unknown firmware component {self.component!r}")
        if firmware.family(self.component).release(self.version) is None:
            raise ValueError(f"no {self.component} release {self.version!r} in firmware.yaml")
        if self.via not in ("update", "factory"):
            raise ValueError("firmware via must be update or factory")
        return self


class SelSpec(_M):
    # a SEL entry planted in the history, e.g. something harmless from last week
    message: str
    sensor: str | None = None
    type: str | None = None
    severity: str = "OK"
    direction: str = "Asserted"


class JournalSpec(_M):
    unit: str
    message: str
    severity: str = "OK"
    pid: int = 400


LAN_FIELDS = ("ip_address", "netmask", "gateway", "vlan_id", "ip_source", "lan_access")
EVENT_KINDS = ("fault", "power", "delete", "ac", "firmware", "hw", "sel", "journal", "bmc_lan")


class Event(_M):
    at: float = 0.0  # seconds after the story starts
    fault: FaultSpec | None = None
    power: str | None = None
    delete: str | None = None  # "fs0:\\EFI\\..." file on a firmware file system
    ac: str | None = None  # lost | restored: facility power to the whole box
    firmware: FirmwareSpec | None = None
    hw: str | None = None  # "replace:SLOT2": work someone did before the ticket
    sel: SelSpec | None = None
    journal: JournalSpec | None = None
    bmc_lan: dict[str, Any] | None = None  # BMC network settings someone changed

    _dur = field_validator("at", mode="before")(lambda cls, v: parse_duration(v))

    @field_validator("power", mode="before")
    @classmethod
    def _yaml_bool(cls, v: Any) -> Any:
        # yaml reads a bare on/off as true/false
        if isinstance(v, bool):
            return "on" if v else "off"
        return v

    @model_validator(mode="after")
    def _one(self) -> Event:
        n = sum(getattr(self, k) is not None for k in EVENT_KINDS)
        if n != 1:
            raise ValueError(f"each event needs exactly one of {', '.join(EVENT_KINDS)}")
        if self.power is not None and self.power not in POWER:
            raise ValueError(f"power must be one of {list(POWER)}")
        if self.ac is not None and self.ac not in ("lost", "restored"):
            raise ValueError("ac must be lost or restored")
        if self.hw is not None:
            act, _, part = self.hw.partition(":")
            if act not in ("reseat", "replace") or not part:
                raise ValueError("hw must look like replace:PART or reseat:PART")
        if self.bmc_lan is not None:
            bad = set(self.bmc_lan) - set(LAN_FIELDS)
            if bad:
                raise ValueError(f"bmc_lan takes {list(LAN_FIELDS)}, not {sorted(bad)}")
        return self


class RootCause(_M):
    question: str = "What was the root cause?"
    choices: list[str]
    answer: int  # 1-based

    @model_validator(mode="after")
    def _range(self) -> RootCause:
        if not 1 <= self.answer <= len(self.choices):
            raise ValueError("root_cause.answer must point at one of the choices")
        return self


CHECKS = ("faults", "host_os", "boots", "bmc_lan")
TIERS = ("tutorial", "easy", "medium", "hard", "expert")
PAR_DEFAULT = {"tutorial": 15, "easy": 5, "medium": 8, "hard": 10, "expert": 10}  # minutes

# what a ticket exercises; lab progress and lab test report by these
SKILLS: dict[str, str] = {
    "logs": "reading the SEL, BMC journal and dmesg",
    "sensors": "sensors, thresholds and what normal looks like",
    "power": "PSUs, power redundancy, AC loss",
    "cooling": "liquid cooling: flow, pressure, leaks",
    "memory": "soldered memory: ECC, training, crashes",
    "pcie": "PCIe links, AER errors, cards and risers",
    "storage": "NVMe drives",
    "gpu": "GPUs: HBM errors, row remapping, links, thermals",
    "boot": "boot flow: POST, Setup, boot order, UEFI shell",
    "firmware": "firmware versions, release notes, updates",
    "network": "BMC network settings",
    "i2c": "I2C buses and chips",
    "redfish": "doing the job over Redfish",
    "judgment": "red herrings, cheapest fix, no needless downtime",
}


class Scenario(_M):
    id: str
    title: str
    difficulty: str = "medium"
    skills: list[str] = Field(default_factory=list)
    par: float | None = None  # minutes a good tech needs, used in lab test
    brief: str
    elapsed: float = 0.0  # how long before "now" the story starts
    events: list[Event] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    prefer: list[str] = Field(default_factory=list)  # the cheapest correct fix
    checks: list[str] = Field(default_factory=lambda: ["faults", "host_os"])
    root_cause: RootCause | None = None
    hints: list[str] = Field(default_factory=list)
    hint_cost: int = 5
    no_downtime: bool = False  # fixable with the host up: powering it off costs points
    # versions that must still be installed at the end (e.g. "don't roll back the BIOS")
    expect_firmware: dict[str, str] = Field(default_factory=dict)
    debrief: str = ""
    _source: str | None = PrivateAttr(default=None)  # set when loaded from a file

    _dur = field_validator("elapsed", mode="before")(lambda cls, v: parse_duration(v))

    @field_validator("par", mode="before")
    @classmethod
    def _par(cls, v: Any) -> Any:
        return None if v is None else parse_duration(v) / 60

    @property
    def par_minutes(self) -> float:
        return self.par if self.par is not None else PAR_DEFAULT.get(self.difficulty, 10)

    @model_validator(mode="after")
    def _sane(self) -> Scenario:
        if self.difficulty not in TIERS:
            raise ValueError(f"difficulty must be one of {list(TIERS)}")
        for sk in self.skills:
            if sk not in SKILLS:
                raise ValueError(f"unknown skill {sk!r}, expected one of {list(SKILLS)}")
        for ev in self.events:
            if ev.at > self.elapsed:
                raise ValueError(f"event at {ev.at:g}s is after elapsed ({self.elapsed:g}s)")
        for c in self.checks:
            if c not in CHECKS:
                raise ValueError(f"unknown check {c!r}, expected one of {list(CHECKS)}")
        for e in self.evidence:
            if e not in EVIDENCE:
                raise ValueError(f"unknown evidence {e!r}, expected one of {list(EVIDENCE)}")
        return self


# loading


def _builtin_dir():
    return resources.files("triagelab.data").joinpath("scenarios")


def load_file(path: Path) -> Scenario:
    try:
        doc = yaml.safe_load(Path(path).read_text())
        sc = Scenario.model_validate(doc)
    except (OSError, yaml.YAMLError, ValueError) as e:
        raise ScenarioError(f"{path}: {e}") from None
    sc._source = str(Path(path).resolve())
    return sc


def builtin() -> list[Scenario]:
    out = []
    for f in sorted(_builtin_dir().iterdir(), key=lambda f: f.name):
        if f.name.endswith((".yaml", ".yml")):
            out.append(Scenario.model_validate(yaml.safe_load(f.read_text())))
    # easiest first; the file number breaks ties
    return sorted(out, key=lambda sc: TIERS.index(sc.difficulty) if sc.difficulty in TIERS else 99)


def find(name: str) -> Scenario:
    """A built-in scenario id, or a path to a yaml file."""
    if name.endswith((".yaml", ".yml")) or "/" in name:
        return load_file(Path(name))
    for sc in builtin():
        if sc.id == name:
            return sc
    ids = ", ".join(sc.id for sc in builtin())
    raise ScenarioError(f"no scenario {name!r}. Try one of: {ids}")


# starting


_SEV = {"ok": Severity.OK, "warning": Severity.WARNING, "critical": Severity.CRITICAL}


def _apply(tx: Tx, node: NodeState, t: datetime, ev: Event) -> None:
    if ev.fault:
        faults.inject(node, ev.fault.type, ev.fault.target, t, ev.fault.params)
    elif ev.power:
        actions.reset_system(tx, node, t, POWER[ev.power])
    elif ev.ac == "lost":
        actions.ac_lost(tx, node, t)
    elif ev.ac == "restored":
        actions.ac_restored(tx, node, t)
    elif ev.firmware:
        fw = ev.firmware
        if fw.via == "factory":
            firmware.set_version(tx, node, t, fw.component, fw.version, "factory", logged=False)
        else:
            fam = firmware.family(fw.component)
            url = firmware.image_url(fam, fam.release(fw.version))  # type: ignore[arg-type]
            try:
                firmware.start(tx, node, t, url, [fw.component])
            except firmware.UpdateError as e:
                raise ScenarioError(f"firmware event: {e}") from None
    elif ev.hw:
        act, _, part = ev.hw.partition(":")
        if part not in actions.hw_targets(node):
            raise ScenarioError(f"hw event: unknown part {part!r}")
        actions.do_hw(tx, node, t, actions.HwAction(act), part)
    elif ev.sel:
        e = ev.sel
        tx.append_log(
            LogEntry(
                log=LogName.SEL,
                ts=t,
                message=e.message,
                severity=_SEV.get(e.severity.lower(), Severity.OK),
                sensor=e.sensor,
                sensor_type=e.type,
                direction=e.direction,
            )
        )
    elif ev.journal:
        j = ev.journal
        sev = _SEV.get(j.severity.lower(), Severity.OK)
        tx.append_log(journal(t, j.unit, j.pid, j.message, sev))
    elif ev.bmc_lan:
        for k, v in ev.bmc_lan.items():
            setattr(node.manager, k, v)
    elif ev.delete:
        fs, _, path = ev.delete.partition(":")
        if fs not in uefi.FS_VOLUME or not path:
            raise ScenarioError(f"bad delete target {ev.delete!r}, expected fs0:\\path")
        uefi.delete(node, fs, path)


def start(store: Store, sc: Scenario, now: datetime) -> None:
    t0 = now - timedelta(seconds=sc.elapsed)
    baseline.initialize(store, now=t0)
    with store.transaction() as tx:
        node = tx.load()
        try:
            for ev in sorted(sc.events, key=lambda e: e.at):
                t = t0 + timedelta(seconds=ev.at)
                sim.tick(tx, node, t)
                _apply(tx, node, t, ev)
        except (faults.FaultError, actions.ActionError) as e:
            raise ScenarioError(f"{sc.id}: setup failed: {e}") from None
        sim.tick(tx, node, now)
        tx.set_meta(ACTIVE, sc.id)
        tx.set_meta(SOURCE, sc._source or sc.id)
        tx.set_meta(STARTED, now.isoformat())
        tx.set_meta(HINTS, "0")
        tx.save(node)


def active(tx: Tx) -> Scenario | None:
    if not tx.get_meta(ACTIVE):
        return None
    try:
        return find(tx.get_meta(SOURCE) or tx.get_meta(ACTIVE) or "")
    except ScenarioError:
        return None


def end(tx: Tx) -> None:
    for k in (ACTIVE, SOURCE, STARTED, HINTS):
        tx.set_meta(k, "")


def next_hint(tx: Tx, sc: Scenario) -> tuple[int, str] | None:
    used = int(tx.get_meta(HINTS, "0") or 0)
    if used >= len(sc.hints):
        return None
    tx.set_meta(HINTS, str(used + 1))
    return used + 1, sc.hints[used]


# reading the audit trail

# evidence group -> does this (channel, command) count
EVIDENCE: dict[str, str] = {
    "sel": "read the SEL (ipmitool sel list/elist/get)",
    "sensors": "check sensors (ipmitool sdr/sensor)",
    "journal": "read the BMC journal (journalctl)",
    "dmesg": "read the host kernel log (dmesg)",
    "pcie": "look at PCIe (lspci, or pci in the UEFI shell)",
    "i2c": "poke the I2C bus (i2cdetect/i2cget/i2cdump)",
    "firmware": "look at the boot setup (efibootmgr, Setup, or the UEFI shell)",
    "chassis": "check chassis/power status (ipmitool chassis status, power status)",
    "updates": "check firmware versions and update history (UpdateService, ipmitool mc info)",
    "notes": "read the release notes on the firmware repo (curl http://fwrepo.lab)",
    "lan": "check the BMC network settings (ipmitool lan print)",
    "gpu": "check the GPUs (sbxgpu, or Redfish Processors / GPU HBM)",
}

SEL_READ = {"list", "elist", "get", "save", "writeraw"}
TOOL_CHANNELS = ("bmc", "host")


def _words(command: str) -> list[str]:
    try:
        return shlex.split(command)
    except ValueError:
        return command.split()


def _ipmi_sub(words: list[str]) -> list[str]:
    """`ipmitool -I lanplus -H x sel elist` -> ["sel", "elist"]"""
    rest, i = [], 1
    while i < len(words):
        w = words[i]
        if w.startswith("-") and len(w) == 2 and w not in ("-v", "-c"):
            i += 2  # option with a value
            continue
        if w.startswith("-"):
            i += 1
            continue
        rest = words[i:]
        break
    return rest


def evidence_of(channel: str, command: str) -> set[str]:
    out: set[str] = set()
    if channel == "host-fw":
        out.add("firmware")
        if command.startswith("uefi> pci"):
            out.add("pcie")
        return out
    if channel == "redfish":
        return _redfish_evidence(command)
    if channel not in TOOL_CHANNELS:
        return out
    words = _words(command)
    if not words:
        return out
    tool = words[0]
    if tool == "ipmitool":
        sub = _ipmi_sub(words)
        head = sub[0] if sub else ""
        arg = sub[1] if len(sub) > 1 else ""
        if head == "sel" and arg in SEL_READ:
            out.add("sel")
        elif head in ("sdr", "sensor"):
            out.add("sensors")
        elif head in ("chassis", "power"):
            out.add("chassis")
        elif head == "mc" and arg in ("info", "getsysinfo"):
            out.add("updates")
        elif head == "lan" and arg in ("print", ""):
            out.add("lan")
    elif tool == "journalctl":
        out.add("journal")
    elif tool == "dmesg":
        # on the BMC it's the BMC's own kernel: part of its logs, not the host's
        out.add("journal" if channel == "bmc" else "dmesg")
    elif tool == "lspci":
        out.add("pcie")
    elif tool.startswith("i2c"):
        out.add("i2c")
    elif tool in ("efibootmgr", "lsblk"):
        out.add("firmware")
    elif tool == "sbxgpu" and "reset" not in words:
        out.add("gpu")
    elif tool == "curl" and "fwrepo.lab" in command and "RELEASE-NOTES" in command:
        out.add("notes")
    return out


# Redfish paths -> the same evidence groups as the matching tool
_REDFISH_PATHS = [
    ("/LogServices/SEL", "sel"),
    ("/LogServices/Journal", "journal"),
    ("/Sensors", "sensors"),
    ("/PowerSubsystem", "sensors"),
    ("/ThermalSubsystem", "sensors"),
    ("/PCIeDevices", "pcie"),
    ("/Storage", "firmware"),
    ("/UpdateService", "updates"),
    ("/TaskService", "updates"),
    ("/LogServices/UpdateHistory", "updates"),
    ("/EthernetInterfaces", "lan"),
    ("/Processors/GPU", "gpu"),
    ("_HBM", "gpu"),
]
_REDFISH_CHASSIS = ("/redfish/v1/Systems/1", "/redfish/v1/Chassis/1")


def _redfish_evidence(command: str) -> set[str]:
    # command is "GET /redfish/v1/..." as the Redfish service audits it
    method, _, path = command.partition(" ")
    if method != "GET":
        return set()
    if path.rstrip("/") in _REDFISH_CHASSIS:
        return {"chassis"}
    return {group for part, group in _REDFISH_PATHS if part in path}


def is_sel_clear(channel: str, command: str) -> bool:
    if channel == "redfish":
        return (
            command.startswith("POST ")
            and "/LogServices/SEL/Actions/LogService.ClearLog" in command
        )
    if channel not in TOOL_CHANNELS:
        return False
    words = _words(command)
    if not words or words[0] != "ipmitool":
        return False
    return _ipmi_sub(words)[:2] == ["sel", "clear"]


def is_spoiler(channel: str, command: str) -> bool:
    return channel == "lab" and command.startswith(("lab fault", "lab debug"))


# grading


@dataclass
class Line:
    points: int  # negative = lost
    text: str
    kind: str = ""  # what kind of mistake, for lab progress


# kind -> how lab progress names a habit
KINDS = {
    "not_fixed": "left the ticket unfixed",
    "wrong_part": "swapped parts that weren't broken",
    "pricier": "used a pricier fix than needed",
    "downtime": "took the host down without needing to",
    "unsafe": "tried unsafe hardware work",
    "sel_cleared": "cleared the SEL before reading it",
    "evidence": "touched hardware before gathering evidence",
    "spoiler": "used the dev commands",
    "hints": "needed hints",
    "cause": "named the wrong root cause",
    "overtime": "went over par time",
}


@dataclass
class Grade:
    scenario: Scenario
    fixed: bool
    problems: list[str]  # why it isn't fixed
    lines: list[Line] = field(default_factory=list)
    minutes: float = 0.0
    cause_ok: bool | None = None
    hints: int = 0

    @property
    def score(self) -> int:
        return max(0, min(100, 100 + sum(ln.points for ln in self.lines)))

    @property
    def verdict(self) -> str:
        s = self.score
        if not self.fixed:
            return "Not fixed"
        if s >= 90:
            return "Clean fix"
        if s >= 70:
            return "Fixed, with some mess"
        return "Fixed the hard way"


def booting(view: View) -> bool:
    """Host is on and still on its way to the OS (not stuck)."""
    return (
        view.node.system.power_state is PowerState.ON
        and view.boot_progress is not BootProgress.OS_RUNNING
        and not view.post_stalled
        and view.fw_stop is None
    )


def health(sc: Scenario, node: NodeState, view: View) -> list[str]:
    problems = []
    if "faults" in sc.checks:
        if node.active_faults():
            problems.append("the original problem is still there")
    if "host_os" in sc.checks:
        if node.system.power_state is not PowerState.ON:
            problems.append("host is powered off")
        elif view.boot_progress is not BootProgress.OS_RUNNING:
            problems.append("host is not running the OS")
    if "boots" in sc.checks:
        stop, _, _ = actions.walk_boot_options(node, list(node.system.firmware.boot_order))
        if stop is not None:
            problems.append("a normal boot still doesn't reach the OS loader")
    if "bmc_lan" in sc.checks:
        bad = netcheck.problems(node)
        if node.manager.ip_address != netcheck.BMC_IP:
            bad.append(f"BMC IP is {node.manager.ip_address}, should be {netcheck.BMC_IP}")
        if bad:
            problems.append("BMC network: " + "; ".join(bad))
    for comp, version in sc.expect_firmware.items():
        have = firmware.installed(node, comp)
        if have != version:
            problems.append(f"{comp} is on {have}, the ticket needed {version}")
    return problems


OVERTIME_PER_MIN = 2
OVERTIME_MAX = 20


def _fix_text(key: str) -> str:
    """reseat:SLOT2 -> "reseat SLOT2", for the grade report."""
    if key == faults.AC_CYCLE_FIX:
        return "an AC power cycle"
    act, part = key.split(":", 1)
    if act == faults.GPU_RESET:
        return f"a reset of {part}"
    return f"a firmware update of {part}" if act == "firmware" else f"{act} {part}"


def grade(
    tx: Tx,
    sc: Scenario,
    node: NodeState,
    view: View,
    now: datetime,
    cause: int | None,
    timed: bool = False,
) -> Grade:
    problems = health(sc, node, view)
    g = Grade(sc, fixed=not problems, problems=problems)
    started = tx.get_meta(STARTED)
    t0 = datetime.fromisoformat(started) if started else None
    if t0:
        g.minutes = (now - t0).total_seconds() / 60
    if not g.fixed:
        g.lines.append(Line(-50, "ticket not fixed: " + "; ".join(problems), "not_fixed"))

    # only what you did counts, not the history the scenario set up
    rows = [(ts, ch, cmd) for ts, ch, cmd in tx.list_audit() if t0 is None or ts >= t0]
    audit = [(ch, cmd) for _, ch, cmd in rows]
    fixes = {k for f in node.faults for k in f.fixed_by}

    # parts touched
    touched = [cmd for ch, cmd in audit if ch == "hw"]
    flashed = [cmd for ch, cmd in audit if ch == "fw"]
    # a GPU reset that didn't help costs nothing: no part, no downtime
    wrong = [k for k in touched if k not in fixes and not k.startswith(faults.GPU_RESET)]
    for k in wrong[:3]:
        g.lines.append(Line(-10, f"{_fix_text(k)} didn't fix anything", "wrong_part"))
    if len(wrong) > 3:
        g.lines.append(Line(0, f"(and {len(wrong) - 3} more part swaps, not counted)"))
    if sc.prefer and g.fixed:
        right = [k for k in touched + flashed if k in fixes]
        if right and not any(k in sc.prefer for k in right):
            cheaper = " or ".join(_fix_text(p) for p in sc.prefer)
            g.lines.append(Line(-5, f"fixed, but {cheaper} would have done it cheaper", "pricier"))

    # downtime nobody needed
    if sc.no_downtime and any(ch == "power" for ch, _ in audit):
        g.lines.append(Line(-10, "took the host down when the fix didn't need it", "downtime"))

    # safety
    unsafe = [cmd for ch, cmd in audit if ch == "unsafe"]
    for msg in unsafe[:3]:
        g.lines.append(Line(-10, f"unsafe: {msg}", "unsafe"))

    read_sel = False
    for ch, cmd in audit:
        if "sel" in evidence_of(ch, cmd):
            read_sel = True
        if is_sel_clear(ch, cmd) and not read_sel:
            g.lines.append(Line(-15, "cleared the SEL before reading it", "sel_cleared"))
            break

    # evidence before the first hands-on change
    seen: set[str] = set()
    for ch, cmd in audit:
        if ch in ("hw", "fw"):
            break
        seen |= evidence_of(ch, cmd)
    when = " before touching hardware" if touched or flashed else ""
    for e in sc.evidence:
        if e not in seen:
            g.lines.append(Line(-5, f"didn't {EVIDENCE[e]}{when}", "evidence"))

    if any(is_spoiler(ch, cmd) for ch, cmd in audit):
        g.lines.append(Line(-25, "used the dev commands (lab fault / lab debug)", "spoiler"))

    g.hints = int(tx.get_meta(HINTS, "0") or 0)
    if g.hints and sc.hint_cost:
        n = g.hints
        g.lines.append(Line(-sc.hint_cost * n, f"used {n} hint{'s' if n > 1 else ''}", "hints"))

    if sc.root_cause and cause is not None:
        g.cause_ok = cause == sc.root_cause.answer
        if not g.cause_ok:
            g.lines.append(Line(-15, "wrong root cause", "cause"))

    if timed and g.minutes > sc.par_minutes:
        over = g.minutes - sc.par_minutes
        pts = min(OVERTIME_MAX, int(over) * OVERTIME_PER_MIN)
        if pts:
            g.lines.append(
                Line(-pts, f"{over:.0f} min over par ({sc.par_minutes:g} min)", "overtime")
            )

    if not g.lines:
        g.lines.append(Line(0, "nothing to take points off for"))
    return g


def save_score(tx: Tx, g: Grade, now: datetime) -> None:
    scores = json.loads(tx.get_meta(SCORES, "{}") or "{}")
    old = scores.get(g.scenario.id, {})
    best = max(old.get("best", 0), g.score)
    scores[g.scenario.id] = {"best": best, "last": g.score, "at": now.isoformat()}
    tx.set_meta(SCORES, json.dumps(scores))


def scores(tx: Tx) -> dict[str, dict]:
    return json.loads(tx.get_meta(SCORES, "{}") or "{}")
