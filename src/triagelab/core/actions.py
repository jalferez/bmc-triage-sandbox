"""Things that change the node: power, BMC reset, clearing logs, hands-on hardware work.

Redfish, ipmitool and the lab CLI all call these, so a power off looks the same
no matter where it came from.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from triagelab.core import bootlog, firmware, uefi
from triagelab.core.bootlog import journal
from triagelab.core.derive import BMC_REBOOT_S, FW_STOP_S, derive
from triagelab.core.models import (
    BootOption,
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


# firmware boot flow


def walk_boot_options(
    node: NodeState, order: list[int]
) -> tuple[str | None, int | None, list[int]]:
    """Try boot options in order like the boot manager would.

    Returns (fw_stop, entry, tried). fw_stop is None when an OS loader starts,
    "shell" for the UEFI shell, "noboot" when nothing worked.
    """
    fw = node.system.firmware
    tried: list[int] = []
    for num in order:
        opt = fw.option(num)
        if opt is None or not opt.active:
            continue
        if opt.kind == "pxe" and not fw.pxe_enabled:
            continue
        tried.append(num)
        if opt.kind in ("os", "usb") and loader_present(node, opt):
            return None, num, tried
        if opt.kind == "shell":
            return "shell", num, tried
        # pxe: no DHCP server in the sandbox; the tools stick has no boot loader on it
    return "noboot", None, tried


def loader_present(node: NodeState, opt: BootOption) -> bool:
    fs = uefi.FS_DEVICE.get(opt.device)
    path = opt.file or "\\EFI\\BOOT\\BOOTX64.EFI"  # removable media default
    return fs is not None and uefi.file_exists(node, fs, path)


def _plan_boot(node: NodeState) -> None:
    s = node.system
    fw = s.firmware
    s.os_delay_s = 0.0
    s.current_boot_device = s.boot_override if s.boot_override != "none" else "disk"
    override = s.boot_override
    if not s.boot_override_persistent:
        s.boot_override = "none"
    if override == "bios" or fw.setup_on_next_boot:
        fw.setup_on_next_boot = False
        s.fw_stop, s.boot_entry, s.boot_attempts = "setup", None, []
        return
    order = list(fw.boot_order)
    if fw.boot_next is not None:
        order = [fw.boot_next] + [n for n in order if n != fw.boot_next]
        fw.boot_next = None
    if override == "pxe":
        pxe = [o.num for o in fw.boot_options if o.kind == "pxe"]
        order = pxe + [n for n in order if n not in pxe]
    elif override == "disk":
        os_ = [o.num for o in fw.boot_options if o.kind == "os"]
        order = os_ + [n for n in order if n not in os_]
    s.fw_stop, s.boot_entry, s.boot_attempts = walk_boot_options(node, order)


def fw_enter(node: NodeState, now: datetime, where: str) -> None:
    """A key was pressed during POST: stop in Setup or the Boot Manager."""
    s = node.system
    s.fw_stop = where
    s.boot_entry = None
    s.boot_attempts = []
    s.os_delay_s = 0.0


def fw_boot(
    tx: Tx, node: NodeState, now: datetime, order: list[int]
) -> tuple[str | None, list[int]]:
    """Leave the firmware screens and boot the first option in `order` that works.

    Returns (fw_stop, tried): None means the OS loader started.
    """
    s = node.system
    stop, entry, tried = walk_boot_options(node, order)
    s.boot_attempts = tried
    if stop == "noboot":
        return stop, tried
    if stop is None:
        fw_start_os(tx, node, now, entry)
    else:
        s.boot_entry = entry
        s.fw_stop = stop
    return stop, tried


def fw_start_os(tx: Tx, node: NodeState, now: datetime, entry: int | None = None) -> None:
    """An OS loader was started from the firmware (boot option, or run from the shell)."""
    s = node.system
    assert s.power_on_at is not None
    s.fw_stop = None
    s.boot_entry = entry
    s.os_delay_s = max(0.0, (now - s.power_on_at).total_seconds() - FW_STOP_S)
    what = f"Boot{entry:04X}" if entry is not None else "a loader started from the UEFI shell"
    tx.append_log(journal(now, "sbx-powerctl", 330, f"host left firmware, booting {what}"))


def crash_reset(tx: Tx, node: NodeState, now: datetime, cause: str) -> None:
    """The OS died and the BMC watchdog hard reset the host. No clean power off."""
    _host_off(node)
    node.system.last_restart_cause = cause
    _power_on(tx, node, now + timedelta(seconds=1))


def leak_power_off(tx: Tx, node: NodeState, now: datetime, wet: list[str]) -> None:
    _power_off(tx, node, now, f"power off by leak response ({', '.join(wet)})", Severity.CRITICAL)


def _apply_gpu_remaps(node: NodeState, now: datetime, gpu_id: str | None = None) -> list[str]:
    """A GPU comes out of reset: pending HBM row remaps get applied. Returns the GPUs fixed."""
    from triagelab.core.derive import ue_at

    fixed = []
    for f in node.active_faults("hbm_row_remap"):
        if (gpu_id and f.target != gpu_id) or now < ue_at(f):
            continue
        f.resolved, f.resolved_at = True, now
        node.system.gpu(f.target).remapped_ue += 1
        fixed.append(f.target)
    return fixed


def _power_on(tx: Tx, node: NodeState, now: datetime) -> None:
    s = node.system
    firmware.apply_staged(tx, node, now)  # BIOS/NIC/SSD/GPU images go live on a reset
    _apply_gpu_remaps(node, now)  # the GPUs get reset along with everything else
    for g in s.gpus:
        g.reset_at = None
    _plan_boot(node)
    s.power_state = PowerState.ON
    s.power_on_at = now
    s.host_boot_at = None
    s.boot_progress = BootProgress.NONE
    node.sim.stall_logged = False
    node.sim.aer_logged = {}
    node.sim.throttle_events = {}
    for e in bootlog.host_power_on_entries(now):
        tx.append_log(e)


def _host_off(node: NodeState) -> None:
    s = node.system
    s.post_notice = None  # it was for the boot that just ended
    s.power_state = PowerState.OFF
    s.power_on_at = None
    s.host_boot_at = None
    s.fw_stop = None
    s.os_delay_s = 0.0
    s.boot_progress = BootProgress.NONE
    s.post_code = 0x00


def _power_off(
    tx: Tx, node: NodeState, now: datetime, why: str = "power off", sev: Severity = Severity.OK
) -> None:
    _host_off(node)
    tx.audit(now, "power", why)  # downtime, for grading
    _sel(
        tx,
        now,
        f"Power Unit: {why}",
        sev,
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

    if rt in (ResetType.ON, ResetType.POWER_CYCLE, ResetType.FORCE_RESTART):
        v = derive(node, now)
        if v.leak_wet and node.chassis.cooling.leak_response == "power-off":
            raise ActionError(
                f"power on blocked by the leak response, still wet: {', '.join(v.leak_wet)}"
            )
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


# facility power

AC_FAR_FUTURE = timedelta(days=3650)  # BMC stays dark until AC comes back


def ac_lost(tx: Tx, node: NodeState, now: datetime) -> None:
    """Both feeds gone: host and BMC lose all power, standby included."""
    s = node.system
    node.sim.ac_was_on = s.power_state is PowerState.ON
    if s.power_state is PowerState.ON:
        _host_off(node)
    node.manager.state = ManagerState.UNAVAILABLE
    node.manager.booted_at = now + AC_FAR_FUTURE


def ac_restored(tx: Tx, node: NodeState, now: datetime) -> None:
    """Power back. The BMC boots, logs the loss, and the restore policy decides the host."""
    m, s = node.manager, node.system
    m.state = ManagerState.REBOOTING
    m.booted_at = now + timedelta(seconds=BMC_REBOOT_S)
    _sel(
        tx,
        m.booted_at,
        "Power Unit: AC lost",
        Severity.CRITICAL,
        sensor="Host Power",
        sensor_type="Power Unit",
        direction="Asserted",
        data={"event": "ac_lost"},
    )
    if node.active_faults("cmos_battery"):
        # no battery to keep NVRAM and the clock alive while the board was dark
        firmware.load_setup_defaults(node)
        s.post_notice = "CMOS checksum error - Defaults loaded"
        s.rtc_lost = True
    policy = s.restore_policy
    if policy == "always-on" or (policy == "previous" and node.sim.ac_was_on):
        s.last_restart_cause = "power-up via power restore policy"
        _power_on(tx, node, m.booted_at + timedelta(seconds=2))


def ac_cycle(tx: Tx, node: NodeState, now: datetime) -> Result:
    """Pull both power cords, wait a minute, plug them back in. Everything goes dark,
    BMC included, and the board retrains memory from scratch on the next boot."""
    from triagelab.core.faults import AC_CYCLE_FIX

    was_on = node.system.power_state is PowerState.ON
    tx.audit(now, "hw", AC_CYCLE_FIX)
    if was_on:
        tx.audit(now, "power", "AC power cycle")  # downtime, for grading
    for f in node.active_faults():
        if AC_CYCLE_FIX in f.fixed_by:
            f.resolved = True
            f.resolved_at = now
    ac_lost(tx, node, now)
    ac_restored(tx, node, now + timedelta(seconds=60))
    back = 60 + BMC_REBOOT_S
    return Result(
        "Pulled both power cords, waited a minute, plugged them back in. "
        f"The BMC is booting (about {back:.0f} s), then the host follows the power restore "
        "policy. lab power on once the BMC is up."
    )


# BMC


def reset_bmc(tx: Tx, node: NodeState, now: datetime, force: bool = False) -> Result:
    if not force:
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


# GPUs


def gpu_reset(tx: Tx, node: NodeState, now: datetime, gpu_id: str) -> Result:
    """Reset one GPU from the host (sbxgpu reset). The host and the other GPUs keep running."""
    from triagelab.core.faults import GPU_RESET

    v = derive(node, now)
    if not v.host_up:
        raise ActionError("the host OS isn't running, nothing to reset the GPU from")
    gv = v.gpus.get(gpu_id)
    if gv is None:
        raise ActionError(f"no GPU {gpu_id!r}")
    if gv.lost:
        raise ActionError(
            f"{gpu_id} ({gv.bdf[5:]}) isn't answering on PCIe, a GPU reset can't reach it. "
            "Reboot the host, or power off and reseat it."
        )
    key = f"{GPU_RESET}:{gpu_id}"
    tx.audit(now, "hw", key)
    fixed = _apply_gpu_remaps(node, now, gpu_id)
    node.system.gpu(gpu_id).reset_at = now  # volatile counters start over
    drv = f"sbxgpu {gv.bdf}"
    lines = [(f"{drv}: {gpu_id}: reset requested", "info")]
    if fixed:
        lines.append((f"{drv}: {gpu_id}: HBM row remap applied (1 row), back in service", "info"))
    elif gv.remap_failed:
        lines.append(
            (
                f"{drv}: {gpu_id}: HBM row remap failed, no spare rows in stack {gv.stack}",
                "err",
            )
        )
    else:
        lines.append((f"{drv}: {gpu_id}: reset complete", "info"))
    for msg, level in lines:
        sev = Severity.CRITICAL if level == "err" else Severity.OK
        tx.append_log(
            LogEntry(log=LogName.DMESG, ts=now, message=msg, severity=sev, data={"level": level})
        )
    if fixed:
        return Result(f"{gpu_id} reset. Pending row remap applied.")
    if gv.remap_failed:
        return Result(f"{gpu_id} reset. Row remapping failed: no spare rows left.")
    return Result(f"{gpu_id} reset.")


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
    for c in node.system.cpus:
        out[f"{c.id}_MODULE"] = False
    for part in node.chassis.cooling.parts:
        out[part.id] = part.hotswap
    for p in node.chassis.psus:
        out[p.id] = p.hotswap
    for bus in node.i2c.buses:
        for dev in bus.devices:
            if dev.fru and dev.fru != "SYSBOARD" and dev.fru not in out:
                out[dev.fru] = False
    out[CMOS_BATTERY] = False
    return out


CMOS_BATTERY = "CMOS_BATTERY"


def hw_describe(node: NodeState) -> dict[str, str]:
    """Part -> what it is and what's on it, for `lab hw parts`."""
    out: dict[str, list[str]] = {}
    gpus = {g.slot: g for g in node.system.gpus}
    for d in node.pcie.devices:
        if d.slot and d.kind == "endpoint":
            # 0000:3b:00.1 -> 3b:00, so both ports of a card read as one
            text = f"{d.name} (PCIe {d.bdf[5:-2]})"
            if d.slot in gpus:
                text += f", {gpus[d.slot].hbm_gb} GB HBM3 on the package"
            out.setdefault(d.slot, []).append(text)
    for c in node.system.cpus:
        mem = [m for m in node.system.memory if m.loc.startswith(f"{c.id}_")]
        gb = sum(m.size_gb for m in mem)
        locs = f"{mem[0].loc}-{mem[-1].loc[-1]}" if mem else "none"
        out[f"{c.id}_MODULE"] = [
            f"{c.id} and its soldered LPDDR5X ({locs}, {gb} GB), replaced as one part"
        ]
    for part in node.chassis.cooling.parts:
        out.setdefault(part.id, []).append(part.name)
    for p in node.chassis.psus:
        out.setdefault(p.id, []).append(f"{p.name}, {p.capacity_w} W")
    for bus in node.i2c.buses:
        for dev in bus.devices:
            if dev.fru and dev.fru != "SYSBOARD":
                role = dev.role.replace("_", " ")
                if dev.role.startswith("fru"):
                    role = "FRU EEPROM"
                elif dev.role.startswith("psu"):
                    role = "PMBus"
                out.setdefault(dev.fru, []).append(f"{role} chip (i2c {bus.id}:{dev.addr:#04x})")
    out[CMOS_BATTERY] = ["CR2032 coin cell: keeps BIOS settings and the clock (VBAT sensor)"]
    # a dual port card shows up as two functions, list it once
    return {k: ", ".join(dict.fromkeys(v)) for k, v in out.items()}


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

    return do_hw(tx, node, now, act, target)


def do_hw(tx: Tx, node: NodeState, now: datetime, act: HwAction, target: str) -> Result:
    """The part swap itself, no safety checks (scenario history uses this too)."""
    key = f"{act.value}:{target}"
    tx.audit(now, "hw", key)  # what was actually touched, for grading
    for f in node.active_faults():
        if key in f.fixed_by:
            f.resolved = True
            f.resolved_at = now

    if target.startswith("PSU"):
        _sel(
            tx,
            now,
            f"{target}: presence detected",
            sensor=target,
            sensor_type="Power Supply",
            direction="Asserted",
        )
    if target == CMOS_BATTERY and act is HwAction.REPLACE:
        node.system.rtc_lost = False  # tech sets the clock while they're in there
    gpu = next((g for g in node.system.gpus if g.slot == target), None)
    if gpu is not None and act is HwAction.REPLACE:
        # a new module: new serial, clean HBM history
        n = int(gpu.serial[-3:]) + 100
        gpu.serial = f"{gpu.serial[:-3]}{n % 1000:03d}"
        gpu.remapped_ce = gpu.remapped_ue = gpu.ce_total = gpu.ue_total = 0
        gpu.reset_at = None
    verb = "Reseated" if act is HwAction.RESEAT else "Replaced"
    return Result(f"{verb} {target}")
