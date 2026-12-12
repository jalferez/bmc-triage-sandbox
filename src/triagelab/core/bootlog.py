"""Log entries for BMC start, host power on and OS boot.

dmesg is generated from the current state, so hardware changes (like a
downgraded link) show up on the next boot.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from triagelab.core.models import LogEntry, LogName, NodeState, PcieDevice, Severity


def _dmesg(boot_at: datetime, offset_s: float, msg: str, level: str = "info") -> LogEntry:
    sev = {"err": Severity.CRITICAL, "warn": Severity.WARNING}.get(level, Severity.OK)
    return LogEntry(
        log=LogName.DMESG,
        ts=boot_at + timedelta(seconds=offset_s),
        severity=sev,
        message=msg,
        data={"level": level},
    )


def _link_str(d: PcieDevice) -> str:
    assert d.link is not None
    return f"{d.link.sta_speed_gts:g} GT/s PCIe x{d.link.sta_width} link"


def bmc_start_entries(node: NodeState, at: datetime) -> list[LogEntry]:
    fw = node.manager.firmware_version
    return [
        LogEntry(
            log=LogName.SEL,
            ts=at,
            message="Management controller firmware started",
            sensor="BMC FW",
            sensor_type="Management Subsystem Health",
            direction="Asserted",
            data={"firmware": fw},
        ),
        LogEntry(
            log=LogName.EVENT,
            ts=at,
            message=f"BMC started, firmware version {fw}",
        ),
    ]


def host_power_on_entries(at: datetime) -> list[LogEntry]:
    return [
        LogEntry(
            log=LogName.SEL,
            ts=at,
            message="Power Unit: power on",
            sensor="Host Power",
            sensor_type="Power Unit",
            direction="Deasserted",
            data={"event": "power_off_down"},
        ),
        LogEntry(
            log=LogName.SEL,
            ts=at + timedelta(seconds=1),
            message="System boot initiated",
            sensor="Boot Status",
            sensor_type="System Boot Initiated",
            direction="Asserted",
        ),
    ]


def os_boot_dmesg(node: NodeState, boot_at: datetime) -> list[LogEntry]:
    s = node.system
    out: list[LogEntry] = []
    t = 0.0

    def add(msg: str, level: str = "info", dt: float = 0.000731) -> None:
        nonlocal t
        t += dt
        out.append(_dmesg(boot_at, t, msg, level))

    add(f"Linux version {s.os_name.split()[-1]} (builder@sandbox) #1 SMP", dt=0.0)
    add("Command line: BOOT_IMAGE=/vmlinuz root=/dev/nvme0n1p2 ro quiet")
    add(f"DMI: {s.model}, BIOS {s.bios_version}")
    total_gb = sum(d.size_gb for d in s.dimms if d.present)
    add(f"Memory: {total_gb * 1024 * 1024}K/{total_gb * 1024 * 1024}K available")
    ncpu = sum(c.cores for c in s.cpus)
    add(f"smpboot: Allowing {ncpu} CPUs, 0 hotplug CPUs", dt=0.012)
    add(f"smp: Brought up {len(s.cpus)} nodes, {ncpu} CPUs", dt=0.21)
    for c in s.cpus:
        add(f"{c.id.lower()}: {c.model}", dt=0.0004)
    add("ACPI: PCI Root Bridge [PCI0] (domain 0000 [bus 00-ff])", dt=0.31)

    for d in node.pcie.devices:
        kind = {"host_bridge": "Host bridge", "root_port": "PCI bridge"}.get(d.kind, "device")
        add(
            f"pci {d.bdf}: [{d.vendor_id:04x}:{d.device_id:04x}] type "
            f"{'01' if d.kind == 'root_port' else '00'} class {d.class_code:#08x} ({kind})",
            dt=0.0011,
        )
    for d in node.pcie.devices:
        if d.kind == "endpoint" and d.link is not None:
            add(
                f"pci {d.bdf}: {d.link.sta_speed_gts * d.link.sta_width * 0.985:.3f} "
                f"Gb/s available PCIe bandwidth ({_link_str(d)})",
                dt=0.0009,
            )

    add("pcieport 0000:00:1c.0: AER: enabled with IRQ 24", dt=0.42)
    add("EDAC MC0: Giving out device to module sbx_edac controller SBX_MC: DEV mc0 (POLLED)")

    drivers = {
        "sbxnic": "sbxnic {bdf}: Sandbox NX-100 network driver 3.2.0, link up",
        "nvme": "nvme nvme0: pci function {bdf}, 1 namespace(s), 3.84 TB",
        "sbxraid": "sbxraid {bdf}: controller ready, 8 ports, firmware 7.1.4",
        "sbxvga": "sbxvga {bdf}: framebuffer 1024x768 enabled",
    }
    for d in node.pcie.devices:
        if d.driver in drivers:
            add(drivers[d.driver].format(bdf=d.bdf), dt=0.15)

    add("systemd[1]: Detected architecture x86-64.", dt=1.8)
    add("systemd[1]: Reached target Multi-User System.", dt=4.2)
    return out
