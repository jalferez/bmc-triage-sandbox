"""Move the node forward in time.

Nothing runs in the background. Every command calls tick(), which replays the
time since the last tick in small steps and writes whatever log entries a
real BMC/kernel would have written along the way (threshold events, boot
messages, AER errors, throttling).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from triagelab.core import bootlog, firmware, hwerrors
from triagelab.core.bootlog import journal
from triagelab.core.derive import HBM_FAULTS, OS_BOOT_OFFSET_S, View, derive, hbm_row, ue_at
from triagelab.core.i2cmap import (
    GPU_ST_LINK_DOWN,
    GPU_ST_REMAP_FAILED,
    GPU_ST_REMAP_PENDING,
    GPU_ST_RESET_NEEDED,
    GPU_ST_SLOWDOWN,
)
from triagelab.core.models import (
    BootProgress,
    LogEntry,
    LogName,
    ManagerState,
    NodeState,
    SensorKind,
    Severity,
)
from triagelab.core.store import Tx

STEP_S = 5.0
GPU_CLOCKS = (1980, 1155)
MAX_STEPS = 720

_STATUS_TEXT = {
    "nc_high": ("Upper Non-critical going high", Severity.WARNING),
    "c_high": ("Upper Critical going high", Severity.CRITICAL),
    "nr_high": ("Upper Non-recoverable going high", Severity.CRITICAL),
    "nc_low": ("Lower Non-critical going low", Severity.WARNING),
    "c_low": ("Lower Critical going low", Severity.CRITICAL),
    "nr_low": ("Lower Non-recoverable going low", Severity.CRITICAL),
}
_LIMIT_NAME = {"nc": "warning", "c": "critical", "nr": "non-recoverable"}
_SENSOR_TYPE = {
    SensorKind.TEMPERATURE: "Temperature",
    SensorKind.VOLTAGE: "Voltage",
    SensorKind.POWER: "Power Supply",
    SensorKind.CURRENT: "Current",
    SensorKind.FLOW: "Cooling Device",
    SensorKind.PRESSURE: "Cooling Device",
}


def _steps(start: datetime, end: datetime) -> list[datetime]:
    total = (end - start).total_seconds()
    if total <= 0:
        return [end]
    step = max(STEP_S, total / MAX_STEPS)
    out, t = [], start + timedelta(seconds=step)
    while t < end:
        out.append(t)
        t += timedelta(seconds=step)
    out.append(end)
    return out


def _sel(tx: Tx, ts: datetime, msg: str, sev: Severity, **kw) -> None:
    tx.append_log(LogEntry(log=LogName.SEL, ts=ts, message=msg, severity=sev, **kw))


def _dmesg(tx: Tx, ts: datetime, msg: str, level: str = "info") -> None:
    sev = {
        "warn": Severity.WARNING,
        "err": Severity.CRITICAL,
        "crit": Severity.CRITICAL,
        "alert": Severity.CRITICAL,
        "emerg": Severity.CRITICAL,
    }.get(level, Severity.OK)
    tx.append_log(
        LogEntry(log=LogName.DMESG, ts=ts, message=msg, severity=sev, data={"level": level})
    )


_HIGH = ("ok", "nc_high", "c_high", "nr_high")
_LOW = ("ok", "nc_low", "c_low", "nr_low")
_LIMIT_FIELD = {
    "nc_high": "upper_nc",
    "c_high": "upper_c",
    "nr_high": "upper_nr",
    "nc_low": "lower_nc",
    "c_low": "lower_c",
    "nr_low": "lower_nr",
}


def _hysteresis(sensor, old: str, new: str, value: float | None) -> bool:
    """True when a reading only just dropped back under a threshold: keep the old state.

    Like a real BMC, a threshold deasserts only once the reading has moved back by a
    margin, so a reading sitting right on the line doesn't flood the SEL.
    """
    if value is None:
        return False
    for side in (_HIGH, _LOW):
        if old in side and new in side and side.index(new) < side.index(old):
            limit = getattr(sensor.thresholds, _LIMIT_FIELD[old])
            margin = 1.0 if sensor.kind is SensorKind.TEMPERATURE else abs(limit) * 0.01
            if side is _HIGH:
                return value > limit - margin
            return value < limit + margin
    return False


def _sensor_events(tx: Tx, node: NodeState, view: View) -> None:
    for sid, r in view.readings.items():
        old = node.sim.sensor_status.get(sid, "ok")
        new = r.status
        if new != old and _hysteresis(node.sensor(sid), old, new, r.value):
            continue
        node.sim.sensor_status[sid] = new
        if old == new or "ns" in (old, new):
            continue  # not scanning (host off / BMC rebooting) isn't an event
        sensor = node.sensor(sid)
        stype = _SENSOR_TYPE[sensor.kind]
        common = {"sensor": sensor.name, "sensor_type": stype, "data": {"sensor_id": sid}}
        if old in _STATUS_TEXT:
            text, _ = _STATUS_TEXT[old]
            _sel(
                tx,
                view.now,
                f"{sensor.name}: {text}",
                Severity.OK,
                direction="Deasserted",
                **common,
            )
        elif old == "fail":
            _sel(
                tx,
                view.now,
                f"{sensor.name}: reading available",
                Severity.OK,
                direction="Deasserted",
                **common,
            )
        if sensor.kind is SensorKind.FLOW and new in _STATUS_TEXT:
            tx.append_log(
                journal(
                    view.now,
                    "sbx-coold",
                    398,
                    f"coolant flow {r.value:g} L/min is below the "
                    f"{_LIMIT_NAME[new.split('_')[0]]} limit",
                    Severity.CRITICAL if new != "nc_low" else Severity.WARNING,
                )
            )
        if new in _STATUS_TEXT:
            text, sev = _STATUS_TEXT[new]
            reading = f"reading {r.value:g} {sensor.unit}"
            _sel(
                tx,
                view.now,
                f"{sensor.name}: {text} ({reading})",
                sev,
                direction="Asserted",
                **common,
            )
        elif new == "fail":
            _sel(
                tx,
                view.now,
                f"{sensor.name}: reading unavailable",
                Severity.CRITICAL,
                direction="Asserted",
                **common,
            )


def _boot_events(tx: Tx, node: NodeState, view: View) -> None:
    s = node.system
    old, new = s.boot_progress, view.boot_progress
    s.post_code = view.post_code
    if view.post_stalled and not node.sim.stall_logged:
        node.sim.stall_logged = True
        for f in node.active_faults("mem_training_failure"):
            _sel(
                tx,
                view.now,
                f"Memory: {f.target} training failure, channel disabled",
                Severity.CRITICAL,
                sensor=f.target,
                sensor_type="Memory",
                direction="Asserted",
                data={"post_code": view.post_code},
            )
        _sel(
            tx,
            view.now,
            f"System Firmware Progress: POST error, code {view.post_code:#04x}",
            Severity.CRITICAL,
            sensor="POST Status",
            sensor_type="System Firmware Progress",
            direction="Asserted",
        )
    if old == new:
        return
    s.boot_progress = new
    if new is BootProgress.OS_BOOT_STARTED or (
        new is BootProgress.OS_RUNNING and s.host_boot_at is None
    ):
        assert s.power_on_at is not None
        s.host_boot_at = s.power_on_at + timedelta(seconds=OS_BOOT_OFFSET_S + s.os_delay_s)
        tx.clear_log(LogName.DMESG)  # fresh kernel, fresh ring buffer
        boot_view = derive(node, max(view.now, s.host_boot_at))
        for e in bootlog.os_boot_dmesg(boot_view.node, s.host_boot_at):
            tx.append_log(e)
        # firmware kept the record of the crash, the new kernel prints it early on
        for slot in node.sim.bert_pending:
            for level, msg in hwerrors.bert_lines(slot):
                _dmesg(tx, s.host_boot_at + timedelta(seconds=1.31), msg, level)
        node.sim.bert_pending = []
        for fid in node.sim.pcie_bert:
            f = next((x for x in node.faults if x.id == fid), None)
            if f is None:
                continue
            port, dev = _fatal_devices(node, f)
            who = port if _fatal_link(f) else dev
            lines = hwerrors.pcie_bert_lines(
                who.bdf, (who.vendor_id, who.device_id), who.class_code, f.target, _fatal_link(f)
            )
            for level, msg in lines:
                _dmesg(tx, s.host_boot_at + timedelta(seconds=1.33), msg, level)
        node.sim.pcie_bert = []
        node.sim.aer_logged = {}
        node.sim.throttle_events = {}
    if new is BootProgress.OS_RUNNING:
        _sel(
            tx,
            view.now,
            "OS Boot: boot completed",
            Severity.OK,
            sensor="OS Boot",
            sensor_type="OS Boot",
            direction="Asserted",
        )


def _aer_events(tx: Tx, node: NodeState, view: View) -> None:
    if not view.host_up:
        return
    for dev in view.node.pcie.devices:
        logged = node.sim.aer_logged.get(dev.bdf, 0)
        if dev.aer.correctable <= logged:
            continue
        node.sim.aer_logged[dev.bdf] = dev.aer.correctable
        port = dev.parent or dev.bdf
        _dmesg(
            tx,
            view.now,
            f"pcieport {port}: AER: Corrected error message received from {dev.bdf}",
            "warn",
        )
        _dmesg(
            tx,
            view.now,
            f"{dev.driver or 'pci'} {dev.bdf}: PCIe Bus Error: severity=Corrected, "
            "type=Physical Layer, (Receiver ID)",
            "warn",
        )
        _dmesg(
            tx,
            view.now,
            f"{dev.driver or 'pci'} {dev.bdf}:   device [{dev.vendor_id:04x}:{dev.device_id:04x}] "
            "error status/mask=00000001/0000e000",
            "warn",
        )
        _dmesg(tx, view.now, f"{dev.driver or 'pci'} {dev.bdf}:    [ 0] RxErr", "warn")


def _throttle_events(tx: Tx, node: NodeState, view: View) -> None:
    sim = node.sim
    if not view.host_up:
        return
    due = sim.last_throttle_log is None or (view.now - sim.last_throttle_log).total_seconds() >= 60
    for cpu in view.node.system.cpus:
        count = sim.throttle_events.get(cpu.id, 0)
        if cpu.id in view.throttling:
            if count == 0 or due:
                sim.throttle_events[cpu.id] = count + 1
                sim.last_throttle_log = view.now
                n = cpu.id.removeprefix("CPU")
                _dmesg(
                    tx,
                    view.now,
                    f"CPU{n}: Package temperature above threshold, cpu clock throttled "
                    f"(total events = {count + 1})",
                    "warn",
                )
        elif count > 0:
            sim.throttle_events[cpu.id] = 0
            n = cpu.id.removeprefix("CPU")
            _dmesg(tx, view.now, f"CPU{n}: Package temperature/speed normal")


def _journal_events(tx: Tx, node: NodeState, view: View) -> None:
    # what the BMC daemons complain about in their own journal
    sim = node.sim
    for sid, r in view.readings.items():
        sensor = node.sensor(sid)
        if r.status == "fail" and sensor.source:
            last = sim.sensor_err_logged.get(sid)
            if last is None or (view.now - last).total_seconds() >= 120:
                sim.sensor_err_logged[sid] = view.now
                src = sensor.source
                tx.append_log(
                    bootlog.kernel(
                        view.now,
                        f"{bootlog.i2c_name(node, src.bus, src.addr)}: i2c read of reg "
                        f"{src.reg:#04x} failed: no ACK from device (-6)",
                        "err",
                    )
                )
                tx.append_log(
                    journal(
                        view.now,
                        "sbx-sensord",
                        412,
                        f"{sensor.name}: read failed on i2c-{src.bus} addr {src.addr:#04x} reg "
                        f"{src.reg:#04x}: No such device or address (-6)",
                        Severity.CRITICAL,
                    )
                )
        elif sid in sim.sensor_err_logged and r.status != "fail":
            del sim.sensor_err_logged[sid]
            tx.append_log(journal(view.now, "sbx-sensord", 412, f"{sensor.name}: reading restored"))
    if view.failsafe and not sim.failsafe_logged:
        sim.failsafe_logged = True
        if (5, 0x3A) in view.dead_i2c:
            why = "coolant loop monitor not responding"
        elif any(r.status == "fail" for r in view.readings.values()):
            why = "temperature input missing"
        else:
            why = "coolant flow critical"
        tx.append_log(
            journal(
                view.now,
                "sbx-coold",
                398,
                f"{why}, entering failsafe: CPU power capped to 70%",
                Severity.WARNING,
            )
        )
    elif not view.failsafe and sim.failsafe_logged:
        sim.failsafe_logged = False
        tx.append_log(
            journal(view.now, "sbx-coold", 398, "leaving failsafe, CPU power cap removed")
        )


_LEAK_SEL = {
    "wet": ("Leak detected", Severity.CRITICAL),
    "open": ("Sensor failure (cable open)", Severity.WARNING),
    "fail": ("Leak detection unavailable", Severity.CRITICAL),
}


def _leak_events(tx: Tx, node: NodeState, view: View) -> None:
    sim = node.sim
    for name, new in view.leaks.items():
        old = sim.leak_state.get(name, "dry")
        if new == "ns" or old == new:
            continue
        sim.leak_state[name] = new
        common = {"sensor": name, "sensor_type": "Cooling Device", "data": {"leak": new}}
        if old in _LEAK_SEL:
            text = "Leak cleared" if old == "wet" else "Sensor OK"
            _sel(tx, view.now, f"{name}: {text}", Severity.OK, direction="Deasserted", **common)
        if new in _LEAK_SEL:
            text, sev = _LEAK_SEL[new]
            _sel(tx, view.now, f"{name}: {text}", sev, direction="Asserted", **common)
            ch = next(ls.channel for ls in node.chassis.cooling.leak_sensors if ls.name == name)
            leak = next(
                (d for b in node.i2c.buses for d in b.devices if d.model == "SBX-LEAK6"), None
            )
            if leak is not None:
                name_k = bootlog.i2c_name(node, 5, leak.addr)
                what = {"wet": "wet", "open": "cable open", "fail": "no reading"}[new]
                tx.append_log(
                    bootlog.kernel(view.now, f"{name_k}: alert on channel {ch}: {what}", "warn")
                )
            tx.append_log(
                journal(view.now, "sbx-leakd", 405, f"channel {ch} ({name}): {text.lower()}", sev)
            )
        elif old == "wet":
            tx.append_log(journal(view.now, "sbx-leakd", 405, f"{name}: dry"))

    # leak response: if a sensor stays wet with the host on, the BMC cuts host power
    wet = view.leak_wet
    host_on = node.system.power_state.value == "On"
    if not (wet and host_on and node.chassis.cooling.leak_response == "power-off"):
        sim.leak_since = None
        return
    if sim.leak_since is None:
        sim.leak_since = view.now
        tx.append_log(
            journal(
                view.now,
                "sbx-leakd",
                405,
                f"leak on {', '.join(wet)}, host power off in "
                f"{node.chassis.cooling.leak_delay_s:g}s unless it clears",
                Severity.CRITICAL,
            )
        )
        return
    if (view.now - sim.leak_since).total_seconds() < node.chassis.cooling.leak_delay_s:
        return
    from triagelab.core import actions  # actions imports derive, keep this local

    sim.leak_since = None
    node.system.last_restart_cause = "power off: leak detected"
    tx.append_log(
        journal(
            view.now,
            "sbx-leakd",
            405,
            "leak still present, forcing host power off",
            Severity.CRITICAL,
        )
    )
    actions.leak_power_off(tx, node, view.now, wet)


# PSU input

# PMBus STATUS_WORD with no input: INPUT (bit 13), POWER_GOOD# (11), OFF (6), VIN_UV (3)
PSU_NO_INPUT_STATUS = 0x2848


def _psu_events(tx: Tx, node: NodeState, view: View) -> None:
    sim = node.sim
    for psu in view.node.chassis.psus:
        old = sim.psu_ac.get(psu.id, True)
        if old == psu.ac_present:
            continue
        sim.psu_ac[psu.id] = psu.ac_present
        status = {"sensor": f"{psu.id} Status", "sensor_type": "Power Supply"}
        redund = {"sensor": "PSU Redundancy", "sensor_type": "Power Supply"}
        if not psu.ac_present:
            _sel(
                tx,
                view.now,
                "Power Supply AC lost",
                Severity.CRITICAL,
                direction="Asserted",
                **status,
            )
            _sel(tx, view.now, "Redundancy Lost", Severity.CRITICAL, direction="Asserted", **redund)
            tx.append_log(
                bootlog.kernel(
                    view.now,
                    f"{_psu_kname(node, psu.id)}: PMBus alert: STATUS_WORD "
                    f"{PSU_NO_INPUT_STATUS:#06x} (input fault, output off)",
                    "err",
                )
            )
            tx.append_log(
                journal(
                    view.now,
                    "sbx-sensord",
                    412,
                    f"{psu.id}: STATUS_WORD={PSU_NO_INPUT_STATUS:#06x} STATUS_INPUT=0x10 "
                    "(VIN_UV_FAULT): input lost, output off",
                    Severity.CRITICAL,
                )
            )
            tx.append_log(
                journal(
                    view.now,
                    "sbx-powerctl",
                    330,
                    "power redundancy lost: running on one PSU, no headroom for another failure",
                    Severity.WARNING,
                )
            )
        else:
            _sel(
                tx, view.now, "Power Supply AC lost", Severity.OK, direction="Deasserted", **status
            )
            _sel(tx, view.now, "Fully Redundant", Severity.OK, direction="Asserted", **redund)
            tx.append_log(
                journal(
                    view.now, "sbx-sensord", 412, f"{psu.id}: input restored, STATUS_WORD=0x0000"
                )
            )


# memory errors

MCE_EVERY_S = 300  # the kernel rate limits its "events logged" notice
CE_SEL_LIMIT = 10  # then the BIOS stops logging and says so, once per boot


def _ecc_events(tx: Tx, node: NodeState, view: View) -> None:
    from triagelab.core import actions  # actions imports derive, keep this local

    sim = node.sim
    s = node.system
    if not view.host_up:
        return
    if sim.ecc_boot != s.host_boot_at:  # new boot, counters start over
        sim.ecc_boot = s.host_boot_at
        sim.ecc_logged = {}
        sim.ecc_sel = {}
    for f in node.active_faults("mem_ecc_errors"):
        slot = f.target
        esc = float(f.params.get("escalate_after_s") or 0)
        if esc and f.id not in sim.ue_done and view.now >= f.injected_at + timedelta(seconds=esc):
            _uncorrectable(tx, node, view, slot)
            sim.ue_done = [*sim.ue_done, f.id]
            actions.crash_reset(tx, node, view.now, "watchdog expiration")
            return
        count = view.ecc.get(slot, 0)
        new = count - sim.ecc_logged.get(f.id, 0)
        if new <= 0:
            continue
        sim.ecc_logged[f.id] = count
        _dmesg(tx, view.now, hwerrors.ce_line(slot, new, count), "warn")
        if sim.ecc_mce_at is None or (view.now - sim.ecc_mce_at).total_seconds() >= MCE_EVERY_S:
            sim.ecc_mce_at = view.now
            _dmesg(tx, view.now, hwerrors.MCE_LOGGED, "warn")
        n_sel = sim.ecc_sel.get(f.id, 0)
        mem = {"sensor": slot, "sensor_type": "Memory"}
        if n_sel < CE_SEL_LIMIT:
            _sel(tx, view.now, "Correctable ECC", Severity.WARNING, direction="Asserted", **mem)
        elif n_sel == CE_SEL_LIMIT:
            _sel(
                tx,
                view.now,
                "Correctable ECC logging limit reached",
                Severity.WARNING,
                direction="Asserted",
                **mem,
            )
        sim.ecc_sel[f.id] = n_sel + 1


def _uncorrectable(tx: Tx, node: NodeState, view: View, slot: str) -> None:
    t = view.now
    for level, msg in hwerrors.panic_lines(slot, int(t.timestamp())):
        _dmesg(tx, t, msg, level)
    _sel(
        tx,
        t,
        "Uncorrectable ECC",
        Severity.CRITICAL,
        direction="Asserted",
        sensor=slot,
        sensor_type="Memory",
    )
    _sel(
        tx,
        t + timedelta(seconds=1),
        "Run-time critical stop",
        Severity.CRITICAL,
        direction="Asserted",
        sensor="OS Status",
        sensor_type="OS Critical Stop",
    )
    _sel(
        tx,
        t + timedelta(seconds=1),
        "Hard reset",
        Severity.CRITICAL,
        direction="Asserted",
        sensor="OS Watchdog",
        sensor_type="Watchdog 2",
    )
    tx.append_log(
        journal(
            t + timedelta(seconds=1),
            "sbx-powerctl",
            330,
            "host watchdog expired, no heartbeat from the OS: hard resetting the host",
            Severity.CRITICAL,
        )
    )
    node.sim.bert_pending = [*node.sim.bert_pending, slot]


# NVMe


def _nvme_events(tx: Tx, node: NodeState, view: View) -> None:
    sim = node.sim
    s = node.system
    if not view.nvme_dropped or sim.nvme_dropped_boot == s.host_boot_at:
        return
    sim.nvme_dropped_boot = s.host_boot_at
    for f in node.active_faults("nvme_drop"):
        if f.target not in view.nvme_dropped:
            continue
        dev = next(d for d in node.pcie.devices if d.slot == f.target and d.kind == "endpoint")
        assert s.host_boot_at is not None
        done = max(f.injected_at, s.host_boot_at) + timedelta(
            seconds=float(f.params["drop_after_s"])
        )
        for off, level, msg in hwerrors.nvme_drop_lines(dev.bdf, seed=s.host_boot_at):
            _dmesg(tx, done + timedelta(seconds=off), msg, level)


# PSU faults other than AC: failing output stage, firmware update


def _psu_state_events(tx: Tx, node: NodeState, view: View) -> None:
    sim = node.sim
    for psu in node.chassis.psus:
        pid = psu.id
        if pid in view.psu_failed:
            new = "failed"
        elif pid in view.psu_updating:
            new = "updating"
        elif pid in view.psu_warn:
            new = "warn"
        else:
            new = "ok"
        old = sim.psu_fail.get(pid, "ok")
        if old == new:
            continue
        sim.psu_fail = {**sim.psu_fail, pid: new}
        status = {"sensor": f"{pid} Status", "sensor_type": "Power Supply"}
        redund = {"sensor": "PSU Redundancy", "sensor_type": "Power Supply"}
        t = view.now
        if old == "warn" and new == "ok":
            _sel(tx, t, "Predictive failure", Severity.OK, direction="Deasserted", **status)
        if old in ("failed", "updating"):
            if old == "failed":
                _sel(tx, t, "Failure detected", Severity.OK, direction="Deasserted", **status)
            _sel(tx, t, "Fully Redundant", Severity.OK, direction="Asserted", **redund)
            tx.append_log(journal(t, "sbx-sensord", 412, f"{pid}: output on, STATUS_WORD=0x0000"))
        if new == "warn":
            _sel(tx, t, "Predictive failure", Severity.WARNING, direction="Asserted", **status)
            tx.append_log(
                bootlog.kernel(
                    t,
                    f"{_psu_kname(node, pid)}: PMBus alert: STATUS_WORD 0x8000, STATUS_VOUT 0x20 "
                    "(output undervoltage warning)",
                    "warn",
                )
            )
            tx.append_log(
                journal(
                    t,
                    "sbx-sensord",
                    412,
                    f"{pid}: STATUS_WORD=0x8000 STATUS_VOUT=0x20 (VOUT_UV_WARNING), "
                    "output still on",
                    Severity.WARNING,
                )
            )
        elif new == "failed":
            _sel(tx, t, "Failure detected", Severity.CRITICAL, direction="Asserted", **status)
            _sel(tx, t, "Redundancy Lost", Severity.CRITICAL, direction="Asserted", **redund)
            tx.append_log(
                bootlog.kernel(
                    t,
                    f"{_psu_kname(node, pid)}: PMBus alert: STATUS_WORD 0x8840, STATUS_VOUT 0x10 "
                    "(output undervoltage fault, output off)",
                    "err",
                )
            )
            tx.append_log(
                journal(
                    t,
                    "sbx-sensord",
                    412,
                    f"{pid}: STATUS_WORD=0x8840 STATUS_VOUT=0x10 (VOUT_UV_FAULT): "
                    "output undervoltage, output shut down",
                    Severity.CRITICAL,
                )
            )
            tx.append_log(
                journal(
                    t,
                    "sbx-powerctl",
                    330,
                    "power redundancy lost: running on one PSU, no headroom for another failure",
                    Severity.WARNING,
                )
            )
        elif new == "updating":
            _sel(tx, t, "Redundancy Lost", Severity.WARNING, direction="Asserted", **redund)
            tx.append_log(journal(t, "sbx-powerctl", 330, f"{pid} output off for firmware update"))


# fatal PCIe errors


def _fatal_link(f) -> bool:
    return f.params.get("part") == "RISER1"


def _fatal_devices(node: NodeState, f):
    dev = next(d for d in node.pcie.devices if d.slot == f.target and d.kind == "endpoint")
    port = next(d for d in node.pcie.devices if d.bdf == dev.parent)
    return port, dev


def _pcie_fatal_events(tx: Tx, node: NodeState, view: View) -> None:
    from triagelab.core import actions  # actions imports derive, keep this local

    sim, s = node.sim, node.system
    if not view.host_up or s.host_boot_at is None:
        return
    for f in node.active_faults("pcie_fatal"):
        if sim.fatal_boot.get(f.id) == s.host_boot_at:
            continue
        when = max(f.injected_at, s.host_boot_at) + timedelta(
            seconds=float(f.params["crash_after_s"])
        )
        if view.now < when:
            continue
        port, dev = _fatal_devices(node, f)
        link = _fatal_link(f)
        driver = dev.driver or "pci"
        for i, (level, msg) in enumerate(
            hwerrors.pcie_warning_lines(port.bdf, dev.bdf, driver, link)
        ):
            _dmesg(tx, when - timedelta(seconds=75 - i * 0.001), msg, level)
        for level, msg in hwerrors.pcie_fatal_lines(
            port.bdf,
            dev.bdf,
            driver,
            (dev.vendor_id, dev.device_id),
            (port.vendor_id, port.device_id),
            link,
        ):
            _dmesg(tx, when, msg, level)
        who = port if link else dev
        bus, rest = who.bdf[5:].split(":")
        devfn = rest.split(".")
        _sel(
            tx,
            when,
            f"Bus Fatal Error (bus {bus} dev {devfn[0]} fn {devfn[1]})",
            Severity.CRITICAL,
            direction="Asserted",
            sensor="PCIe Bus",
            sensor_type="Critical Interrupt",
            data={"bdf": who.bdf},
        )
        _sel(
            tx,
            when + timedelta(seconds=1),
            "Run-time critical stop",
            Severity.CRITICAL,
            direction="Asserted",
            sensor="OS Status",
            sensor_type="OS Critical Stop",
        )
        _sel(
            tx,
            when + timedelta(seconds=1),
            "Hard reset",
            Severity.CRITICAL,
            direction="Asserted",
            sensor="OS Watchdog",
            sensor_type="Watchdog 2",
        )
        tx.append_log(
            journal(
                when + timedelta(seconds=1),
                "sbx-powerctl",
                330,
                "host watchdog expired, no heartbeat from the OS: hard resetting the host",
                Severity.CRITICAL,
            )
        )
        sim.fatal_boot = {**sim.fatal_boot, f.id: s.host_boot_at}
        sim.fatal_count = {**sim.fatal_count, f.id: sim.fatal_count.get(f.id, 0) + 1}
        sim.pcie_bert = [*sim.pcie_bert, f.id]
        actions.crash_reset(tx, node, view.now, "watchdog expiration")
        return


# GPUs

JOB_ID = 48211


def _gpu_events(tx: Tx, node: NodeState, view: View) -> None:
    sim, s = node.sim, node.system
    if not view.host_up or s.host_boot_at is None:
        return
    for g in s.gpus:
        gv = view.gpus[g.id]
        drv = f"sbxgpu {gv.bdf}"
        port = next(d.parent for d in node.pcie.devices if d.bdf == gv.bdf)
        # fell off the bus: once per boot
        if gv.lost and sim.gpu_lost_boot.get(g.id) != s.host_boot_at:
            sim.gpu_lost_boot = {**sim.gpu_lost_boot, g.id: s.host_boot_at}
            f = next(x for x in node.active_faults("gpu_off_bus") if x.target == g.id)
            t = max(f.injected_at, s.host_boot_at) + timedelta(
                seconds=float(f.params["drop_after_s"])
            )
            for i, (level, msg) in enumerate(
                [
                    ("err", f"{drv}: {g.id}: GPU timed out, PCIe reads return 0xffffffff"),
                    ("info", f"pcieport {port}: pciehp: Slot({g.slot}): Link Down"),
                    ("err", f"{drv}: {g.id}: GPU has fallen off the bus"),
                    ("err", f"{drv}: {g.id}: marked lost, job {JOB_ID} (train.py) killed"),
                ]
            ):
                _dmesg(tx, t + timedelta(seconds=i * 0.002), msg, level)
        # thermal slowdown on and off
        was = sim.gpu_throttle.get(g.id, False)
        if gv.slowdown != was:
            sim.gpu_throttle = {**sim.gpu_throttle, g.id: gv.slowdown}
            r = view.readings.get(g.temp_sensor)
            temp = f"{r.value:.0f} C" if r and r.value is not None else "high temperature"
            if gv.slowdown:
                _dmesg(
                    tx,
                    view.now,
                    f"{drv}: {g.id}: thermal slowdown engaged at {temp}, clocks "
                    f"{GPU_CLOCKS[0]} -> {GPU_CLOCKS[1]} MHz",
                    "warn",
                )
            else:
                _dmesg(tx, view.now, f"{drv}: {g.id}: thermal slowdown cleared")
    for f in node.active_faults():
        if f.type not in HBM_FAULTS:
            continue
        g = s.gpu(f.target)
        gv = view.gpus[g.id]
        drv = f"sbxgpu {gv.bdf}"
        stack, row = hbm_row(f)
        where = f"stack {stack} row {row:#06x}"
        start = max(x for x in (s.host_boot_at, g.reset_at) if x is not None)
        # correctable errors, a line per batch
        logged = sim.gpu_ce_logged.get(f.id, 0)
        if sim.gpu_logged.get(f"{f.id}:period") != start.isoformat():
            sim.gpu_logged = {**sim.gpu_logged, f"{f.id}:period": start.isoformat()}
            logged = 0
        if gv.ce > logged:
            sim.gpu_ce_logged = {**sim.gpu_ce_logged, f.id: gv.ce}
            _dmesg(
                tx,
                view.now,
                f"{drv}: {g.id}: HBM correctable error, {where}, {gv.ce} since reset",
                "warn",
            )
            if not sim.gpu_logged.get(f"{f.id}:ce_sel"):
                sim.gpu_logged = {**sim.gpu_logged, f"{f.id}:ce_sel": "1"}
                _sel(
                    tx,
                    view.now,
                    "Correctable ECC",
                    Severity.WARNING,
                    direction="Asserted",
                    sensor=f"{g.id} HBM",
                    sensor_type="Memory",
                )
        # the uncorrectable one: once per reset period
        if gv.ue and sim.gpu_logged.get(f"{f.id}:ue") != start.isoformat():
            sim.gpu_logged = {**sim.gpu_logged, f"{f.id}:ue": start.isoformat()}
            t = max(ue_at(f), start)
            if f.type == "hbm_remap_failure" and start > ue_at(f):
                t = start + timedelta(seconds=float(f.params["ue_every_s"]))
            lines = [
                ("err", f"{drv}: {g.id}: HBM uncorrectable error, {where}, contained"),
                ("err", f"{drv}: {g.id}: job {JOB_ID} (train.py) killed: uncorrectable "
                        "memory error on its GPU"),
            ]  # fmt: skip
            if f.type == "hbm_row_remap":
                lines.append(
                    ("warn", f"{drv}: {g.id}: row remapping pending, takes effect at the next "
                             "GPU reset")
                )  # fmt: skip
            else:
                lines.append(
                    ("err", f"{drv}: {g.id}: row remapping failed: no spare rows left in "
                            f"stack {stack}")
                )  # fmt: skip
            lines.append(("warn", f"{drv}: {g.id}: GPU needs a reset before it takes new work"))
            for i, (level, msg) in enumerate(lines):
                _dmesg(tx, t + timedelta(seconds=i * 0.001), msg, level)
            _sel(
                tx,
                t,
                "Uncorrectable ECC",
                Severity.CRITICAL,
                direction="Asserted",
                sensor=f"{g.id} HBM",
                sensor_type="Memory",
            )


_GPU_ALERTS = (
    (GPU_ST_SLOWDOWN, "thermal slowdown", "warn"),
    (GPU_ST_REMAP_PENDING, "HBM row remap pending", "warn"),
    (GPU_ST_REMAP_FAILED, "HBM row remapping failed", "err"),
    (GPU_ST_LINK_DOWN, "PCIe link down", "err"),
    (GPU_ST_RESET_NEEDED, "reset required", "warn"),
)


def _psu_kname(node: NodeState, psu_id: str) -> str:
    dev = next(
        d for b in node.i2c.buses for d in b.devices if d.fru == psu_id and "PMBUS" in d.model
    )
    return bootlog.i2c_name(node, 1, dev.addr)


def _bmc_kernel_events(tx: Tx, node: NodeState, view: View) -> None:
    """The BMC kernel's view of the GPUs: their management bus powers with the host."""
    sim = node.sim
    host_on = node.system.power_state.value == "On"
    chips = [
        (g, next(d for b in node.i2c.buses for d in b.devices if d.fru == g.id and b.id == 7))
        for g in node.system.gpus
    ]
    if sim.bmc_host_on is None:
        sim.bmc_host_on = host_on
    elif host_on != sim.bmc_host_on:
        sim.bmc_host_on = host_on
        for g, dev in chips:
            name = bootlog.i2c_name(node, 7, dev.addr)
            if host_on:
                tx.append_log(bootlog.kernel(view.now, f"{name}: {g.id} management controller up"))
            else:
                tx.append_log(
                    bootlog.kernel(view.now, f"{name}: no response, GPU powered off with the host")
                )
        sim.gpu_smb_status = {}
    if not host_on:
        return
    # SMBALERT#: the controller flags a change in its status register
    for g, dev in chips:
        gv = view.gpus[g.id]
        st = 0
        st |= GPU_ST_SLOWDOWN if gv.slowdown else 0
        st |= GPU_ST_REMAP_PENDING if gv.remap_pending else 0
        st |= GPU_ST_REMAP_FAILED if gv.remap_failed else 0
        st |= GPU_ST_LINK_DOWN if gv.lost else 0
        st |= GPU_ST_RESET_NEEDED if gv.needs_reset else 0
        old = sim.gpu_smb_status.get(g.id, 0)
        if st == old:
            continue
        sim.gpu_smb_status = {**sim.gpu_smb_status, g.id: st}
        name = bootlog.i2c_name(node, 7, dev.addr)
        new = [(text, lv) for bit, text, lv in _GPU_ALERTS if st & bit and not old & bit]
        if new:
            level = "err" if any(lv == "err" for _, lv in new) else "warn"
            what = ", ".join(t for t, _ in new)
            msg = f"{name}: SMBALERT: {g.id} status {st:#04x}: {what}"
            tx.append_log(bootlog.kernel(view.now, msg, level))
        elif st == 0:
            tx.append_log(bootlog.kernel(view.now, f"{name}: {g.id} status 0x00: all clear"))


def _bmc_events(tx: Tx, node: NodeState, view: View) -> None:
    m = node.manager
    if m.state is ManagerState.REBOOTING and view.bmc_up:
        m.state = ManagerState.ENABLED
        assert m.booted_at is not None
        for e in bootlog.bmc_start_entries(node, m.booted_at):
            tx.append_log(e)
        node.sim.gpu_smb_status = {}  # a fresh kernel reads every GPU's status again


def tick(tx: Tx, node: NodeState, now: datetime) -> View:
    """Advance the node to `now`, logging events on the way. Returns the view at `now`."""
    last = node.sim_last_tick or now
    view = None
    for t in _steps(last, now):
        firmware.advance(tx, node, t)
        view = derive(node, t)
        _bmc_events(tx, node, view)
        _boot_events(tx, node, view)
        if view.bmc_up:
            _sensor_events(tx, node, view)
            _journal_events(tx, node, view)
            _leak_events(tx, node, view)
        if view.bmc_up:
            _psu_events(tx, node, view)
            _psu_state_events(tx, node, view)
            _bmc_kernel_events(tx, node, view)
        _aer_events(tx, node, view)
        _throttle_events(tx, node, view)
        _ecc_events(tx, node, view)
        _nvme_events(tx, node, view)
        _pcie_fatal_events(tx, node, view)
        _gpu_events(tx, node, view)
    node.sim_last_tick = now
    assert view is not None
    return derive(node, now)
