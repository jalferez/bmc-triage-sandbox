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

from triagelab.core import actions, baseline, faults, sim, uefi
from triagelab.core.actions import ResetType
from triagelab.core.derive import View
from triagelab.core.models import BootProgress, NodeState, PowerState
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
    """30, "30s", "45m", "8h", "1h30m" -> seconds."""
    if isinstance(v, int | float):
        return float(v)
    text = str(v).strip().lower()
    parts = re.findall(r"(\d+(?:\.\d+)?)\s*([hms]?)", text)
    if not parts or "".join(n + u for n, u in parts) != text.replace(" ", ""):
        raise ValueError(f"bad duration {v!r}, use things like 90, 45s, 10m, 8h, 1h30m")
    mult = {"h": 3600, "m": 60, "s": 1, "": 1}
    return sum(float(n) * mult[u] for n, u in parts)


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FaultSpec(_M):
    type: str
    target: str
    params: dict[str, Any] = Field(default_factory=dict)


class Event(_M):
    at: float = 0.0  # seconds after the story starts
    fault: FaultSpec | None = None
    power: str | None = None
    delete: str | None = None  # "fs0:\\EFI\\..." file on a firmware file system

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
        n = sum(x is not None for x in (self.fault, self.power, self.delete))
        if n != 1:
            raise ValueError("each event needs exactly one of fault, power, delete")
        if self.power is not None and self.power not in POWER:
            raise ValueError(f"power must be one of {list(POWER)}")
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


CHECKS = ("faults", "host_os", "boots")


class Scenario(_M):
    id: str
    title: str
    difficulty: str = "medium"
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
    debrief: str = ""
    _source: str | None = PrivateAttr(default=None)  # set when loaded from a file

    _dur = field_validator("elapsed", mode="before")(lambda cls, v: parse_duration(v))

    @model_validator(mode="after")
    def _sane(self) -> Scenario:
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
    return out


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


def _apply(tx: Tx, node: NodeState, t: datetime, ev: Event) -> None:
    if ev.fault:
        faults.inject(node, ev.fault.type, ev.fault.target, t, ev.fault.params)
    elif ev.power:
        actions.reset_system(tx, node, t, POWER[ev.power])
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
        if head == "sel" and len(sub) > 1 and sub[1] in SEL_READ:
            out.add("sel")
        elif head in ("sdr", "sensor"):
            out.add("sensors")
        elif head in ("chassis", "power"):
            out.add("chassis")
    elif tool == "journalctl":
        out.add("journal")
    elif tool == "dmesg":
        out.add("dmesg")
    elif tool == "lspci":
        out.add("pcie")
    elif tool.startswith("i2c"):
        out.add("i2c")
    elif tool in ("efibootmgr", "lsblk"):
        out.add("firmware")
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


@dataclass
class Grade:
    scenario: Scenario
    fixed: bool
    problems: list[str]  # why it isn't fixed
    lines: list[Line] = field(default_factory=list)
    minutes: float = 0.0
    cause_ok: bool | None = None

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
    return problems


def grade(
    tx: Tx, sc: Scenario, node: NodeState, view: View, now: datetime, cause: int | None
) -> Grade:
    problems = health(sc, node, view)
    g = Grade(sc, fixed=not problems, problems=problems)
    started = tx.get_meta(STARTED)
    if started:
        g.minutes = (now - datetime.fromisoformat(started)).total_seconds() / 60
    if not g.fixed:
        g.lines.append(Line(-50, "ticket not fixed: " + "; ".join(problems)))

    audit = [(ch, cmd) for _, ch, cmd in tx.list_audit()]
    fixes = {k for f in node.faults for k in f.fixed_by}

    # parts touched
    touched = [cmd for ch, cmd in audit if ch == "hw"]
    wrong = [k for k in touched if k not in fixes]
    for k in wrong[:3]:
        act, part = k.split(":", 1)
        g.lines.append(Line(-10, f"{act} {part} didn't fix anything"))
    if len(wrong) > 3:
        g.lines.append(Line(0, f"(and {len(wrong) - 3} more part swaps, not counted)"))
    if sc.prefer and g.fixed:
        right = [k for k in touched if k in fixes]
        if right and not any(k in sc.prefer for k in right):
            g.lines.append(
                Line(-5, f"fixed, but {' or '.join(sc.prefer)} would have done it cheaper")
            )

    # downtime nobody needed
    if sc.no_downtime and started:
        t0 = datetime.fromisoformat(started)
        downs = [cmd for ts, ch, cmd in tx.list_audit() if ch == "power" and ts >= t0]
        if downs:
            g.lines.append(Line(-10, "took the host down when the fix didn't need it"))

    # safety
    unsafe = [cmd for ch, cmd in audit if ch == "unsafe"]
    for msg in unsafe[:3]:
        g.lines.append(Line(-10, f"unsafe: {msg}"))

    read_sel = False
    for ch, cmd in audit:
        if "sel" in evidence_of(ch, cmd):
            read_sel = True
        if is_sel_clear(ch, cmd) and not read_sel:
            g.lines.append(Line(-15, "cleared the SEL before reading it"))
            break

    # evidence before the first hands-on change
    seen: set[str] = set()
    for ch, cmd in audit:
        if ch == "hw":
            break
        seen |= evidence_of(ch, cmd)
    when = " before touching hardware" if touched else ""
    for e in sc.evidence:
        if e not in seen:
            g.lines.append(Line(-5, f"didn't {EVIDENCE[e]}{when}"))

    if any(is_spoiler(ch, cmd) for ch, cmd in audit):
        g.lines.append(Line(-25, "used the dev commands (lab fault / lab debug)"))

    hints = int(tx.get_meta(HINTS, "0") or 0)
    if hints and sc.hint_cost:
        g.lines.append(Line(-sc.hint_cost * hints, f"used {hints} hint{'s' if hints > 1 else ''}"))

    if sc.root_cause and cause is not None:
        g.cause_ok = cause == sc.root_cause.answer
        if not g.cause_ok:
            g.lines.append(Line(-15, "wrong root cause"))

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
