"""Things that change the node: power, BMC reset, clearing logs, hands-on hardware work.

Redfish, ipmitool and the lab CLI all call these, so a power off looks the same
no matter where it came from.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from triagelab.core import bootlog
from triagelab.core.bootlog import journal
from triagelab.core.derive import BMC_REBOOT_S, derive
from triagelab.core.models import (
    BootProgress,
    LogEntry,
    LogName,
    ManagerState,
    NodeState,
    PowerState,
    Severity,
)
from triagelab.core.store import Tx


class ActionError(Exception):
    """The action can't be done right now (wrong state, bad target...)."""


class ResetType(StrEnum):
    # names match Redfish ResetType values
    ON = "On"
    FORCE_OFF = "ForceOff"
    GRACEFUL_SHUTDOWN = "GracefulShutdown"
    FORCE_RESTART = "ForceRestart"
    POWER_CYCLE = "PowerCycle"


@dataclass
class Result:
    message: str
    unsafe: bool = False  # flagged for the grader


def _sel(tx: Tx, ts: datetime, msg: str, sev: Severity = Severity.OK, **kw) -> None:
    tx.append_log(LogEntry(log=LogName.SEL, ts=ts, message=msg, severity=sev, **kw))


def _require_bmc(node: NodeState, now: datetime) -> None:
    if not derive(node, now).bmc_up:
        raise ActionError("BMC is not responding (rebooting)")


# power


def _power_on(tx: Tx, node: NodeState, now: datetime) -> None:
    s = node.system
    s.current_boot_device = s.boot_override if s.boot_override != "none" else "disk"
    if not s.boot_override_persistent:
        s.boot_override = "none"
    s.power_state = PowerState.ON
    s.power_on_at = now
    s.host_boot_at = None
    s.boot_progress = BootProgress.NONE
    node.sim.stall_logged = False
    node.sim.aer_logged = {}
    node.sim.throttle_events = {}
    for e in bootlog.host_power_on_entries(now):
        tx.append_log(e)


def _power_off(tx: Tx, node: NodeState, now: datetime) -> None:
    s = node.system
    s.power_state = PowerState.OFF
    s.power_on_at = None
    s.host_boot_at = None
    s.boot_progress = BootProgress.NONE
    s.post_code = 0x00
    _sel(
        tx,
        now,
        "Power Unit: power off",
        sensor="Host Power",
        sensor_type="Power Unit",
        direction="Asserted",
        data={"event": "power_off_down"},
    )


def reset_system(tx: Tx, node: NodeState, now: datetime, reset_type: ResetType | str) -> Result:
    _require_bmc(node, now)
    rt = ResetType(reset_type)
    tx.append_log(journal(now, "sbx-powerctl", 330, f"host power request: {rt.value}"))
    on = node.system.power_state is PowerState.ON

    if rt is ResetType.ON:
        if on:
            raise ActionError("host is already powered on")
        _power_on(tx, node, now)
        return Result("Host power on")

    if rt is ResetType.POWER_CYCLE and not on:
        _power_on(tx, node, now)
        return Result("Host was off, powered on")

    if not on:
        raise ActionError("host is already powered off")

    if rt is ResetType.GRACEFUL_SHUTDOWN:
        if not derive(node, now).host_up:
            raise ActionError("host OS did not respond to the shutdown request, use ForceOff")
        tx.append_log(
            LogEntry(
                log=LogName.DMESG, ts=now, message="reboot: Power down", data={"level": "info"}
            )
        )
        _power_off(tx, node, now)
        return Result("Host shut down gracefully")

    if rt is ResetType.FORCE_OFF:
        _power_off(tx, node, now)
        return Result("Host forced off")

    # ForceRestart / PowerCycle while on
    _power_off(tx, node, now)
    _power_on(tx, node, now + timedelta(seconds=1))
    return Result("Host restarted" if rt is ResetType.FORCE_RESTART else "Host power cycled")


# BMC


def reset_bmc(tx: Tx, node: NodeState, now: datetime) -> Result:
    _require_bmc(node, now)
    m = node.manager
    tx.append_log(journal(now, "systemd", 1, "Reached target Reboot."))
    m.state = ManagerState.REBOOTING
    m.booted_at = now + timedelta(seconds=BMC_REBOOT_S)
    tx.append_log(LogEntry(log=LogName.EVENT, ts=now, message="BMC reset requested"))
    return Result(f"BMC rebooting, back in about {int(BMC_REBOOT_S)} seconds")


def clear_sel(tx: Tx, node: NodeState, now: datetime) -> Result:
    _require_bmc(node, now)
    n = tx.clear_log(LogName.SEL)
    _sel(
        tx,
        now,
        "Event Logging Disabled: Log area reset/cleared",
        sensor="SEL",
        sensor_type="Event Logging Disabled",
        direction="Asserted",
    )
    return Result(f"Cleared {n} SEL entries")


# hands-on hardware


class HwAction(StrEnum):
    RESEAT = "reseat"
    REPLACE = "replace"


def hw_targets(node: NodeState) -> dict[str, bool]:
    """Every part you can reseat/replace -> whether it's hot-swappable."""
    out: dict[str, bool] = {}
    for d in node.pcie.devices:
        if d.slot:
            out[d.slot] = False
    for d in node.system.dimms:
        out[d.slot] = False
    for f in node.chassis.fans:
        out[f.id] = f.hotswap
    for p in node.chassis.psus:
        out[p.id] = p.hotswap
    for bus in node.i2c.buses:
        for dev in bus.devices:
            if dev.fru and dev.fru != "SYSBOARD" and dev.fru not in out:
                out[dev.fru] = False
    return out


def hw(tx: Tx, node: NodeState, now: datetime, action: HwAction | str, target: str) -> Result:
    act = HwAction(action)
    targets = hw_targets(node)
    if target not in targets:
        raise ActionError(f"unknown part {target!r}. Parts: {', '.join(sorted(targets))}")
    if not targets[target] and node.system.power_state is PowerState.ON:
        # refuse, but remember the attempt
        return Result(
            f"Refused: {target} is not hot-swappable. Power the host off first.", unsafe=True
        )

    key = f"{act.value}:{target}"
    for f in node.active_faults():
        if key in f.fixed_by:
            f.resolved = True
            f.resolved_at = now

    if target.startswith("FAN"):
        _sel(
            tx,
            now,
            f"{target}: device inserted",
            sensor=target,
            sensor_type="Fan",
            direction="Asserted",
        )
    elif target.startswith("PSU"):
        _sel(
            tx,
            now,
            f"{target}: presence detected",
            sensor=target,
            sensor_type="Power Supply",
            direction="Asserted",
        )
    verb = "Reseated" if act is HwAction.RESEAT else "Replaced"
    return Result(f"{verb} {target}")
