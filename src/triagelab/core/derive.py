"""Turn stored state + active faults into what the tools actually see.

derive() is pure: same node and same time give the same view. The Redfish API,
the mock CLI tools and the sim all go through it, which is what keeps them in
agreement with each other.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from datetime import datetime

from triagelab.core import firmware
from triagelab.core.faults import parse_i2c_target
from triagelab.core.models import (
    BootProgress,
    Fault,
    Health,
    NodeState,
    PowerState,
    Sensor,
    SensorKind,
)

# seconds after power on -> (stage, post code). Codes are made up, see docs/post-codes.md
BOOT_STAGES: list[tuple[float, BootProgress, int]] = [
    (0, BootProgress.PRIMARY_PROCESSOR_INIT, 0x10),
    (4, BootProgress.MEMORY_INIT, 0x2A),
    (12, BootProgress.PCI_RESOURCE_CONFIG, 0x3C),
    (18, BootProgress.OS_BOOT_STARTED, 0x5F),
    (30, BootProgress.OS_RUNNING, 0x00),
]
OS_BOOT_OFFSET_S = 18.0
POST_CODE_MEM_TRAINING_FAIL = 0x2E

POST_CODE_FW_WAIT = 0x7A  # sitting in Setup / Boot Manager / UEFI shell
POST_CODE_NO_BOOT = 0x7B  # no bootable device
FW_STOP_S = 16.5  # where POST hands over to the boot manager

BMC_REBOOT_S = 30.0
THROTTLE_C = 90.0
STANDBY_PSU_W = 24.0
PSU_VOUT = 12.05
PSU_EFF = 0.94
FAILSAFE_CPU_CAP = 0.7  # CPU power when the BMC caps it

_STAGE_ORDER = [
    BootProgress.PRIMARY_PROCESSOR_INIT,
    BootProgress.MEMORY_INIT,
    BootProgress.PCI_RESOURCE_CONFIG,
    BootProgress.SETUP_ENTERED,  # firmware screens come after PCIe training
    BootProgress.OS_BOOT_STARTED,
    BootProgress.OS_RUNNING,
]

# what each coolant flow restriction does: flow multiplier, CPU-side temperature
# rise, pressure change on both sensors, and how much of the rise each sensor sees
FLOW_EFFECTS: dict[str, dict] = {
    "REAR_QD": {
        "flow": 0.35,
        "rise": 45.0,
        "p_in": -62.0,
        "p_out": -14.0,
        "share": {
            "cpu0_temp": 1.0,
            "cpu1_temp": 0.97,
            "cpu0_vr_temp": 0.6,
            "cpu1_vr_temp": 0.58,
            "dimm_a_temp": 0.5,
            "dimm_b_temp": 0.48,
            "outlet_temp": 0.15,
        },
    },
    "CPU0_PLATE": {
        "flow": 0.8,
        "rise": 44.0,
        "p_in": 16.0,
        "p_out": -12.0,
        "share": {"cpu0_temp": 1.0, "cpu0_vr_temp": 0.15},
    },
    "CPU1_PLATE": {
        "flow": 0.8,
        "rise": 44.0,
        "p_in": 16.0,
        "p_out": -12.0,
        "share": {"cpu1_temp": 1.0, "cpu1_vr_temp": 0.15},
    },
    "VR_PLATE": {
        "flow": 0.86,
        "rise": 60.0,
        "p_in": 10.0,
        "p_out": -8.0,
        "share": {
            "cpu0_vr_temp": 1.0,
            "cpu1_vr_temp": 0.95,
            "dimm_a_temp": 0.75,
            "dimm_b_temp": 0.7,
        },
    },
}
LEAK_CTL = (5, 0x2C)
COOLANT_MON = (5, 0x3A)


def stage_at_least(current: BootProgress, stage: BootProgress) -> bool:
    if current not in _STAGE_ORDER:
        return False
    return _STAGE_ORDER.index(current) >= _STAGE_ORDER.index(stage)


@dataclass
class Reading:
    value: float | None
    # ok | nc_low | c_low | nr_low | nc_high | c_high | nr_high | ns (not scanning) | fail
    status: str

    @property
    def available(self) -> bool:
        return self.value is not None


@dataclass
class View:
    now: datetime
    node: NodeState  # copy with fault effects applied (links, health)
    readings: dict[str, Reading]
    bmc_up: bool
    boot_progress: BootProgress
    post_code: int
    post_stalled: bool
    host_up: bool  # OS is running, host-side tools work
    dead_i2c: set[tuple[int, int]] = field(default_factory=set)
    failsafe: bool = False  # BMC lost a temperature/coolant input or flow is critical
    throttling: set[str] = field(default_factory=set)
    leaks: dict[str, str] = field(default_factory=dict)  # leak sensor -> dry/wet/open/fail/ns
    fw_stop: str | None = None  # where the host firmware is waiting, if anywhere
    ecc: dict[str, int] = field(default_factory=dict)  # DIMM slot -> corrected errors this boot
    nvme_dropped: set[str] = field(default_factory=set)  # slots whose drive fell off the bus
    psu_lost: set[str] = field(default_factory=set)  # PSUs with no AC input
    psu_off: set[str] = field(default_factory=set)  # PSUs not giving power, for any reason
    psu_failed: set[str] = field(default_factory=set)  # shut down on a fault (AC is fine)
    psu_warn: set[str] = field(default_factory=set)  # running, but with a fan fault
    psu_updating: set[str] = field(default_factory=set)  # flashing firmware, output off
    # what the chip really holds, where the BMC shows something else (firmware bug)
    raw: dict[str, float] = field(default_factory=dict)

    @property
    def leak_wet(self) -> list[str]:
        return [name for name, st in self.leaks.items() if st == "wet"]

    def reading(self, sensor_id: str) -> Reading:
        return self.readings[sensor_id]


def _jitter(sensor: Sensor, now: datetime) -> float:
    # small, repeatable noise that changes every 10 s
    rng = random.Random(f"{sensor.id}:{int(now.timestamp()) // 10}")
    spread = {
        SensorKind.TEMPERATURE: 0.5,
        SensorKind.FLOW: 0.02,
        SensorKind.PRESSURE: 1.5,
        SensorKind.VOLTAGE: sensor.base * 0.004,
        SensorKind.POWER: sensor.base * 0.02,
        SensorKind.CURRENT: sensor.base * 0.02,
    }[sensor.kind]
    return rng.uniform(-spread, spread)


def threshold_status(sensor: Sensor, value: float) -> str:
    t = sensor.thresholds
    for limit, name in ((t.upper_nr, "nr_high"), (t.upper_c, "c_high"), (t.upper_nc, "nc_high")):
        if limit is not None and value >= limit:
            return name
    for limit, name in ((t.lower_nr, "nr_low"), (t.lower_c, "c_low"), (t.lower_nc, "nc_low")):
        if limit is not None and value <= limit:
            return name
    return "ok"


def _boot_state(node: NodeState, now: datetime) -> tuple[BootProgress, int, bool]:
    s = node.system
    if s.power_state is not PowerState.ON or s.power_on_at is None:
        return BootProgress.NONE, 0x00, False
    elapsed = (now - s.power_on_at).total_seconds()
    if elapsed > FW_STOP_S:
        elapsed = max(FW_STOP_S, elapsed - s.os_delay_s)
    stage, code = BOOT_STAGES[0][1], BOOT_STAGES[0][2]
    for start, st, c in BOOT_STAGES:
        if elapsed >= start:
            stage, code = st, c
    # a bad DIMM only matters for boots that started after it went bad
    bad_dimm = any(
        f.injected_at <= s.power_on_at for f in node.active_faults("dimm_training_failure")
    )
    if bad_dimm and stage_at_least(stage, BootProgress.PCI_RESOURCE_CONFIG):
        return BootProgress.MEMORY_INIT, POST_CODE_MEM_TRAINING_FAIL, True
    if s.fw_stop and elapsed >= FW_STOP_S:
        code = POST_CODE_NO_BOOT if s.fw_stop == "noboot" else POST_CODE_FW_WAIT
        return BootProgress.SETUP_ENTERED, code, False
    return stage, code, False


def _heat(fault: Fault, node: NodeState, now: datetime) -> float:
    """CPU-side temperature rise from a flow restriction, including cool-down after the fix."""
    on_at = node.system.power_on_at
    if on_at is None:
        return 0.0
    rise = float(fault.params.get("rise_c", FLOW_EFFECTS[fault.target]["rise"]))
    tau = float(fault.params["tau_s"])
    start = max(fault.injected_at, on_at)
    if not fault.resolved:
        t = max(0.0, (now - start).total_seconds())
        return rise * (1 - math.exp(-t / tau))
    assert fault.resolved_at is not None
    t_hot = max(0.0, (fault.resolved_at - start).total_seconds())
    peak = rise * (1 - math.exp(-t_hot / tau))
    t_cool = max(0.0, (now - fault.resolved_at).total_seconds())
    return peak * math.exp(-t_cool / 60.0)


def _leaks(node: NodeState, now: datetime, bmc_up: bool, dead: set) -> dict[str, str]:
    out: dict[str, str] = {}
    leaking = [f for f in node.active_faults("coolant_leak") if f.injected_at <= now]
    sensor_faults = {
        f.target: f.params.get("mode", "short") for f in node.active_faults("leak_sensor_fault")
    }
    for ls in node.chassis.cooling.leak_sensors:
        if not bmc_up:
            st = "ns"
        elif LEAK_CTL in dead:
            st = "fail"
        elif ls.watches in sensor_faults:
            st = "wet" if sensor_faults[ls.watches] == "short" else "open"
        elif any(f.target == ls.watches for f in leaking):
            st = "wet"
        elif ls.watches == "TRAY" and any(
            (now - f.injected_at).total_seconds() >= float(f.params["drip_s"]) for f in leaking
        ):
            st = "wet"
        else:
            st = "dry"
        out[ls.name] = st
    return out


def _psu_fans(node: NodeState, now: datetime) -> tuple[set[str], set[str], dict[str, float]]:
    """PSUs with a dead fan: (shut down, still running hot, temperature rise)."""
    failed, warn, heat = set(), set(), {}
    for f in node.active_faults("psu_fan_fail"):
        sensor = next((x for x in node.chassis.sensors if x.id == f"{f.target.lower()}_temp"), None)
        if sensor is None:
            continue
        rise, tau, trip = (float(f.params[k]) for k in ("rise_c", "tau_s", "trip_c"))
        need = trip - sensor.base
        t = max(0.0, (now - f.injected_at).total_seconds())
        t_trip = -tau * math.log(1 - need / rise) if rise > need > 0 else math.inf
        if t >= t_trip:
            failed.add(f.target)
            heat[f.target] = need * math.exp(-(t - t_trip) / 300.0)  # off, cooling down
        else:
            warn.add(f.target)
            heat[f.target] = rise * (1 - math.exp(-t / tau))
    return failed, warn, heat


def derive(node: NodeState, now: datetime) -> View:
    # only DIMM status, a couple of system fields and the PCIe devices get
    # changed below, so only those are copied. Everything else in v is shared
    # with node: treat view.node as read-only.
    system = node.system.model_copy(update={"dimms": [d.model_copy() for d in node.system.dimms]})
    devices = [
        d.model_copy(
            update={"link": d.link.model_copy() if d.link else None, "aer": d.aer.model_copy()}
        )
        for d in node.pcie.devices
    ]
    pcie = node.pcie.model_copy(update={"devices": devices})
    chassis = node.chassis.model_copy(update={"psus": [p.model_copy() for p in node.chassis.psus]})
    v = node.model_copy(update={"system": system, "pcie": pcie, "chassis": chassis})
    s = v.system
    host_on = s.power_state is PowerState.ON
    bmc_up = node.manager.booted_at is None or now >= node.manager.booted_at

    boot, post_code, stalled = _boot_state(node, now)
    host_up = host_on and boot is BootProgress.OS_RUNNING
    pcie_trained = host_on and stage_at_least(boot, BootProgress.PCI_RESOURCE_CONFIG)

    # DIMMs
    for f in node.active_faults("dimm_training_failure"):
        for d in s.dimms:
            if d.slot == f.target:
                d.status = Health.CRITICAL

    # PCIe links
    for f in node.active_faults("pcie_link_degrade"):
        for dev in v.pcie.devices:
            if dev.slot != f.target or dev.link is None:
                continue
            ports = [dev] + [p for p in v.pcie.devices if p.bdf == dev.parent]
            for p in ports:
                if p.link and pcie_trained:
                    p.link.sta_width = min(int(f.params["width"]), p.link.cap_width)
                    p.link.sta_speed_gts = min(float(f.params["speed_gts"]), p.link.cap_speed_gts)
            dev.status = Health.WARNING
            if host_up and s.host_boot_at is not None:
                up_min = (now - max(s.host_boot_at, f.injected_at)).total_seconds() / 60
                dev.aer.correctable += max(0, int(up_min * float(f.params["aer_per_min"])))

    # fatal PCIe errors so far (each one crashed the host)
    for f in node.faults:
        if f.type != "pcie_fatal":
            continue
        n = node.sim.fatal_count.get(f.id, 0)
        if not n:
            continue
        for dev in v.pcie.devices:
            if dev.slot == f.target and dev.kind == "endpoint" and not f.resolved:
                dev.status = Health.WARNING

    # memory errors: EDAC counters start from zero every boot
    ecc: dict[str, int] = {}
    if host_up and s.host_boot_at is not None:
        for f in node.active_faults("dimm_ecc_errors"):
            since = max(f.injected_at, s.host_boot_at)
            mins = (now - since).total_seconds() / 60
            if mins > 0:
                ecc[f.target] = int(mins * float(f.params["rate_per_min"]))

    # NVMe drive that stops answering a while after every boot
    nvme_dropped: set[str] = set()
    if host_up and s.host_boot_at is not None:
        for f in node.active_faults("nvme_drop"):
            when = max(f.injected_at, s.host_boot_at)
            if (now - when).total_seconds() >= float(f.params["drop_after_s"]):
                nvme_dropped.add(f.target)
                for dev in v.pcie.devices:
                    if dev.slot == f.target and dev.kind == "endpoint":
                        dev.fell_off = True
                        dev.status = Health.CRITICAL
                        # and the root port above it lost the link
                        for port in v.pcie.devices:
                            if port.bdf == dev.parent and port.link:
                                port.link.sta_width = 0
                                port.link.sta_speed_gts = 2.5

    # PSU input
    psu_lost = {f.target for f in node.active_faults("psu_ac_lost")}
    for p in v.chassis.psus:
        if p.id in psu_lost:
            p.ac_present = False
    psu_updating = firmware.psu_updating(node, now)
    psu_failed, psu_warn, psu_heat = _psu_fans(node, now)
    psu_off = psu_lost | psu_updating | psu_failed

    # I2C
    dead: set[tuple[int, int]] = {
        parse_i2c_target(f.target) for f in node.active_faults("i2c_device_dead")
    }

    # sensors
    flow_faults = node.active_faults("coolant_flow_low")
    flow_ratio = 1.0
    p_delta = {"coolant_p_in": 0.0, "coolant_p_out": 0.0}
    for f in flow_faults:
        eff = FLOW_EFFECTS[f.target]
        flow_ratio *= float(f.params.get("flow_factor", eff["flow"]))
        p_delta["coolant_p_in"] += eff["p_in"]
        p_delta["coolant_p_out"] += eff["p_out"]
    heat: dict[str, float] = {}
    for f in node.faults:
        if f.type != "coolant_flow_low":
            continue
        h = _heat(f, node, now)
        for sid, share in FLOW_EFFECTS[f.target]["share"].items():
            heat[sid] = heat.get(sid, 0.0) + h * share

    readings: dict[str, Reading] = {}
    for sensor in v.chassis.sensors:
        if not bmc_up or (not host_on and not sensor.standby):
            readings[sensor.id] = Reading(None, "ns")
            continue
        if sensor.source and (sensor.source.bus, sensor.source.addr) in dead:
            readings[sensor.id] = Reading(None, "fail")
            continue
        val = sensor.base
        if sensor.kind is SensorKind.TEMPERATURE:
            val += heat.get(sensor.id, 0.0)
        readings[sensor.id] = Reading(val, "")

    def _set(sid: str, value: float) -> None:
        r = readings.get(sid)
        if r is not None and r.value is not None:
            r.value = value

    base = {sn.id: sn.base for sn in v.chassis.sensors}
    # coolant loop: flow, pressures, and return temperature (same heat, less flow = bigger delta)
    _set("coolant_flow", base["coolant_flow"] * flow_ratio)
    for sid, d in p_delta.items():
        _set(sid, base[sid] + d)
    rise = base["coolant_out_temp"] - base["coolant_in_temp"]
    _set(
        "coolant_out_temp",
        base["coolant_in_temp"] + (rise / flow_ratio if host_on else 0.4),
    )
    # power: PSUs share the load, current follows input power. A PSU with no
    # input reads 0 V in, 0 W, and the one left carries everything.
    names = [p.id.lower() for p in v.chassis.psus]
    working = [n for n in names if n.upper() not in psu_off] or names
    total = sum(base[f"{n}_pin"] for n in names) if host_on else STANDBY_PSU_W
    for psu in names:
        pid = psu.upper()
        if pid in psu_off:
            if pid in psu_lost:
                _set(f"{psu}_vin", 0.0)
            _set(f"{psu}_pin", 0.0)
            _set(f"{psu}_iout", 0.0)
            _set(f"{psu}_temp", base[f"{psu}_temp"] - (3 if pid in psu_updating else 9))
            if pid in psu_heat:
                _set(f"{psu}_temp", base[f"{psu}_temp"] + psu_heat[pid])
            continue
        pin = total / len(working)
        _set(f"{psu}_pin", pin)
        _set(f"{psu}_iout", pin * PSU_EFF / PSU_VOUT)
        if not host_on:
            _set(f"{psu}_temp", base[f"{psu}_temp"] - 6)
        elif len(working) < len(names):
            _set(f"{psu}_temp", base[f"{psu}_temp"] + 5)
        if pid in psu_heat:
            _set(f"{psu}_temp", base[f"{psu}_temp"] + psu_heat[pid])
    for f in node.active_faults("cmos_battery"):
        _set("vbat", float(f.params["volts"]))
    # stuck sensors: same number every time, no noise
    stuck: dict[str, float] = {}
    for f in node.active_faults("sensor_stuck"):
        r = readings.get(f.target)
        if r is None or r.value is None:
            continue
        stuck[f.target] = r.value  # what it should have read
        val = f.params.get("value")
        r.value = float(val) if val is not None else base[f.target]
    # the BMC reads drive temps over the drive's own management interface,
    # so a drive that fell off the bus has no reading either
    for sensor in v.chassis.sensors:
        if sensor.entity in nvme_dropped and sensor.id in readings:
            readings[sensor.id] = Reading(None, "ns")

    temp_failed = any(
        r.status == "fail"
        for sid, r in readings.items()
        if v.sensor(sid).kind is SensorKind.TEMPERATURE
    )
    flow_r = readings["coolant_flow"]
    flow_bad = flow_r.value is not None and threshold_status(
        v.sensor("coolant_flow"), flow_r.value
    ) in ("c_low", "nr_low")
    failsafe = host_on and (temp_failed or flow_bad or COOLANT_MON in dead)

    raw: dict[str, float] = {}
    for sid, r in readings.items():
        if r.value is None:
            continue
        sensor = v.sensor(sid)
        if sid in stuck:
            chip_ok = any(
                f.params.get("chip_ok")
                for f in node.active_faults("sensor_stuck")
                if f.target == sid
            )
            if chip_ok:
                raw[sid] = round(stuck[sid] + _jitter(sensor, now), 2)
        elif r.value != 0.0:
            r.value = round(r.value + _jitter(sensor, now), 2)
        r.status = threshold_status(sensor, r.value)

    throttling = set()
    if host_up:
        for cpu in s.cpus:
            r = readings[cpu.temp_sensor]
            if r.value is not None and r.value >= THROTTLE_C:
                throttling.add(cpu.id)
    for cpu in s.cpus:
        sid = f"{cpu.id.lower()}_power"
        r = readings.get(sid)
        if r is None or r.value is None:
            continue
        if cpu.id in throttling:
            r.value = round(r.value * 0.78, 2)
        if failsafe:
            r.value = round(r.value * FAILSAFE_CPU_CAP, 2)
    tp = readings.get("total_power")
    if tp is not None and tp.value is not None:
        pins = [readings[k].value for k in ("psu1_pin", "psu2_pin")]
        tp.value = round(sum(x for x in pins if x is not None), 2)
        tp.status = threshold_status(v.sensor("total_power"), tp.value)

    leaks = _leaks(node, now, bmc_up, dead)

    s.boot_progress = boot
    s.post_code = post_code
    return View(
        now=now,
        node=v,
        readings=readings,
        bmc_up=bmc_up,
        boot_progress=boot,
        post_code=post_code,
        post_stalled=stalled,
        host_up=host_up,
        dead_i2c=dead,
        failsafe=failsafe,
        throttling=throttling,
        leaks=leaks,
        fw_stop=s.fw_stop if boot is BootProgress.SETUP_ENTERED else None,
        ecc=ecc,
        nvme_dropped=nvme_dropped,
        psu_lost=psu_lost,
        psu_off=psu_off,
        psu_failed=psu_failed,
        psu_warn=psu_warn,
        psu_updating=psu_updating,
        raw=raw,
    )
