"""Redfish resources built from the node, the same way the tools build their output.

Everything here is a plain function from (node, view) to a dict, so it can be
tested without a web server. Schemas and property names follow the public DMTF
Redfish schemas (no OEM extensions). Ids: one system "1", one chassis "1",
one manager "1".
"""

from __future__ import annotations

from datetime import datetime, timedelta

from triagelab.core import firmware, hwerrors
from triagelab.core.derive import View
from triagelab.core.models import (
    Health,
    LogEntry,
    LogName,
    NodeState,
    PcieDevice,
    PowerState,
    Sensor,
    SensorKind,
)

V1 = "/redfish/v1"
SYS = f"{V1}/Systems/1"
CHASSIS = f"{V1}/Chassis/1"
MGR = f"{V1}/Managers/1"
VENDOR = "Sandbox Devices"

RESET_TYPES = [
    "On",
    "ForceOff",
    "GracefulShutdown",
    "GracefulRestart",
    "ForceRestart",
    "PowerCycle",
]
# Redfish BootSourceOverrideTarget <-> the node's boot override
BOOT_TARGETS = {"None": "none", "Pxe": "pxe", "Hdd": "disk", "Cd": "cdrom", "BiosSetup": "bios"}


def link(path: str) -> dict:
    return {"@odata.id": path}


def collection(path: str, odata_type: str, name: str, members: list[str]) -> dict:
    return {
        "@odata.id": path,
        "@odata.type": f"#{odata_type}",
        "Name": name,
        "Members@odata.count": len(members),
        "Members": [link(m) for m in members],
    }


def status(state: str = "Enabled", health: str | None = "OK") -> dict:
    out = {"State": state}
    if health is not None:
        out["Health"] = health
    return out


_RANK = {"OK": 0, "Warning": 1, "Critical": 2}


def worst(*healths: str | None) -> str:
    hs = [h for h in healths if h]
    return max(hs, key=lambda h: _RANK[h]) if hs else "OK"


def service_label(label: str) -> dict:
    return {"PartLocation": {"ServiceLabel": label}}


# service root


def service_root(node: NodeState) -> dict:
    return {
        "@odata.id": f"{V1}/",
        "@odata.type": "#ServiceRoot.v1_15_0.ServiceRoot",
        "Id": "RootService",
        "Name": "Root Service",
        "RedfishVersion": "1.17.0",
        "UUID": node.manager.guid,
        "Vendor": VENDOR,
        "Product": node.manager.model,
        "Systems": link(f"{V1}/Systems"),
        "Chassis": link(f"{V1}/Chassis"),
        "Managers": link(f"{V1}/Managers"),
        "SessionService": link(f"{V1}/SessionService"),
        "AccountService": link(f"{V1}/AccountService"),
        "UpdateService": link(f"{V1}/UpdateService"),
        "TaskService": link(f"{V1}/TaskService"),
        "EventService": link(f"{V1}/EventService"),
        "Links": {"Sessions": link(f"{V1}/SessionService/Sessions")},
    }


def odata_doc() -> dict:
    names = [
        "Systems", "Chassis", "Managers", "SessionService", "AccountService", "UpdateService",
        "TaskService", "EventService",
    ]  # fmt: skip
    return {
        "@odata.context": f"{V1}/$metadata",
        "value": [{"name": "Service", "kind": "Singleton", "url": f"{V1}/"}]
        + [{"name": n, "kind": "Singleton", "url": f"{V1}/{n}"} for n in names],
    }


_SCHEMAS = [
    "ServiceRoot", "ComputerSystem", "Processor", "Memory", "MemoryMetrics", "PCIeDevice",
    "PCIeFunction", "Storage", "Drive", "Chassis", "Sensor", "PowerSubsystem", "PowerSupply",
    "PowerSupplyMetrics", "ThermalSubsystem", "LeakDetection", "LeakDetector", "Manager",
    "ManagerNetworkProtocol", "EthernetInterface", "LogService", "LogEntry", "SessionService",
    "Session", "AccountService", "ManagerAccount", "UpdateService", "SoftwareInventory",
    "TaskService", "Task", "EventService", "EventDestination", "Event",
]  # fmt: skip


def metadata_xml() -> str:
    refs = "\n".join(
        f'  <edmx:Reference Uri="http://redfish.dmtf.org/schemas/v1/{s}_v1.xml">\n'
        f'    <edmx:Include Namespace="{s}"/>\n  </edmx:Reference>'
        for s in _SCHEMAS
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<edmx:Edmx xmlns:edmx="http://docs.oasis-open.org/odata/ns/edmx" Version="4.0">\n'
        f"{refs}\n"
        "  <edmx:DataServices>\n"
        '    <Schema xmlns="http://docs.oasis-open.org/odata/ns/edm" Namespace="Service">\n'
        '      <EntityContainer Name="Service" Extends="ServiceRoot.v1_15_0.ServiceContainer"/>\n'
        "    </Schema>\n"
        "  </edmx:DataServices>\n"
        "</edmx:Edmx>\n"
    )


# health of the pieces, shared by the resources and the rollups


def mem_health(node: NodeState, view: View) -> dict[str, tuple[str, str]]:
    """slot -> (State, Health)"""
    crashed = {
        f.target
        for f in node.faults
        if f.type == "mem_ecc_errors" and not f.resolved and f.id in node.sim.ue_done
    }
    out = {}
    for d in view.node.system.memory:
        if not d.present:
            out[d.loc] = ("Absent", "OK")
        elif d.status is not Health.OK:
            out[d.loc] = ("Disabled", "Critical")
        elif d.loc in crashed:
            out[d.loc] = ("Enabled", "Critical")
        elif view.ecc.get(d.loc):
            out[d.loc] = ("Enabled", "Warning")
        else:
            out[d.loc] = ("Enabled", "OK")
    return out


def pcie_groups(view: View) -> dict[str, list[PcieDevice]]:
    """Endpoint functions grouped per physical device. Id = slot, or bus_dev onboard."""
    out: dict[str, list[PcieDevice]] = {}
    for d in view.node.pcie.devices:
        if d.kind != "endpoint":
            continue
        key = d.slot or d.bdf[5:-2].replace(":", "_")
        out.setdefault(key, []).append(d)
    return out


def pcie_health(fns: list[PcieDevice]) -> tuple[str, str]:
    if any(f.fell_off for f in fns):
        return "UnavailableOffline", "Critical"
    return "Enabled", worst(*(f.status.value for f in fns))


def gpu_health(node: NodeState, view: View, gpu_id: str) -> tuple[str, str]:
    """(State, Health) of one GPU as the BMC reports it."""
    gv = view.gpus[gpu_id]
    if node.system.power_state is not PowerState.ON:
        return "StandbyOffline", "OK"
    if gv.lost:
        return "UnavailableOffline", "Critical"
    if gv.remap_failed:
        return "Enabled", "Critical"
    if gv.needs_reset or gv.slowdown:
        return "Enabled", "Warning"
    return "Enabled", "OK"


def system_health(node: NodeState, view: View) -> str:
    parts = [h for _, h in mem_health(node, view).values()]
    parts += [gpu_health(node, view, g.id)[1] for g in node.system.gpus]
    parts += [pcie_health(fns)[1] for fns in pcie_groups(view).values()]
    if view.throttling or view.failsafe:
        parts.append("Warning")
    return worst(*parts)


# systems


def _gen(gts: float) -> str:
    return {2.5: "Gen1", 5.0: "Gen2", 8.0: "Gen3", 16.0: "Gen4", 32.0: "Gen5"}.get(gts, "Gen4")


def system(node: NodeState, view: View) -> dict:
    s = node.system
    fw = s.firmware
    target = next((k for k, v in BOOT_TARGETS.items() if v == s.boot_override), "None")
    enabled = "Disabled"
    if s.boot_override != "none":
        enabled = "Continuous" if s.boot_override_persistent else "Once"
    total_gb = sum(d.size_gb for d in s.memory if d.present)
    threads = 2 if fw.hyperthreading else 1
    identify = s.identify_forced or bool(s.identify_until and s.identify_until > view.now)
    return {
        "@odata.id": SYS,
        "@odata.type": "#ComputerSystem.v1_20_0.ComputerSystem",
        "Id": "1",
        "Name": node.node_id,
        "HostName": node.node_id,
        "SystemType": "Physical",
        "Manufacturer": VENDOR,
        "Model": s.model,
        "SerialNumber": s.serial,
        "UUID": node.manager.guid,
        "BiosVersion": s.bios_version,
        "PowerState": s.power_state.value,
        "BootProgress": {"LastState": view.boot_progress.value},
        "LocationIndicatorActive": identify,
        "Status": status(
            "Enabled" if s.power_state is PowerState.ON else "StandbyOffline",
            system_health(node, view),
        ),
        "Boot": {
            "BootSourceOverrideEnabled": enabled,
            "BootSourceOverrideTarget": target,
            "BootSourceOverrideTarget@Redfish.AllowableValues": list(BOOT_TARGETS),
            "BootSourceOverrideMode": "UEFI",
            "BootOrder": [f"Boot{n:04X}" for n in fw.boot_order],
            "BootNext": f"Boot{fw.boot_next:04X}" if fw.boot_next is not None else "",
        },
        "ProcessorSummary": {
            "Count": len(s.cpus),
            "Model": s.cpus[0].model if s.cpus else "",
            "CoreCount": sum(c.cores for c in s.cpus),
            "LogicalProcessorCount": sum(c.cores for c in s.cpus) * threads,
            "Status": status(health=worst(*("Warning" for _ in view.throttling))),
        },
        "MemorySummary": {
            "TotalSystemMemoryGiB": total_gb,
            "Status": status(health=worst(*(h for _, h in mem_health(node, view).values()))),
        },
        "Processors": link(f"{SYS}/Processors"),
        "Memory": link(f"{SYS}/Memory"),
        "PCIeDevices": [link(f"{SYS}/PCIeDevices/{k}") for k in pcie_groups(view)],
        "PCIeDevices@odata.count": len(pcie_groups(view)),
        "Storage": link(f"{SYS}/Storage"),
        "Links": {"Chassis": [link(CHASSIS)], "ManagedBy": [link(MGR)]},
        "Actions": {
            "#ComputerSystem.Reset": {
                "target": f"{SYS}/Actions/ComputerSystem.Reset",
                "ResetType@Redfish.AllowableValues": RESET_TYPES,
            }
        },
    }


def processors(node: NodeState) -> dict:
    return collection(
        f"{SYS}/Processors",
        "ProcessorCollection.ProcessorCollection",
        "Processors Collection",
        [f"{SYS}/Processors/{c.id}" for c in node.system.cpus]
        + [f"{SYS}/Processors/{g.id}" for g in node.system.gpus],
    )


def _gpu_processor(node: NodeState, view: View, gpu_id: str) -> dict | None:
    g = next((x for x in node.system.gpus if x.id == gpu_id), None)
    if g is None:
        return None
    gv = view.gpus[g.id]
    state, health = gpu_health(node, view, g.id)
    reasons = ["ThermalLimit"] if gv.slowdown else []
    return {
        "@odata.id": f"{SYS}/Processors/{g.id}",
        "@odata.type": "#Processor.v1_18_0.Processor",
        "Id": g.id,
        "Name": f"GPU {g.id[-1]}",
        "ProcessorType": "GPU",
        "Manufacturer": VENDOR,
        "Model": g.model,
        "SerialNumber": g.serial,
        "FirmwareVersion": firmware.installed(node, "GPU"),
        "MaxSpeedMHz": 1980,
        "OperatingSpeedMHz": gv.clock_mhz,
        "Throttled": gv.slowdown,
        "ThrottleCauses": reasons,
        "ProcessorMemory": [
            {"CapacityMiB": g.hbm_gb * 1024, "MemoryType": "HBM3", "IntegratedMemory": True}
        ],
        "Location": service_label(g.id),
        "Status": status(state, health),
        "Links": {
            "PCIeDevice": link(f"{SYS}/PCIeDevices/{g.slot}"),
            "Memory": [link(f"{SYS}/Memory/{g.id}_HBM")],
            "ConnectedProcessors": [link(f"{SYS}/Processors/{g.cpu}")],
        },
    }


def processor(node: NodeState, view: View, cpu_id: str) -> dict | None:
    cpu = next((c for c in node.system.cpus if c.id == cpu_id), None)
    if cpu is None:
        return _gpu_processor(node, view, cpu_id)
    on = node.system.power_state is PowerState.ON
    throttled = cpu.id in view.throttling
    threads = cpu.cores * (2 if node.system.firmware.hyperthreading else 1)
    speed = 0 if not on else (2400 if throttled or view.failsafe else 3100)
    return {
        "@odata.id": f"{SYS}/Processors/{cpu.id}",
        "@odata.type": "#Processor.v1_18_0.Processor",
        "Id": cpu.id,
        "Name": f"Processor {cpu.id[-1]}",
        "Socket": cpu.id,
        "ProcessorType": "CPU",
        "ProcessorArchitecture": "x86",
        "InstructionSet": "x86-64",
        "Manufacturer": VENDOR,
        "Model": cpu.model,
        "TotalCores": cpu.cores,
        "TotalEnabledCores": cpu.cores,
        "TotalThreads": threads,
        "MaxSpeedMHz": 3600,
        "OperatingSpeedMHz": speed,
        "Throttled": throttled,
        "Location": service_label(cpu.id),
        "Status": status("Enabled" if on else "StandbyOffline", cpu.status.value),
    }


def memory_collection(node: NodeState) -> dict:
    return collection(
        f"{SYS}/Memory",
        "MemoryCollection.MemoryCollection",
        "Memory Module Collection",
        [f"{SYS}/Memory/{d.loc}" for d in node.system.memory]
        + [f"{SYS}/Memory/{g.id}_HBM" for g in node.system.gpus],
    )


def _hbm_gpu(node: NodeState, mem_id: str):
    return next((g for g in node.system.gpus if f"{g.id}_HBM" == mem_id), None)


def _hbm(node: NodeState, view: View, mem_id: str) -> dict:
    g = _hbm_gpu(node, mem_id)
    assert g is not None
    gv = view.gpus[g.id]
    state, _ = gpu_health(node, view, g.id)
    health = "Critical" if gv.remap_failed else "Warning" if gv.remap_pending else "OK"
    if state == "StandbyOffline":
        health = "OK"
    return {
        "@odata.id": f"{SYS}/Memory/{mem_id}",
        "@odata.type": "#Memory.v1_17_0.Memory",
        "Id": mem_id,
        "Name": f"{g.id} HBM",
        "DeviceLocator": mem_id,
        "MemoryDeviceType": "HBM3",
        "MemoryType": "DRAM",
        "BaseModuleType": "Die",
        "CapacityMiB": g.hbm_gb * 1024,
        "ErrorCorrection": "SingleBitECC",
        "Manufacturer": VENDOR,
        "Location": service_label(g.id),
        "Status": status(state, health),
        "Links": {"Processors": [link(f"{SYS}/Processors/{g.id}")]},
        "Metrics": link(f"{SYS}/Memory/{mem_id}/MemoryMetrics"),
    }


def _hbm_metrics(node: NodeState, view: View, mem_id: str) -> dict:
    g = _hbm_gpu(node, mem_id)
    assert g is not None
    gv = view.gpus[g.id]
    return {
        "@odata.id": f"{SYS}/Memory/{mem_id}/MemoryMetrics",
        "@odata.type": "#MemoryMetrics.v1_7_0.MemoryMetrics",
        "Id": "MemoryMetrics",
        "Name": f"Memory Metrics for {g.id} HBM",
        "CurrentPeriod": {
            "CorrectableECCErrorCount": gv.ce,
            "UncorrectableECCErrorCount": gv.ue,
        },
        "LifeTime": {
            "CorrectableECCErrorCount": gv.ce_agg,
            "UncorrectableECCErrorCount": gv.ue_agg,
        },
        "HealthData": {
            "AlarmTrips": {
                "CorrectableECCError": gv.ce > 0,
                "UncorrectableECCError": gv.ue > 0,
                "AddressParityError": False,
                "SpareBlock": gv.remap_failed,
                "Temperature": False,
            }
        },
        "Oem": {
            "Sandbox": {
                "RowRemapping": {
                    "CorrectableRows": g.remapped_ce,
                    "UncorrectableRows": g.remapped_ue,
                    "Pending": gv.remap_pending,
                    "Failure": gv.remap_failed,
                }
            }
        },
    }


def _ue_count(node: NodeState, slot: str) -> int:
    return sum(
        1
        for f in node.faults
        if f.type == "mem_ecc_errors"
        and f.target == slot
        and f.id in node.sim.ue_done
        and not f.resolved
    )


def memory(node: NodeState, view: View, slot: str) -> dict | None:
    if _hbm_gpu(node, slot):
        return _hbm(node, view, slot)
    d = next((x for x in node.system.memory if x.loc == slot), None)
    if d is None:
        return None
    sock, ch = hwerrors.mem_location(slot)
    state, health = mem_health(node, view)[slot]
    n = node.system.memory.index(d)
    return {
        "@odata.id": f"{SYS}/Memory/{slot}",
        "@odata.type": "#Memory.v1_17_0.Memory",
        "Id": slot,
        "Name": f"Memory {slot}",
        "DeviceLocator": slot,
        "MemoryDeviceType": "LPDDR5_SDRAM",
        "MemoryType": "DRAM",
        "BaseModuleType": "Die",
        "CapacityMiB": d.size_gb * 1024,
        "OperatingSpeedMhz": d.speed_mts,
        "AllowedSpeedsMHz": [d.speed_mts],
        "DataWidthBits": 64,
        "BusWidthBits": 80,
        "RankCount": 1,
        "ErrorCorrection": "MultiBitECC",
        "Manufacturer": VENDOR,
        "PartNumber": f"SBX-LP5X-{d.size_gb}G",
        "SerialNumber": f"SBXM{0x51A000 + n:08X}",
        "MemoryLocation": {"Socket": sock, "MemoryController": 0, "Channel": ch},
        "Location": service_label(slot),
        "Status": status(state, health),
        "Metrics": link(f"{SYS}/Memory/{slot}/MemoryMetrics"),
    }


def memory_metrics(node: NodeState, view: View, slot: str) -> dict | None:
    if _hbm_gpu(node, slot):
        return _hbm_metrics(node, view, slot)
    if slot not in {d.loc for d in node.system.memory}:
        return None
    ce = view.ecc.get(slot, 0)
    ue = _ue_count(node, slot)
    return {
        "@odata.id": f"{SYS}/Memory/{slot}/MemoryMetrics",
        "@odata.type": "#MemoryMetrics.v1_7_0.MemoryMetrics",
        "Id": "MemoryMetrics",
        "Name": f"Memory Metrics for {slot}",
        "CurrentPeriod": {"CorrectableECCErrorCount": ce, "UncorrectableECCErrorCount": 0},
        "LifeTime": {"CorrectableECCErrorCount": ce, "UncorrectableECCErrorCount": ue},
        "HealthData": {
            "AlarmTrips": {
                "CorrectableECCError": ce > 0,
                "UncorrectableECCError": ue > 0,
                "AddressParityError": False,
                "SpareBlock": False,
                "Temperature": False,
            }
        },
    }


_DEVICE_CLASS = {
    0x01: "MassStorageController",
    0x02: "NetworkController",
    0x03: "DisplayController",
    0x06: "Bridge",
    0x0C: "SerialBusController",
}


def pcie_devices(view: View) -> dict:
    return collection(
        f"{SYS}/PCIeDevices",
        "PCIeDeviceCollection.PCIeDeviceCollection",
        "PCIe Device Collection",
        [f"{SYS}/PCIeDevices/{k}" for k in pcie_groups(view)],
    )


def pcie_device(view: View, dev_id: str) -> dict | None:
    fns = pcie_groups(view).get(dev_id)
    if not fns:
        return None
    first = fns[0]
    state, health = pcie_health(fns)
    out = {
        "@odata.id": f"{SYS}/PCIeDevices/{dev_id}",
        "@odata.type": "#PCIeDevice.v1_14_0.PCIeDevice",
        "Id": dev_id,
        "Name": first.name,
        "Manufacturer": VENDOR,
        "Model": first.name.removeprefix("Sandbox "),
        "DeviceType": "MultiFunction" if len(fns) > 1 else "SingleFunction",
        "Status": status(state, health),
        "PCIeFunctions": link(f"{SYS}/PCIeDevices/{dev_id}/PCIeFunctions"),
    }
    if first.link:
        ln = first.link
        out["PCIeInterface"] = {
            "PCIeType": _gen(ln.sta_speed_gts),
            "MaxPCIeType": _gen(ln.cap_speed_gts),
            "LanesInUse": 0 if first.fell_off else ln.sta_width,
            "MaxLanes": ln.cap_width,
        }
    if first.slot:
        out["Slot"] = {"Lanes": first.link.cap_width if first.link else 0,
                       "Location": service_label(first.slot)}  # fmt: skip
    return out


def pcie_functions(view: View, dev_id: str) -> dict | None:
    fns = pcie_groups(view).get(dev_id)
    if not fns:
        return None
    base = f"{SYS}/PCIeDevices/{dev_id}/PCIeFunctions"
    return collection(
        base,
        "PCIeFunctionCollection.PCIeFunctionCollection",
        "PCIe Function Collection",
        [f"{base}/{int(f.bdf[-1])}" for f in fns],
    )


def pcie_function(view: View, dev_id: str, fn: str) -> dict | None:
    fns = pcie_groups(view).get(dev_id) or []
    f = next((x for x in fns if x.bdf[-1] == fn), None)
    if f is None:
        return None
    gone = f.fell_off  # config reads come back all ones
    return {
        "@odata.id": f"{SYS}/PCIeDevices/{dev_id}/PCIeFunctions/{fn}",
        "@odata.type": "#PCIeFunction.v1_5_0.PCIeFunction",
        "Id": fn,
        "Name": f"{f.name} function {fn}",
        "FunctionId": int(fn),
        "FunctionType": "Physical",
        "VendorId": "0xffff" if gone else f"{f.vendor_id:#06x}",
        "DeviceId": "0xffff" if gone else f"{f.device_id:#06x}",
        "ClassCode": "0xffffff" if gone else f"{f.class_code:#08x}",
        "DeviceClass": _DEVICE_CLASS.get(f.class_code >> 16, "Other"),
        "Status": status(*pcie_health([f])),
        "Links": {"PCIeDevice": link(f"{SYS}/PCIeDevices/{dev_id}")},
    }


def storage_collection() -> dict:
    return collection(
        f"{SYS}/Storage", "StorageCollection.StorageCollection", "Storage Collection",
        [f"{SYS}/Storage/1"],
    )  # fmt: skip


def _drive_status(view: View) -> tuple[str, str]:
    if view.nvme_dropped:
        return "UnavailableOffline", "Critical"
    return "Enabled", "OK"


def storage(view: View) -> dict:
    state, health = _drive_status(view)
    return {
        "@odata.id": f"{SYS}/Storage/1",
        "@odata.type": "#Storage.v1_15_0.Storage",
        "Id": "1",
        "Name": "NVMe Storage",
        "Status": status("Enabled", health),
        "Drives@odata.count": 1,
        "Drives": [link(f"{SYS}/Storage/1/Drives/0")],
    }


def drive(view: View) -> dict:
    state, health = _drive_status(view)
    return {
        "@odata.id": f"{SYS}/Storage/1/Drives/0",
        "@odata.type": "#Drive.v1_17_0.Drive",
        "Id": "0",
        "Name": "NVMe0",
        "Manufacturer": VENDOR,
        "Model": hwerrors.NVME_MODEL,
        "SerialNumber": hwerrors.NVME_SN,
        "Revision": firmware.installed(view.node, "NVME"),
        "CapacityBytes": hwerrors.NVME_BYTES,
        "BlockSizeBytes": 512,
        "Protocol": "NVMe",
        "MediaType": "SSD",
        "PredictedMediaLifeLeftPercent": 97,
        "Location": service_label("SLOT1"),
        "Status": status(state, health),
        "Links": {"PCIeFunctions": [link(f"{SYS}/PCIeDevices/SLOT1/PCIeFunctions/0")]},
    }


# chassis

_UNITS = {"C": "Cel", "V": "V", "W": "W", "A": "A", "L/min": "L/min", "kPa": "kPa"}
_READING_TYPE = {
    SensorKind.TEMPERATURE: "Temperature",
    SensorKind.VOLTAGE: "Voltage",
    SensorKind.POWER: "Power",
    SensorKind.CURRENT: "Current",
    SensorKind.FLOW: "LiquidFlowLPM",
    SensorKind.PRESSURE: "PressurekPa",
}
_THRESHOLDS = {
    "lower_nr": "LowerFatal",
    "lower_c": "LowerCritical",
    "lower_nc": "LowerCaution",
    "upper_nc": "UpperCaution",
    "upper_c": "UpperCritical",
    "upper_nr": "UpperFatal",
}


def _context(sensor: Sensor) -> str:
    sid, ent = sensor.id, sensor.entity
    special = {
        "inlet_temp": "Intake",
        "outlet_temp": "Exhaust",
        "coolant_in_temp": "LiquidInlet",
        "coolant_p_in": "LiquidInlet",
        "coolant_out_temp": "LiquidOutlet",
        "coolant_p_out": "LiquidOutlet",
        "coolant_flow": "Chassis",
        "chipset_temp": "Chipset",
        "vbat": "Battery",
    }
    if sid in special:
        return special[sid]
    if "vr" in sid or "vcore" in sid or "vddq" in sid:
        return "VoltageRegulator"
    if ent.endswith("_MEM"):
        return "Memory"
    if ent.startswith("CPU"):
        return "CPU"
    if ent.startswith("PSU"):
        return "PowerSupply"
    return {"SLOT1": "StorageDevice", "SLOT2": "NetworkingDevice", "SLOT3": "StorageDevice",
            "RISER1": "Board"}.get(ent, "SystemBoard")  # fmt: skip


def sensor_health(st: str) -> tuple[str, str | None]:
    if st == "ns":
        return "StandbyOffline", None
    if st == "fail":
        return "UnavailableOffline", "Critical"
    if st.startswith("nc"):
        return "Enabled", "Warning"
    if st.startswith(("c_", "nr")):
        return "Enabled", "Critical"
    return "Enabled", "OK"


def chassis(node: NodeState, view: View) -> dict:
    s = node.system
    identify = s.identify_forced or bool(s.identify_until and s.identify_until > view.now)
    return {
        "@odata.id": CHASSIS,
        "@odata.type": "#Chassis.v1_25_0.Chassis",
        "Id": "1",
        "Name": node.chassis.model,
        "ChassisType": "RackMount",
        "Manufacturer": VENDOR,
        "Model": node.chassis.model,
        "SerialNumber": s.serial,
        "AssetTag": node.manager.asset_tag,
        "PowerState": s.power_state.value,
        "LocationIndicatorActive": identify,
        "PhysicalSecurity": {"IntrusionSensor": node.chassis.intrusion},
        "Status": status(health=chassis_health(node, view)),
        "Sensors": link(f"{CHASSIS}/Sensors"),
        "PowerSubsystem": link(f"{CHASSIS}/PowerSubsystem"),
        "ThermalSubsystem": link(f"{CHASSIS}/ThermalSubsystem"),
        "Links": {"ComputerSystems": [link(SYS)], "ManagedBy": [link(MGR)]},
    }


def chassis_health(node: NodeState, view: View) -> str:
    hs = [sensor_health(r.status)[1] for r in view.readings.values()]
    hs += [psu_health(view, p.id)[1] for p in node.chassis.psus]
    hs += [leak_state(st)[1] for st in view.leaks.values()]
    return worst(*hs)


def sensors(node: NodeState) -> dict:
    return collection(
        f"{CHASSIS}/Sensors",
        "SensorCollection.SensorCollection",
        "Sensors",
        [f"{CHASSIS}/Sensors/{s.id}" for s in node.chassis.sensors],
    )


def sensor(node: NodeState, view: View, sid: str) -> dict | None:
    sn = next((s for s in node.chassis.sensors if s.id == sid), None)
    if sn is None:
        return None
    r = view.reading(sid)
    state, health = sensor_health(r.status)
    thresholds = {
        name: {"Reading": getattr(sn.thresholds, attr)}
        for attr, name in _THRESHOLDS.items()
        if getattr(sn.thresholds, attr) is not None
    }
    return {
        "@odata.id": f"{CHASSIS}/Sensors/{sid}",
        "@odata.type": "#Sensor.v1_9_0.Sensor",
        "Id": sid,
        "Name": sn.name,
        "Reading": None if r.value is None else round(r.value, 3),
        "ReadingUnits": _UNITS.get(sn.unit, sn.unit),
        "ReadingType": _READING_TYPE[sn.kind],
        "PhysicalContext": _context(sn),
        "Thresholds": thresholds,
        "Status": status(state, health),
    }


def psu_health(view: View, psu_id: str) -> tuple[str, str]:
    p = next(p for p in view.node.chassis.psus if p.id == psu_id)
    if not p.present:
        return "Absent", "OK"
    if psu_id in view.psu_updating:
        return "Updating", "OK"
    if not p.ac_present or psu_id in view.psu_failed:
        return "Enabled", "Critical"
    if psu_id in view.psu_warn:
        return "Enabled", "Warning"
    return "Enabled", "OK"


def power_subsystem(node: NodeState, view: View) -> dict:
    ok = not view.psu_off
    psus = [f"{CHASSIS}/PowerSubsystem/PowerSupplies/{p.id}" for p in node.chassis.psus]
    return {
        "@odata.id": f"{CHASSIS}/PowerSubsystem",
        "@odata.type": "#PowerSubsystem.v1_1_0.PowerSubsystem",
        "Id": "PowerSubsystem",
        "Name": "Power Subsystem",
        "CapacityWatts": max((p.capacity_w for p in node.chassis.psus), default=0),
        "Status": status(health="OK" if ok else "Critical"),
        "PowerSupplyRedundancy": [
            {
                "RedundancyType": "Failover",
                "MaxSupportedInGroup": len(psus),
                "MinNeededInGroup": 1,
                "RedundancyGroup": [link(p) for p in psus],
                "Status": status(health="OK" if ok else "Critical"),
            }
        ],
        "PowerSupplies": link(f"{CHASSIS}/PowerSubsystem/PowerSupplies"),
    }


def power_supplies(node: NodeState) -> dict:
    return collection(
        f"{CHASSIS}/PowerSubsystem/PowerSupplies",
        "PowerSupplyCollection.PowerSupplyCollection",
        "Power Supply Collection",
        [f"{CHASSIS}/PowerSubsystem/PowerSupplies/{p.id}" for p in node.chassis.psus],
    )


def power_supply(node: NodeState, view: View, psu_id: str) -> dict | None:
    p = next((x for x in view.node.chassis.psus if x.id == psu_id), None)
    if p is None:
        return None
    base = f"{CHASSIS}/PowerSubsystem/PowerSupplies/{p.id}"
    n = int(p.id[-1])
    return {
        "@odata.id": base,
        "@odata.type": "#PowerSupply.v1_5_0.PowerSupply",
        "Id": p.id,
        "Name": p.name,
        "Manufacturer": VENDOR,
        "Model": p.model,
        "SerialNumber": f"SBXPS{n:07d}",
        "FirmwareVersion": firmware.installed(node, p.id),
        "PowerCapacityWatts": p.capacity_w,
        "PowerSupplyType": "AC",
        "InputNominalVoltageType": "AC200To240V",
        "LineInputStatus": "Normal" if p.ac_present else "LossOfInput",
        "HotPluggable": p.hotswap,
        "Location": service_label(p.id),
        "Status": status(*psu_health(view, p.id)),
        "Metrics": link(f"{base}/Metrics"),
    }


def power_supply_metrics(node: NodeState, view: View, psu_id: str) -> dict | None:
    p = next((x for x in node.chassis.psus if x.id == psu_id), None)
    if p is None:
        return None
    pre = p.id.lower()

    def rd(sid: str, scale: float = 1.0) -> dict:
        r = view.readings.get(f"{pre}_{sid}")
        val = None if r is None or r.value is None else round(r.value * scale, 2)
        return {"Reading": val, "DataSourceUri": f"{CHASSIS}/Sensors/{pre}_{sid}"}

    out_w = rd("pin", 0.94)
    out_w.pop("DataSourceUri")
    return {
        "@odata.id": f"{CHASSIS}/PowerSubsystem/PowerSupplies/{p.id}/Metrics",
        "@odata.type": "#PowerSupplyMetrics.v1_1_0.PowerSupplyMetrics",
        "Id": "Metrics",
        "Name": f"{p.name} Metrics",
        "InputVoltage": rd("vin"),
        "InputPowerWatts": rd("pin"),
        "OutputPowerWatts": out_w,
        "RailCurrentAmps": [rd("iout")],
        "TemperatureCelsius": rd("temp"),
        "Status": status(*psu_health(view, p.id)),
    }


def leak_state(st: str) -> tuple[str | None, str | None]:
    """leak sensor reading -> (DetectorState, Health)"""
    return {
        "dry": ("OK", "OK"),
        "wet": ("Critical", "Critical"),
        "open": (None, "Warning"),
        "fail": (None, "Warning"),
    }.get(st, (None, None))


def leak_id(name: str) -> str:
    return name.replace(" ", "_")


def thermal_subsystem(view: View) -> dict:
    return {
        "@odata.id": f"{CHASSIS}/ThermalSubsystem",
        "@odata.type": "#ThermalSubsystem.v1_3_0.ThermalSubsystem",
        "Id": "ThermalSubsystem",
        "Name": "Thermal Subsystem",
        "Status": status(health=worst(*(leak_state(s)[1] for s in view.leaks.values()))),
        "LeakDetection": link(f"{CHASSIS}/ThermalSubsystem/LeakDetection"),
    }


def leak_detection(node: NodeState, view: View) -> dict:
    return {
        "@odata.id": f"{CHASSIS}/ThermalSubsystem/LeakDetection",
        "@odata.type": "#LeakDetection.v1_0_0.LeakDetection",
        "Id": "LeakDetection",
        "Name": "Leak Detection",
        "Status": status(health=worst(*(leak_state(s)[1] for s in view.leaks.values()))),
        "LeakDetectors": link(f"{CHASSIS}/ThermalSubsystem/LeakDetection/LeakDetectors"),
    }


def leak_detectors(node: NodeState) -> dict:
    base = f"{CHASSIS}/ThermalSubsystem/LeakDetection/LeakDetectors"
    return collection(
        base,
        "LeakDetectorCollection.LeakDetectorCollection",
        "Leak Detectors",
        [f"{base}/{leak_id(ls.name)}" for ls in node.chassis.cooling.leak_sensors],
    )


def leak_detector(node: NodeState, view: View, det_id: str) -> dict | None:
    ls = next((x for x in node.chassis.cooling.leak_sensors if leak_id(x.name) == det_id), None)
    if ls is None:
        return None
    st = view.leaks.get(ls.name, "ns")
    det, health = leak_state(st)
    state = {"ns": "StandbyOffline", "open": "UnavailableOffline", "fail": "UnavailableOffline"}
    return {
        "@odata.id": f"{CHASSIS}/ThermalSubsystem/LeakDetection/LeakDetectors/{det_id}",
        "@odata.type": "#LeakDetector.v1_0_0.LeakDetector",
        "Id": det_id,
        "Name": ls.name,
        "LeakDetectorType": "Moisture",
        "DetectorState": det,
        "Location": service_label(ls.watches),
        "Status": status(state.get(st, "Enabled"), health),
    }


# managers

ROLE = {"ADMINISTRATOR": "Administrator", "OPERATOR": "Operator", "USER": "ReadOnly"}


def manager(node: NodeState, view: View) -> dict:
    m = node.manager
    now = view.now + timedelta(seconds=m.sel_time_offset_s)
    return {
        "@odata.id": MGR,
        "@odata.type": "#Manager.v1_19_0.Manager",
        "Id": "1",
        "Name": m.model,
        "ManagerType": "BMC",
        "Manufacturer": VENDOR,
        "Model": m.model,
        "FirmwareVersion": m.firmware_version,
        "UUID": m.guid,
        "DateTime": now.isoformat(timespec="seconds"),
        "DateTimeLocalOffset": "+00:00",
        "PowerState": "On",
        "LastResetTime": m.booted_at.isoformat(timespec="seconds") if m.booted_at else None,
        "Status": status(),
        "SerialConsole": {
            "ServiceEnabled": m.sol_enabled,
            "MaxConcurrentSessions": 1,
            "ConnectTypesSupported": ["IPMI"],
        },
        "EthernetInterfaces": link(f"{MGR}/EthernetInterfaces"),
        "NetworkProtocol": link(f"{MGR}/NetworkProtocol"),
        "LogServices": link(f"{MGR}/LogServices"),
        "Links": {"ManagerForServers": [link(SYS)], "ManagerForChassis": [link(CHASSIS)]},
        "Actions": {
            "#Manager.Reset": {
                "target": f"{MGR}/Actions/Manager.Reset",
                "ResetType@Redfish.AllowableValues": ["GracefulRestart", "ForceRestart"],
            }
        },
    }


def network_protocol(node: NodeState) -> dict:
    return {
        "@odata.id": f"{MGR}/NetworkProtocol",
        "@odata.type": "#ManagerNetworkProtocol.v1_9_0.ManagerNetworkProtocol",
        "Id": "NetworkProtocol",
        "Name": "Manager Network Protocol",
        "HostName": f"{node.node_id}-bmc",
        "HTTP": {"ProtocolEnabled": True, "Port": 80},
        "HTTPS": {"ProtocolEnabled": True, "Port": 443},
        "IPMI": {"ProtocolEnabled": node.manager.lan_access, "Port": 623},
        "SSH": {"ProtocolEnabled": False, "Port": 22},
        "NTP": {"ProtocolEnabled": False},
        "Status": status(),
    }


def ethernet_interfaces() -> dict:
    return collection(
        f"{MGR}/EthernetInterfaces",
        "EthernetInterfaceCollection.EthernetInterfaceCollection",
        "Ethernet Network Interface Collection",
        [f"{MGR}/EthernetInterfaces/eth0"],
    )


def ethernet_interface(node: NodeState) -> dict:
    m = node.manager
    addr = {
        "Address": m.ip_address,
        "SubnetMask": m.netmask,
        "Gateway": m.gateway,
        "AddressOrigin": "Static" if m.ip_source == "static" else "DHCP",
    }
    return {
        "@odata.id": f"{MGR}/EthernetInterfaces/eth0",
        "@odata.type": "#EthernetInterface.v1_9_0.EthernetInterface",
        "Id": "eth0",
        "Name": "Manager Ethernet Interface",
        "HostName": f"{node.node_id}-bmc",
        "MACAddress": m.mac_address,
        "PermanentMACAddress": m.mac_address,
        "SpeedMbps": 1000,
        "FullDuplex": True,
        "LinkStatus": "LinkUp",
        "InterfaceEnabled": True,
        "IPv4Addresses": [addr],
        "IPv4StaticAddresses": [addr] if m.ip_source == "static" else [],
        "VLAN": {"VLANEnable": m.vlan_id is not None, "VLANId": m.vlan_id or 0},
        "Status": status(),
    }


LOGS = {
    "SEL": ("System Event Log", "SEL"),
    "Journal": ("BMC Journal", "Event"),
    "UpdateHistory": ("Firmware Update History", "Event"),
}
LOG_SOURCE = {"SEL": LogName.SEL, "Journal": LogName.EVENT, "UpdateHistory": LogName.FWHISTORY}


def log_services() -> dict:
    return collection(
        f"{MGR}/LogServices",
        "LogServiceCollection.LogServiceCollection",
        "Log Service Collection",
        [f"{MGR}/LogServices/{k}" for k in LOGS],
    )


def log_service(node: NodeState, view: View, log_id: str) -> dict | None:
    if log_id not in LOGS:
        return None
    name, kind = LOGS[log_id]
    out = {
        "@odata.id": f"{MGR}/LogServices/{log_id}",
        "@odata.type": "#LogService.v1_5_0.LogService",
        "Id": log_id,
        "Name": name,
        "ServiceEnabled": True,
        "LogEntryType": kind,
        "MaxNumberOfRecords": {"SEL": 3639, "UpdateHistory": 500}.get(log_id, 10000),
        "OverWritePolicy": "WrapsWhenFull",
        "DateTime": view.now.isoformat(timespec="seconds"),
        "Entries": link(f"{MGR}/LogServices/{log_id}/Entries"),
        "Status": status(),
    }
    if log_id == "SEL":
        out["Actions"] = {
            "#LogService.ClearLog": {"target": f"{MGR}/LogServices/SEL/Actions/LogService.ClearLog"}
        }
    return out


# IPMI sensor type names in the SEL -> Redfish SensorType values
_SENSOR_TYPE = {
    "Temperature": "Temperature",
    "Voltage": "Voltage",
    "Current": "Current",
    "Power Supply": "Power Supply / Converter",
    "Power Unit": "PowerUnit",
    "Cooling Device": "CoolingDevice",
    "Processor": "Processor",
    "Memory": "Memory",
    "System Firmware Progress": "System Firmware Progress",
    "Event Logging Disabled": "Event Logging Disabled",
    "System Boot Initiated": "SystemBoot/Restart",
    "OS Boot": "BaseOSBoot/InstallationStatus",
    "OS Critical Stop": "OS Stop/Shutdown",
    "Watchdog 2": "Watchdog",
    "Management Subsystem Health": "Management Subsystem Health",
    "Version Change": "VersionChange",
    "Critical Interrupt": "CriticalInterrupt",
}


def sel_message(e: LogEntry) -> str:
    # "Power Unit: power on" from sensor Host Power -> "Host Power: power on"
    msg = e.message
    for prefix in (e.sensor, e.sensor_type):
        if prefix and msg.startswith(f"{prefix}: "):
            msg = msg[len(prefix) + 2 :]
            break
    return f"{e.sensor}: {msg}" if e.sensor else msg


def log_entry(node: NodeState, log_id: str, e: LogEntry, number: int | None = None) -> dict:
    created = e.ts
    if log_id == "SEL":
        created = e.ts + timedelta(seconds=node.manager.sel_time_offset_s)
    out = {
        "@odata.id": f"{MGR}/LogServices/{log_id}/Entries/{e.id}",
        "@odata.type": "#LogEntry.v1_15_0.LogEntry",
        "Id": str(e.id),
        "Name": f"Log Entry {e.id}",
        "EntryType": LOGS[log_id][1],
        "Created": _iso(created),
        "Severity": e.severity.value,
        "Message": sel_message(e) if log_id == "SEL" else e.message,
    }
    if log_id == "SEL":
        out["SensorType"] = _SENSOR_TYPE.get(e.sensor_type or "", "Other Units-based Sensor")
        out["EntryCode"] = "Deassert" if e.direction == "Deasserted" else "Assert"
        if number is not None:
            out["SensorNumber"] = number
    return out


def _iso(ts: datetime) -> str:
    return ts.isoformat(timespec="seconds")


# sessions and accounts


def session_service() -> dict:
    return {
        "@odata.id": f"{V1}/SessionService",
        "@odata.type": "#SessionService.v1_1_9.SessionService",
        "Id": "SessionService",
        "Name": "Session Service",
        "ServiceEnabled": True,
        "SessionTimeout": 1800,
        "Sessions": link(f"{V1}/SessionService/Sessions"),
        "Status": status(),
    }


def session_resource(sid: str, user: str) -> dict:
    return {
        "@odata.id": f"{V1}/SessionService/Sessions/{sid}",
        "@odata.type": "#Session.v1_7_0.Session",
        "Id": sid,
        "Name": "User Session",
        "UserName": user,
        "SessionType": "Redfish",
    }


def account_service() -> dict:
    return {
        "@odata.id": f"{V1}/AccountService",
        "@odata.type": "#AccountService.v1_13_0.AccountService",
        "Id": "AccountService",
        "Name": "Account Service",
        "ServiceEnabled": True,
        "MinPasswordLength": 1,
        "MaxPasswordLength": 20,
        "Accounts": link(f"{V1}/AccountService/Accounts"),
        "Status": status(),
    }


def accounts(node: NodeState) -> dict:
    return collection(
        f"{V1}/AccountService/Accounts",
        "ManagerAccountCollection.ManagerAccountCollection",
        "Accounts Collection",
        [f"{V1}/AccountService/Accounts/{u.id}" for u in node.manager.users if u.name],
    )


def account(node: NodeState, uid: str) -> dict | None:
    u = next((x for x in node.manager.users if str(x.id) == uid and x.name), None)
    if u is None:
        return None
    return {
        "@odata.id": f"{V1}/AccountService/Accounts/{u.id}",
        "@odata.type": "#ManagerAccount.v1_10_0.ManagerAccount",
        "Id": str(u.id),
        "Name": "User Account",
        "UserName": u.name,
        "RoleId": ROLE.get(u.privilege, "NoAccess"),
        "Enabled": u.enabled,
        "Locked": False,
        "Password": None,
        "AccountTypes": ["Redfish", "IPMI"],
    }


# events

EVENTS = f"{V1}/EventService"


def event_service() -> dict:
    return {
        "@odata.id": EVENTS,
        "@odata.type": "#EventService.v1_10_0.EventService",
        "Id": "EventService",
        "Name": "Event Service",
        "ServiceEnabled": True,
        "DeliveryRetryAttempts": 3,
        "DeliveryRetryIntervalSeconds": 30,
        "EventFormatTypes": ["Event"],
        "RegistryPrefixes": ["ResourceEvent", "Base"],
        "Status": status(),
        "Subscriptions": link(f"{EVENTS}/Subscriptions"),
        "Actions": {
            "#EventService.SubmitTestEvent": {
                "target": f"{EVENTS}/Actions/EventService.SubmitTestEvent"
            }
        },
    }


def event_destination(sid: str, sub: dict) -> dict:
    health = "OK" if sub["failures"] == 0 else "Warning"
    return {
        "@odata.id": f"{EVENTS}/Subscriptions/{sid}",
        "@odata.type": "#EventDestination.v1_13_0.EventDestination",
        "Id": sid,
        "Name": f"Event Subscription {sid}",
        "Destination": sub["Destination"],
        "Context": sub["Context"],
        "Protocol": "Redfish",
        "SubscriptionType": "RedfishEvent",
        "EventFormatType": "Event",
        "DeliveryRetryPolicy": "RetryForever",
        "Status": status("Enabled", health),
    }
