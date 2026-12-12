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

from triagelab.core.models import Fault, NodeState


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


def _fan(node: NodeState, target: str) -> str:
    fans = [f.id for f in node.chassis.fans]
    if target not in fans:
        raise FaultError(f"unknown fan {target!r}, expected one of {fans}")
    return target


def _dimm(node: NodeState, target: str) -> str:
    dimms = [d.slot for d in node.system.dimms]
    if target not in dimms:
        raise FaultError(f"unknown DIMM {target!r}, expected one of {dimms}")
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
            "fan_failure",
            "fan stops spinning, CPUs heat up",
            defaults={"rise_c": 46.0, "tau_s": 180.0},
            check_target=_fan,
            fixes=lambda n, t: [f"replace:{t}"],
        ),
        FaultType(
            "dimm_training_failure",
            "DIMM fails memory training, POST hangs on the next boot",
            check_target=_dimm,
            fixes=lambda n, t: [f"reseat:{t}", f"replace:{t}"],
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
    fault = Fault(
        id=f"f{len(node.faults) + 1}",
        type=fault_type,
        target=target,
        params={**ft.defaults, **(params or {})},
        injected_at=now,
        fixed_by=ft.fixes(node, target),
    )
    node.faults.append(fault)
    return fault
