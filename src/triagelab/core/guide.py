"""The beginner's side of the lab: a map of the node and where to look first.

Nothing here knows about faults. It describes how the box is wired and how
people usually triage it, so it's safe to read in the middle of a ticket.
"""

from __future__ import annotations

from dataclasses import dataclass

from triagelab.core.actions import CMOS_BATTERY, hw_targets
from triagelab.core.models import NodeState

# ---------------------------------------------------------------- the map

_BUS_PARTS = {
    "voltage_monitor": "voltages",
    "psu1": "PSU1",
    "psu2": "PSU2 (PMBus)",
    "fru_psu1": "",
    "fru_psu2": "",
    "riser1_temp": "RISER1 temp",
    "fru_riser1": "RISER1 FRU",
    "inlet_temp": "inlet temp",
    "outlet_temp": "outlet temp",
    "fru_board": "FRONT_IO_BOARD",
    "cpu0_vr": "CPU0 VR",
    "cpu1_vr": "CPU1 VR",
    "leak_detect": "6 leak sensors",
    "coolant_monitor": "coolant monitor",
    "fru_mainboard": "board FRU",
    "rtc": "clock",
    "gpu0_mgmt": "GPU0-GPU3 mgmt",
    "gpu1_mgmt": "",
    "gpu2_mgmt": "",
    "gpu3_mgmt": "",
}


def _short(name: str) -> str:
    """Sandbox NX-100 2-Port 100GbE Adapter -> NX-100 2-Port 100GbE Adapter, trimmed."""
    name = name.removeprefix("Sandbox ")
    return name if len(name) <= 24 else name[:23].rstrip() + "."


def node_map(node: NodeState) -> list[str]:
    """The whole node as text: two computers, how they talk, what hangs off each."""
    host_on = node.system.power_state.value == "On"
    W = 39  # inside width of each box
    left = [
        f" BMC  node01-bmc     [{node.manager.state.value}]",
        " small computer on STANDBY power:",
        " runs whenever the cords are in,",
        " even with the host off",
        "",
        " remembers: SEL (event log),",
        "   journal, sensors, firmware",
        " tools: ipmitool, i2cdetect, i2cget,",
        "   journalctl, dmesg, curl (Redfish)",
        " lab console bmc   (admin/admin)",
    ]
    right = [
        f" HOST  node01        [{'On' if host_on else 'Off'}]",
        " the server itself, MAIN power:",
        " CPU0, CPU1, GPU0-3, memory, cards.",
        " Only runs when powered on",
        "",
        " remembers: almost nothing. dmesg",
        "   and memory errors restart at boot",
        " tools: lspci, dmesg, sbxgpu, nvme,",
        "   edac-util, efibootmgr, ipmitool",
        " lab console host  (host/host)",
    ]
    gap = {1: "<- KCS ->", 3: "<- SOL ->", 5: "-power-->", 7: "<-POST--"}
    edge = "+" + "-" * W + "+"
    out = [
        "                       node01: one box, two computers",
        "",
        " management network 192.0.2.x               your hands at the rack",
        "  | Redfish, ipmitool -I lanplus             | lab power, lab hw",
        "  v                                          v",
        f"{edge}         {edge}",
    ]
    for i, (a, b) in enumerate(zip(left, right, strict=True)):
        out.append(f"|{a:<{W}}|{gap.get(i, ''):^9}|{b:<{W}}|")
    out.append(f"{edge}         {edge}")
    out.append(f"{'  | I2C buses (wires on the board)':<{W + 11}}  | PCIe (host on only)")
    bmc_lines = []
    for bus in node.i2c.buses:
        if bus.owner != "bmc":
            continue
        names = [n for d in bus.devices if (n := _BUS_PARTS.get(d.role, d.role))]
        bmc_lines.append(f"  bus {bus.id}: {', '.join(names)}")
    pcie_lines = [
        f"  {d.slot}: {_short(d.name)} ({d.bdf[5:-2]})"
        for d in sorted(node.pcie.devices, key=lambda d: d.slot or "")
        if d.slot and d.kind == "endpoint" and d.bdf.endswith(".0")
    ]
    pcie_lines.append("  memory: CPU0_MEM0-3, CPU1_MEM0-3")
    pcie_lines.append("    (soldered, read via EDAC)")
    if node.system.gpus:
        pcie_lines.append("  GPUs: 96 GB HBM each, on the package")
        pcie_lines.append("    (read via sbxgpu), GPU fabric")
        pcie_lines.append("    links them to each other")
    for i in range(max(len(bmc_lines), len(pcie_lines))):
        a = bmc_lines[i] if i < len(bmc_lines) else ""
        b = pcie_lines[i] if i < len(pcie_lines) else ""
        out.append(f"{a:<{W + 11}}{b}")
    out += [
        "",
        "KCS   ipmitool on the host talks to the BMC through it, no network needed",
        "SOL   the host's serial console: the BMC can show it (ipmitool sol activate)",
        "power the BMC presses the host's power and reset buttons for you",
        "POST  the BMC sees the host's boot progress codes (lab status shows them)",
        "",
        "The BMC sees power, temperatures, cooling and leaks, even with the host off.",
        "It reads GPU temps and power over i2c-7, even when the host has lost a GPU.",
        "The host sees its own cards, disks, GPUs and memory errors, only while it runs.",
        "No fans: cold plates on the CPUs, the GPUs and the VRs, fed by the MANIFOLD",
        "from the rack loop through the REAR_QD. PSU1 + PSU2 share the load, either one",
        "can run it.",
        "",
        "lab map PART   one part: what it is, who sees it, how to check it",
        "lab guide      where to look first, by symptom",
    ]
    return out


# ---------------------------------------------------------------- one part


@dataclass
class PartInfo:
    what: str
    seen_by: str  # which computer can see it, and how
    check: list[str]
    hands_on: str


def part_info(node: NodeState, part: str) -> PartInfo | None:
    part = part.upper()
    targets = hw_targets(node)
    if part == "BMC":
        return PartInfo(
            "The management controller: a small computer on standby power that watches the "
            "host, keeps the event log, and lets you power the host on/off remotely.",
            "Itself. You reach it over the management network (Redfish, ipmitool -I lanplus), "
            "from the host (in-band ipmitool), or on its serial console.",
            [
                "lab status",
                "lab console bmc",
                "ipmitool mc info",
                "ipmitool lan print 1",
                "journalctl -p warning",
            ],
            "lab bmc reset reboots it. The host keeps running.",
        )
    if part == "HOST":
        return PartInfo(
            "The server itself: two CPUs, their soldered memory, the PCIe cards, the OS.",
            "Itself, once the OS is up. While it's off or stuck in POST, only the BMC and the "
            "serial console can tell you anything.",
            ["lab status", "lab console host", "dmesg --level=err,warn", "lspci", "edac-util -v"],
            "lab power on/off/restart. Parts that aren't hot-swap need it off.",
        )
    if part in ("MEMORY", "MEM") or (part.startswith("CPU") and "_MEM" in part):
        return PartInfo(
            "LPDDR5X soldered next to each CPU: CPU0_MEM0-3 and CPU1_MEM0-3. Not removable.",
            "The host sees errors as they happen (EDAC in dmesg, edac-util). The BMC logs "
            "memory events in the SEL, and the SEL survives the crash when the host doesn't.",
            [
                "ipmitool sel elist",
                "edac-util -v",
                "dmesg | grep -i edac",
                "curl ... /redfish/v1/Systems/1/Memory",
            ],
            "Nothing to reseat. lab power ac-cycle makes the board retrain memory. Bad memory "
            "means replacing the CPU's module (CPU0_MODULE / CPU1_MODULE).",
        )
    if part in ("GPU", "GPUS", "HBM") or (part.startswith("GPU") and part.endswith("_HBM")):
        return PartInfo(
            "Four GPU modules (GPU0-GPU3) on the GPU baseboard. Each has 96 GB of HBM3 "
            "stacked on the package, so the memory isn't a separate part: bad HBM means a new "
            "GPU. The GPUs talk to each other over the GPU fabric, and to the CPUs over PCIe.",
            "The HOST drives them (the sbxgpu driver): errors, row remapping, clocks, jobs. "
            "The BMC reads each GPU's temps, power and error flags over I2C bus 7, even when "
            "the host has lost one, and logs HBM errors in the SEL.",
            [
                "sbxgpu   (on the host: every GPU on one line)",
                "sbxgpu -q -i N",
                "dmesg | grep sbxgpu",
                "ipmitool sdr elist | grep GPU",
                "curl ... /redfish/v1/Systems/1/Memory/GPU0_HBM/MemoryMetrics",
            ],
            "Row remap pending: reset that GPU (sbxgpu reset -i N), no downtime. Remapping "
            "failure: replace the GPU. Not on the bus: reseat it. Too hot: its cold plate.",
        )
    if part not in targets:
        return None
    hot = targets[part]
    off = (
        "Hot-swap: you can do this with the host on."
        if hot
        else ("Not hot-swap: lab power off first, or it counts as unsafe.")
    )
    if part.startswith("SLOT"):
        dev = next((d for d in node.pcie.devices if d.slot == part and d.kind == "endpoint"), None)
        name = dev.name.removeprefix("Sandbox ") if dev else "a card"
        bdf = dev.bdf[5:-2] if dev else "?"
        return PartInfo(
            f"PCIe slot with the {name} (PCIe address {bdf}).",
            "The HOST talks to it over PCIe, so the host has to be on: lspci shows the link, "
            "dmesg shows driver and link errors. The BMC only gets a summary (Redfish "
            "PCIeDevices) and logs fatal bus errors in the SEL.",
            [
                f"lspci -vv -s {bdf}   (LnkCap = what it can do, LnkSta = what it got)",
                "dmesg --level=err,warn",
                f"curl ... /redfish/v1/Systems/1/PCIeDevices/{part}",
                "ipmitool sel elist",
            ],
            f"Reseat for a bad contact, replace for a dead card. {off}",
        )
    gpu = next((g for g in node.system.gpus if g.slot == part), None)
    if gpu is not None:
        dev = next(d for d in node.pcie.devices if d.slot == part and d.kind == "endpoint")
        return PartInfo(
            f"{gpu.model.removeprefix('Sandbox ')} module, {gpu.hbm_gb} GB HBM3 on the "
            f"package (PCIe {dev.bdf[5:-2]}, linked to {gpu.cpu}). Cooled by {part}_PLATE.",
            "The HOST talks to it over PCIe through the sbxgpu driver: if it falls off the bus "
            "the host just sees it as lost. The BMC reads its temps, power and error flags over "
            "I2C bus 7 on its own, so the BMC can still see a GPU the host lost.",
            [
                f"sbxgpu -q -i {part[-1]}",
                f"lspci -vv -s {dev.bdf[5:-2]}",
                "dmesg | grep sbxgpu",
                f"ipmitool sdr elist | grep {part}",
                f"curl ... /redfish/v1/Systems/1/Processors/{part}",
            ],
            "Row remap pending: sbxgpu reset, no part needed. Fell off the bus: reseat. "
            f"Remapping failure (no spare rows): replace. {off}",
        )
    if part.startswith("PSU"):
        return PartInfo(
            "Power supply. Two of them share the load; either one alone can run the node.",
            "The BMC reads it over PMBus (I2C bus 1): input voltage, output voltage, power, "
            "temperature, status bits. The host has no idea a PSU exists.",
            [
                "ipmitool sdr type 'Power Supply'",
                "ipmitool sdr elist | grep PSU",
                "ipmitool sel elist",
                "journalctl -u sbx-sensord",
                "curl ... /redfish/v1/Chassis/1/PowerSubsystem/PowerSupplies",
            ],
            f"Vin 0 V = no AC (cord or feed): reseat. Vin fine but the PSU is faulted: replace. "
            f"{off}",
        )
    if part.endswith("_MODULE"):
        cpu = part.removesuffix("_MODULE")
        return PartInfo(
            f"{cpu} and its soldered memory ({cpu}_MEM0-3), replaced as one part.",
            f"The host sees {cpu} and its memory directly. The BMC reads {cpu}'s temperature "
            "and power, and logs memory and CPU events in the SEL.",
            ["ipmitool sel elist", "edac-util -v", "ipmitool sdr elist | grep CPU"],
            f"Expensive: only replace it when the memory or CPU is really bad. {off}",
        )
    if part == CMOS_BATTERY:
        return PartInfo(
            "Coin cell that keeps the BIOS settings and the clock alive while the box has no "
            "power at all.",
            "The BMC reads its voltage (VBAT sensor). You only notice a dead one after the box "
            "loses AC: settings back to defaults, clock reset.",
            ["ipmitool sdr elist | grep VBAT", "host console during POST", "date (on the host)"],
            f"Replace it, then put the BIOS settings back. {off}",
        )
    cooling = {c.id: c.name for c in node.chassis.cooling.parts}
    if part.startswith("GPU") and part.endswith("_PLATE"):
        g = part.removesuffix("_PLATE")
        return PartInfo(
            f"{cooling[part]}: the cold plate on {g}, part of the liquid cooling loop.",
            f"No sensor watches the plate itself. You see it through {g}: its temperature "
            "climbs while the other GPUs stay normal, then it drops into thermal slowdown.",
            [
                f"ipmitool sdr elist | grep {g}",
                "sbxgpu   (look for SLOWDOWN)",
                "ipmitool sdr type 'Cooling Device'   (is the loop itself fine?)",
            ],
            f"One GPU hot, loop fine: its plate is clogged, replace it. {off}",
        )
    if part in cooling:
        return PartInfo(
            f"{cooling[part]}: part of the liquid cooling loop.",
            "The BMC watches the loop on I2C bus 5: coolant flow, pressure in/out, coolant "
            "temps, and six leak sensors. The host only feels it as hot, throttled CPUs.",
            [
                "ipmitool sdr type 'Cooling Device'",
                "ipmitool sel elist",
                "journalctl -u sbx-coold -u sbx-leakd",
                "curl ... /redfish/v1/Chassis/1/ThermalSubsystem/LeakDetection",
            ],
            f"A reseat fixes a connection (quick disconnect, harness), a leak or clog needs a "
            f"replacement. {off}",
        )
    chips = [
        f"{d.role.replace('_', ' ')} at i2c {b.id}:{d.addr:#04x}"
        for b in node.i2c.buses
        for d in b.devices
        if d.fru == part
    ]
    return PartInfo(
        f"Board with: {', '.join(chips) or 'nothing the BMC reads'}.",
        "The BMC reads its chips over I2C. A chip that doesn't answer shows as -- in "
        "i2cdetect and as no reading (na) in ipmitool sdr.",
        [
            f"i2cdetect -y {chips[0].split()[-1].split(':')[0]}" if chips else "i2cdetect -l",
            "ipmitool sdr elist",
            "journalctl -p warning",
        ],
        f"Reseat for a loose connector, replace for a dead chip. {off}",
    )


# ---------------------------------------------------------------- where to look first

FIRST_RULE = (
    "Whatever the symptom, start with the BMC's event log: lab console bmc, then "
    "ipmitool sel elist. The BMC runs on standby power, so it saw everything, and its log "
    "survives host crashes and reboots. Then go where the SEL points."
)


@dataclass
class Symptom:
    title: str
    start: str  # BMC or HOST, and why
    steps: list[str]
    causes: list[str]


SYMPTOMS: list[Symptom] = [
    Symptom(
        "The host is off and won't come back",
        "BMC. The host can't tell you anything while it's off.",
        [
            "lab status (is the BMC up? what's the power state?)",
            "ipmitool sel elist: what turned it off? AC lost, leak, power button?",
            "ipmitool chassis status: power state and any fault flags",
            "ipmitool sdr type 'Cooling Device': a leak blocks power-on until it's dry",
            "lab power on, then watch lab console host",
        ],
        [
            "a leak (the BMC cuts power on purpose)",
            "no AC on both PSUs",
            "someone powered it off",
            "restore policy set to stay off after a power cut",
        ],
    ),
    Symptom(
        "The host powers on but never reaches a login prompt",
        "Both: the SEL for what the BMC saw, the host console for where it stopped.",
        [
            "lab status: the POST code and boot progress tell you how far it got",
            "ipmitool sel elist: memory or POST errors",
            "lab console host: watch POST. Stops at memory training? Lands in the UEFI shell?",
            "Setup (F2/s): check the boot order. Boot Manager (F11/b): try an entry",
        ],
        [
            "memory training failure",
            "boot order or boot entries wrong",
            "BIOS settings reset to defaults",
            "boot loader missing on the disk",
        ],
    ),
    Symptom(
        "The host rebooted by itself",
        "BMC first. The host's dmesg from before the reboot is gone; the SEL isn't.",
        [
            "ipmitool sel elist: what happened right before the reset? Read upward from it",
            "Look for 'Watchdog', 'OS Critical Stop', 'Uncorrectable', 'Bus Fatal Error'",
            "Then on the host: dmesg | head -50, firmware leaves a record of the crash (BERT)",
            "edac-util -v and dmesg --level=err,warn: is it still happening now?",
        ],
        [
            "memory that went bad (correctable errors first, then a fatal one)",
            "a fatal PCIe error from a card or riser",
            "power loss",
        ],
    ),
    Symptom(
        "The host is up but something is slow or degraded",
        "HOST. It's running, so it can tell you about its own devices.",
        [
            "lspci and lspci -vv -s ADDR: compare LnkCap (can do) with LnkSta (got)",
            "dmesg --level=err,warn: link errors, driver errors, timeouts",
            "On the BMC: ipmitool sdr elist for hot CPUs (throttling) and odd readings",
            "journalctl on the BMC: is it in failsafe and capping CPU power?",
        ],
        [
            "a card trained at a lower PCIe width/speed",
            "CPUs throttling on heat",
            "the BMC capping power because a sensor stopped answering",
        ],
    ),
    Symptom(
        "An alert about power or a PSU",
        "BMC. Only the BMC can see the PSUs.",
        [
            "ipmitool sel elist: AC lost? failure? predictive failure?",
            "ipmitool sdr elist | grep PSU: Vin 0 V means no AC, a normal Vin means the PSU itself",
            "journalctl -u sbx-sensord: the PMBus status decoded",
            "Is the host still up? It should be, on the other PSU",
        ],
        ["a cord or feed (reseat)", "a failing PSU (replace, it's hot-swap)"],
    ),
    Symptom(
        "An alert about cooling, a leak or a temperature",
        "BMC. It watches the coolant loop and every temperature.",
        [
            "ipmitool sdr type 'Cooling Device': flow, pressure, every leak sensor",
            "ipmitool sel elist: which sensor, when, and did it clear?",
            "Compare: is one CPU hot or both? Is the drip tray wet too?",
            "journalctl -u sbx-coold -u sbx-leakd",
        ],
        [
            "a real leak (the tray gets wet too)",
            "a bad leak sensor cable (only one sensor)",
            "a clogged cold plate (one CPU hot)",
            "low flow at the quick disconnects (both hot)",
            "a dead temperature chip",
        ],
    ),
    Symptom(
        "You can't reach the BMC over the network",
        "HOST or the serial console: the BMC's own network is what's broken.",
        [
            "From the host: ipmitool lan print 1 (in-band, doesn't need the network)",
            "Compare IP, netmask, gateway and VLAN with what the network expects (192.0.2.0/24)",
            "lab console bmc gets you in over serial no matter what",
        ],
        ["wrong IP, netmask or VLAN after someone changed it", "DHCP vs static mix-up"],
    ),
    Symptom(
        "Disk or storage errors, read-only filesystem",
        "HOST for the details, then the SEL to see how often it happens.",
        [
            "dmesg --level=err,warn: nvme timeouts, I/O errors, remounted read-only",
            "nvme list, nvme smart-log /dev/nvme0",
            "lspci: is the drive still on the bus?",
            "Check the drive's firmware version against the release notes",
        ],
        [
            "a drive dropping off the bus",
            "a firmware bug in the drive",
            "a bad contact in the slot",
        ],
    ),
    Symptom(
        "Problems that started after a firmware update",
        "BMC. It keeps the firmware inventory and the update history.",
        [
            "curl ... /redfish/v1/UpdateService/FirmwareInventory: what's running now",
            "curl ... /redfish/v1/Managers/1/LogServices/UpdateHistory/Entries: what changed when",
            "curl http://fwrepo.lab/FAMILY/RELEASE-NOTES.txt: known issues and fixes",
            "ipmitool sel elist: 'Version Change' entries line up with when it started",
        ],
        [
            "a known bug in the new release (look for a newer one that fixes it)",
            "an update that reset settings to defaults",
        ],
    ),
    Symptom(
        "A GPU job died, a GPU is missing, or GPUs are slow",
        "HOST first (sbxgpu and dmesg), then the BMC to see what the GPU itself reported.",
        [
            "sbxgpu: is every GPU there? Any RESET NEEDED, LOST, SLOWDOWN, remap column?",
            "sbxgpu -q -i N on the odd one: ECC errors, row remapping pending/failure",
            "dmesg | grep sbxgpu: what happened, in order",
            "BMC: ipmitool sdr elist | grep GPU and ipmitool sel elist (HBM ECC entries)",
            "Lost GPU but the BMC still reads its temperature? It's alive, the PCIe link isn't",
            "All GPUs slow? Compare lspci LnkSta with LnkCap, then the GPU firmware version",
        ],
        [
            "row remap pending after an HBM error (reset the GPU)",
            "HBM out of spare rows (replace the GPU)",
            "GPU fell off the bus (reseat)",
            "clogged GPU cold plate (one GPU hot)",
            "GPU firmware bug (every GPU the same)",
        ],
    ),
]
