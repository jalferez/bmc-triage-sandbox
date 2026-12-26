"""Fault types that can be injected into the node.

A fault is just a record (type, target, params). derive.py decides what it
looks like from the outside, and actions.py marks it resolved when the right
fix is done.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from triagelab.core.hwerrors import module_of
from triagelab.core.models import Fault, NodeState

# pulling both power cords for a minute: the board drains and retrains memory
AC_CYCLE_FIX = "ac-cycle:NODE"
# resetting one GPU from the host (sbxgpu reset): applies pending HBM row remaps
GPU_RESET = "gpu-reset"


class FaultError(ValueError):
    pass


@dataclass(frozen=True)
class FaultType:
    name: str
    summary: str
    defaults: dict[str, Any] = field(default_factory=dict)
    # returns the normalized target or raises FaultError
    check_target: Callable[[NodeState, str], str] = lambda n, t: t
    # which hw actions fix it
    fixes: Callable[[NodeState, str], list[str]] = lambda n, t: []


def _slot(node: NodeState, target: str) -> str:
    slots = sorted({d.slot for d in node.pcie.devices if d.slot})
    if target not in slots:
        raise FaultError(f"unknown slot {target!r}, expected one of {slots}")
    return target


FLOW_TARGETS = (
    "REAR_QD",
    "CPU0_PLATE",
    "CPU1_PLATE",
    "VR_PLATE",
    "GPU0_PLATE",
    "GPU1_PLATE",
    "GPU2_PLATE",
    "GPU3_PLATE",
)


def _flow(node: NodeState, target: str) -> str:
    if target not in FLOW_TARGETS:
        raise FaultError(f"unknown flow restriction {target!r}, expected one of {FLOW_TARGETS}")
    return target


def _leak_part(node: NodeState, target: str) -> str:
    parts = [p.id for p in node.chassis.cooling.parts if p.id != "LEAK_HARNESS"]
    if target not in parts:
        raise FaultError(f"unknown cooling part {target!r}, expected one of {parts}")
    return target


def _leak_sensor(node: NodeState, target: str) -> str:
    spots = [ls.watches for ls in node.chassis.cooling.leak_sensors]
    if target not in spots:
        raise FaultError(f"unknown leak sensor location {target!r}, expected one of {spots}")
    return target


def _mem(node: NodeState, target: str) -> str:
    locs = [m.loc for m in node.system.memory]
    if target not in locs:
        raise FaultError(f"unknown memory location {target!r}, expected one of {locs}")
    return target


def _psu(node: NodeState, target: str) -> str:
    ids = [p.id for p in node.chassis.psus]
    if target not in ids:
        raise FaultError(f"unknown PSU {target!r}, expected one of {ids}")
    return target


def _nvme_slot(node: NodeState, target: str) -> str:
    slots = sorted({d.slot for d in node.pcie.devices if d.slot and d.class_code == 0x010802})
    if target not in slots:
        raise FaultError(f"no NVMe drive in {target!r}, NVMe slots: {slots}")
    return target


def _sensor(node: NodeState, target: str) -> str:
    ids = [x.id for x in node.chassis.sensors if x.source]
    if target not in ids:
        raise FaultError(f"unknown sensor {target!r}, expected one of the I2C sensors: {ids}")
    return target


def _sensor_fixes(node: NodeState, target: str) -> list[str]:
    src = node.sensor(target).source
    assert src is not None
    dev = next(d for d in node.i2c_bus(src.bus).devices if d.addr == src.addr)
    return [f"replace:{dev.fru}"] if dev.fru and dev.fru != "SYSBOARD" else []


def _gpu(node: NodeState, target: str) -> str:
    ids = [g.id for g in node.system.gpus]
    if target not in ids:
        raise FaultError(f"unknown GPU {target!r}, expected one of {ids}")
    return target


def _all_gpus(node: NodeState, target: str) -> str:
    if target != "ALL":
        raise FaultError("gpu_pcie_gen hits every GPU at once, its target is ALL")
    return target


def _cmos(node: NodeState, target: str) -> str:
    if target != "CMOS_BATTERY":
        raise FaultError("cmos_battery only goes on CMOS_BATTERY")
    return target


def parse_i2c_target(target: str) -> tuple[int, int]:
    # "3:0x48" -> (3, 0x48)
    try:
        bus, addr = target.split(":")
        return int(bus, 0), int(addr, 0)
    except ValueError:
        raise FaultError(f"bad I2C target {target!r}, expected BUS:ADDR like 3:0x48") from None


def _i2c_dev(node: NodeState, target: str) -> str:
    bus_id, addr = parse_i2c_target(target)
    try:
        bus = node.i2c_bus(bus_id)
    except KeyError:
        raise FaultError(f"no I2C bus {bus_id}") from None
    if addr not in {d.addr for d in bus.devices}:
        raise FaultError(f"nothing at {addr:#04x} on bus {bus_id}")
    return f"{bus_id}:{addr:#04x}"


def _i2c_fixes(node: NodeState, target: str) -> list[str]:
    bus_id, addr = parse_i2c_target(target)
    dev = next(d for d in node.i2c_bus(bus_id).devices if d.addr == addr)
    return [f"replace:{dev.fru}"] if dev.fru else []


FAULT_TYPES: dict[str, FaultType] = {
    t.name: t
    for t in [
        FaultType(
            "pcie_link_degrade",
            "card trains at reduced width/speed and logs correctable errors",
            defaults={"width": 4, "speed_gts": 8.0, "aer_per_min": 3},
            check_target=_slot,
            fixes=lambda n, t: [f"reseat:{t}", f"replace:{t}"],
        ),
        FaultType(
            "i2c_device_dead",
            "I2C device stops ACKing its address",
            check_target=_i2c_dev,
            fixes=_i2c_fixes,
        ),
        FaultType(
            "coolant_flow_low",
            "coolant flow restricted (half-seated quick disconnect or clogged cold plate)",
            defaults={"tau_s": 150.0},
            check_target=_flow,
            fixes=lambda n, t: [f"reseat:{t}"] if t == "REAR_QD" else [f"replace:{t}"],
        ),
        FaultType(
            "coolant_leak",
            "a cooling part starts leaking, its leak sensor trips, then the drip tray",
            defaults={"drip_s": 45.0},
            check_target=_leak_part,
            fixes=lambda n, t: [f"replace:{t}"],
        ),
        FaultType(
            "leak_sensor_fault",
            "leak sensor cable shorted (false leak) or open (sensor failure)",
            defaults={"mode": "short"},
            check_target=_leak_sensor,
            fixes=lambda n, t: ["reseat:LEAK_HARNESS", "replace:LEAK_HARNESS"],
        ),
        FaultType(
            "psu_ac_lost",
            "PSU loses its AC input (cord or feed): redundancy lost, the other PSU carries it",
            check_target=_psu,
            fixes=lambda n, t: [f"reseat:{t}", f"replace:{t}"],
        ),
        FaultType(
            "mem_ecc_errors",
            "soldered memory throws correctable ECC errors; with escalate_after_s set, a fatal "
            "uncorrectable error later crashes and resets the host",
            defaults={"rate_per_min": 4.0, "escalate_after_s": 0},
            check_target=_mem,
            fixes=lambda n, t: [f"replace:{module_of(t)}"],
        ),
        FaultType(
            "nvme_drop",
            "NVMe drive stops responding and falls off the bus some time after each boot; "
            "the root filesystem goes read-only",
            defaults={"drop_after_s": 1800.0},
            check_target=_nvme_slot,
            fixes=lambda n, t: [f"reseat:{t}", f"replace:{t}"],
        ),
        FaultType(
            "sensor_stuck",
            "sensor reports the same value forever; chip_ok=true means the chip is fine "
            "and the BMC is misreading it",
            defaults={"value": None, "chip_ok": False},
            check_target=_sensor,
            fixes=_sensor_fixes,
        ),
        FaultType(
            "pcie_fatal",
            "fatal (uncorrectable) PCIe error some time after every boot: the host panics "
            "and the BMC watchdog resets it. part=RISER1 puts the fault on the riser",
            defaults={"crash_after_s": 1200.0, "part": None},
            check_target=_slot,
            fixes=lambda n, t: [],  # filled in by inject(), depends on params["part"]
        ),
        FaultType(
            "cmos_battery",
            "CMOS coin cell is flat: VBAT reads low, and after the next AC loss the BIOS "
            "settings and the clock go back to defaults",
            defaults={"volts": 2.31},
            check_target=_cmos,
            fixes=lambda n, t: ["replace:CMOS_BATTERY"],
        ),
        FaultType(
            "psu_output_fail",
            "PSU output stage is failing: 12 V output sags, predictive failure, then the PSU "
            "shuts itself down on output undervoltage. AC input stays fine",
            defaults={"sag_v": 0.9, "tau_s": 900.0, "warn_v": 11.8, "trip_v": 11.4},
            check_target=_psu,
            fixes=lambda n, t: [f"replace:{t}"],
        ),
        FaultType(
            "mem_training_failure",
            "memory fails training, POST hangs on the next boot. A full AC power cycle "
            "retrains from scratch; if that doesn't take, the compute module is bad",
            check_target=_mem,
            fixes=lambda n, t: [AC_CYCLE_FIX, f"replace:{module_of(t)}"],
        ),
        FaultType(
            "gpu_off_bus",
            "GPU stops answering on PCIe some time after each boot (bad seating at the "
            "baseboard connector). The driver loses it, the BMC still reads its sensors",
            defaults={"drop_after_s": 900.0},
            check_target=_gpu,
            fixes=lambda n, t: [f"reseat:{t}", f"replace:{t}"],
        ),
        FaultType(
            "hbm_row_remap",
            "HBM throws correctable errors, then one uncorrectable: the driver contains it, "
            "kills the job and marks a row for remapping. A GPU reset (or a reboot) applies it",
            defaults={"ce_per_min": 0.5, "ue_after_s": 0.0},
            check_target=_gpu,
            fixes=lambda n, t: [f"{GPU_RESET}:{t}", f"replace:{t}"],
        ),
        FaultType(
            "hbm_remap_failure",
            "HBM bank out of spare rows: an uncorrectable error can't be remapped, and it "
            "comes back ue_every_s after every reset. Only a new GPU fixes it",
            defaults={"ce_per_min": 2.0, "ue_after_s": 0.0, "ue_every_s": 600.0},
            check_target=_gpu,
            fixes=lambda n, t: [f"replace:{t}"],
        ),
        FaultType(
            "gpu_pcie_gen",
            "every GPU link trains at a lower PCIe speed than it can do (a GPU firmware bug)",
            defaults={"speed_gts": 16.0},
            check_target=_all_gpus,
            fixes=lambda n, t: [],  # a firmware update fixes it
        ),
    ]
}


def inject(
    node: NodeState,
    fault_type: str,
    target: str,
    now: datetime,
    params: dict[str, Any] | None = None,
) -> Fault:
    ft = FAULT_TYPES.get(fault_type)
    if ft is None:
        raise FaultError(f"unknown fault type {fault_type!r}, expected one of {list(FAULT_TYPES)}")
    target = ft.check_target(node, target)
    merged = {**ft.defaults, **(params or {})}
    fixed_by = ft.fixes(node, target)
    if fault_type == "pcie_fatal":
        part = merged.get("part") or target
        if part not in (target, "RISER1"):
            raise FaultError(f"pcie_fatal part must be {target} or RISER1")
        fixed_by = [f"replace:{part}"]
    fault = Fault(
        id=f"f{len(node.faults) + 1}",
        type=fault_type,
        target=target,
        params=merged,
        injected_at=now,
        fixed_by=fixed_by,
    )
    node.faults.append(fault)
    return fault
