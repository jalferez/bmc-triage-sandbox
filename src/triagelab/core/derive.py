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

BMC_REBOOT_S = 30.0
THROTTLE_C = 90.0
FAILSAFE_FAN_FACTOR = 1.55
STANDBY_PSU_W = 24.0

_STAGE_ORDER = [s for _, s, _ in BOOT_STAGES]

# how much of a dead fan's heating each temperature sensor sees
_HEAT_SHARE = {
    "cpu0_temp": 1.0,
    "cpu1_temp": 0.85,
    "cpu0_vr_temp": 0.45,
    "cpu1_vr_temp": 0.4,
    "riser1_temp": 0.35,
    "outlet_temp": 0.3,
}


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
    fan_failsafe: bool = False
    throttling: set[str] = field(default_factory=set)

    def reading(self, sensor_id: str) -> Reading:
        return self.readings[sensor_id]


def _jitter(sensor: Sensor, now: datetime) -> float:
    # small, repeatable noise that changes every 10 s
    rng = random.Random(f"{sensor.id}:{int(now.timestamp()) // 10}")
    spread = {
        SensorKind.TEMPERATURE: 0.5,
        SensorKind.FAN: 60.0,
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
    return stage, code, False


def _heat(fault: Fault, node: NodeState, now: datetime) -> float:
    """CPU temperature rise caused by a dead fan, including cool-down after the fix."""
    on_at = node.system.power_on_at
    if on_at is None:
        return 0.0
    rise, tau = float(fault.params["rise_c"]), float(fault.params["tau_s"])
    start = max(fault.injected_at, on_at)
    if not fault.resolved:
        t = max(0.0, (now - start).total_seconds())
        return rise * (1 - math.exp(-t / tau))
    assert fault.resolved_at is not None
    t_hot = max(0.0, (fault.resolved_at - start).total_seconds())
    peak = rise * (1 - math.exp(-t_hot / tau))
    t_cool = max(0.0, (now - fault.resolved_at).total_seconds())
    return peak * math.exp(-t_cool / 60.0)


def derive(node: NodeState, now: datetime) -> View:
    v = node.model_copy(deep=True)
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

    # I2C
    dead: set[tuple[int, int]] = {
        parse_i2c_target(f.target) for f in node.active_faults("i2c_device_dead")
    }

    # sensors
    failed_fans = {f.target for f in node.active_faults("fan_failure")}
    heat = sum((_heat(f, node, now) for f in node.faults if f.type == "fan_failure"), 0.0)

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
            val += heat * _HEAT_SHARE.get(sensor.id, 0.0)
        if sensor.kind is SensorKind.POWER and not host_on:
            val = STANDBY_PSU_W / 2
        readings[sensor.id] = Reading(val, "")

    temp_failed = any(
        r.status == "fail"
        for sid, r in readings.items()
        if v.sensor(sid).kind is SensorKind.TEMPERATURE
    )
    failsafe = host_on and (temp_failed or bool(failed_fans))

    for fan in v.chassis.fans:
        r = readings[fan.sensor]
        if r.value is None:
            continue
        if fan.id in failed_fans:
            r.value = 0.0
        elif failsafe:
            r.value *= FAILSAFE_FAN_FACTOR

    for sid, r in readings.items():
        if r.value is None:
            continue
        sensor = v.sensor(sid)
        if r.value != 0.0:
            digits = 0 if sensor.kind is SensorKind.FAN else 2
            r.value = round(r.value + _jitter(sensor, now), digits)
        r.status = threshold_status(sensor, r.value)

    throttling = set()
    if host_up:
        for cpu in s.cpus:
            r = readings[cpu.temp_sensor]
            if r.value is not None and r.value >= THROTTLE_C:
                throttling.add(cpu.id)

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
        fan_failsafe=failsafe,
        throttling=throttling,
    )
