"""What scrolls by on the serial consoles when the BMC or the host boots.

Each line has a time offset (seconds from the start of that boot) so the
console can play it back in real time. The text is built from the node state,
so broken hardware shows up in the boot output.
"""

from __future__ import annotations

from datetime import timedelta

from triagelab.core import bootlog
from triagelab.core.derive import BMC_REBOOT_S, OS_BOOT_OFFSET_S, derive
from triagelab.core.faults import parse_i2c_target
from triagelab.core.models import NodeState

Line = tuple[float, str]

BMC_HOSTNAME = "node01-bmc"
HOST_HOSTNAME = "node01"
KERNEL_START_S = 3.2

# i2c driver name per device model, and what it prints when it binds
_I2C_DRIVERS = {
    "SBX-VMON8": ("sbx-vmon", "voltage monitor, 8 channels"),
    "SBX-PS1200-PMBUS": ("sbx-pmbus", "PMBus PSU, SBX-PS1200"),
    "SBX-TMP-A": ("sbx-tmp", "temperature sensor"),
    "SBX-EE256": ("at24", "256 byte EEPROM, read-only"),
    "SBX-FANCTL6": ("sbx-fanctl", "fan controller, 6 channels"),
}


def _k(t: float) -> str:
    # kernel style timestamp, kernel time starts at KERNEL_START_S
    return f"[{max(0.0, t - KERNEL_START_S):12.6f}]"


def bmc_boot_lines(node: NodeState) -> list[Line]:
    m = node.manager
    dead = {parse_i2c_target(f.target) for f in node.active_faults("i2c_device_dead")}
    out: list[Line] = [
        (0.0, ""),
        (0.0, "SBX-Boot 2024.04 (Sandbox BMC bootloader)"),
        (0.1, ""),
        (0.2, "SoC:   Sandbox BMC SoC rev B"),
        (0.3, "DRAM:  1 GiB"),
        (0.6, "SPI:   flash 64 MiB, image A active"),
        (0.9, "Net:   eth0: link up, 1000 Mbps full duplex"),
        (1.4, "Hit any key to stop autoboot:  0"),
        (2.4, "Loading kernel from SPI flash at 0x20100000 ... OK"),
        (2.9, "Verifying checksum ... OK"),
        (3.1, "Starting kernel ..."),
        (3.2, ""),
    ]
    t = KERNEL_START_S

    def k(dt: float, msg: str) -> None:
        nonlocal t
        t += dt
        out.append((t, f"{_k(t)} {msg}"))

    k(0.0, "Booting Linux on physical CPU 0x0")
    k(0.0, "Linux version 6.6.0-sbx-bmc (builder@sandbox) #1 SMP")
    k(0.0, "Machine model: Sandbox BMC rev B")
    k(0.0, "Memory: 1003212K/1048576K available")
    k(0.21, "sbx-wdt 1e785000.watchdog: watchdog armed, timeout 60s")
    k(0.18, "spi-nor spi0.0: 64 MiB flash, 2 partitions")

    for bus in node.i2c.buses:
        if bus.owner.value != "bmc":
            continue
        k(0.05, f"i2c i2c-{bus.id}: {bus.name}: registered, {bus.speed_khz} kHz")
        for dev in bus.devices:
            drv, desc = _I2C_DRIVERS.get(dev.model, ("i2c-dev", "generic device"))
            name = f"{drv} {bus.id}-{dev.addr:04x}"
            if (bus.id, dev.addr) in dead:
                k(0.31, f"{name}: probe failed: no ACK from device (-6)")
                k(0.0, f"{drv}: probe of {bus.id}-{dev.addr:04x} failed with error -6")
            else:
                k(0.04, f"{name}: {desc}")

    k(0.4, f"sbx-eth eth0: MAC {m.mac_address}, link up 1Gbps full duplex")
    k(0.3, "sbx-kcs 1e789024.kcs: KCS channel 3 ready for host")
    k(0.2, "sbx-uart: ttyS4 at MMIO 0x1e784000, host SOL bridge enabled")
    k(0.9, "Run /sbin/init as init process")
    t = 7.5
    out.append((t, ""))
    out.append((t, "Welcome to Sandbox BMC Linux!"))
    out.append((t, ""))
    services = [
        "Journal Service",
        "Network Configuration",
        "BMC State Manager",
        "Sensor Monitor",
        "Fan Control",
        "Host Power Control",
        "SEL Logger",
        "IPMI Daemon",
        "Redfish Service",
        "SSH Server",
    ]
    step = (BMC_REBOOT_S - 2 - t) / len(services)
    for svc in services:
        t += step
        out.append((t, f"[  OK  ] Started {svc}."))
    out.append((BMC_REBOOT_S - 1, "[  OK  ] Reached target Multi-User System."))
    out.append((BMC_REBOOT_S, ""))
    out.append((BMC_REBOOT_S, f"Sandbox BMC {m.firmware_version} {BMC_HOSTNAME} ttyS4"))
    out.append((BMC_REBOOT_S, ""))
    return out


def bmc_shutdown_lines() -> list[str]:
    return [
        "",
        "Broadcast message from root@node01-bmc (pts/0):",
        "",
        "The system is going down for reboot NOW!",
        "",
        "[  OK  ] Stopped Redfish Service.",
        "[  OK  ] Stopped IPMI Daemon.",
        "[  OK  ] Stopped Sensor Monitor.",
        "[  OK  ] Stopped Fan Control.",
        "[  OK  ] Reached target Reboot.",
        "reboot: Restarting system",
    ]


def host_boot_lines(node: NodeState) -> tuple[list[Line], bool]:
    """Returns (lines, stalled). Needs the host powered on."""
    s = node.system
    assert s.power_on_at is not None
    final = derive(node, s.power_on_at + timedelta(seconds=40))
    stalled = final.post_stalled
    bad_dimms = {f.target for f in node.active_faults("dimm_training_failure")}

    out: list[Line] = [
        (0.2, ""),
        (0.2, f"{s.bios_version}"),
        (0.3, f"{s.model}   Serial: {s.serial}"),
        (0.4, ""),
    ]
    for i, c in enumerate(s.cpus):
        out.append((1.0 + i * 0.4, f"{c.id}: {c.model}"))
    out.append((4.0, ""))
    out.append((4.0, "Memory training..."))
    t = 4.5
    for d in s.dimms:
        t += 0.8
        if stalled and d.slot in bad_dimms:
            out.append((t, f"  {d.slot:<8} {d.size_gb}GB {d.speed_mts} MT/s ....... FAILED"))
        else:
            out.append((t, f"  {d.slot:<8} {d.size_gb}GB {d.speed_mts} MT/s ....... OK"))
    if stalled:
        out += [
            (t + 1.0, ""),
            (t + 1.0, f"!! Memory training failed. POST code {final.post_code:#04x}"),
            (t + 1.1, "!! System halted."),
        ]
        return out, True

    total = sum(d.size_gb for d in s.dimms if d.present)
    out.append((11.5, f"Total memory: {total} GB"))
    out.append((12.0, ""))
    out.append((12.0, "PCIe devices:"))
    t = 12.5
    for d in final.node.pcie.devices:
        if d.slot and d.link and d.bdf.endswith(".0"):
            t += 0.7
            name = d.name.removeprefix("Sandbox ")
            gen = {2.5: 1, 5.0: 2, 8.0: 3, 16.0: 4, 32.0: 5}.get(d.link.sta_speed_gts, "?")
            out.append((t, f"  {d.slot:<6} {name:<38} Gen{gen} x{d.link.sta_width}"))
    out.append((16.5, ""))
    dev = s.current_boot_device
    if dev == "pxe":
        out += [
            (16.6, "Booting from network (PXE) on NX-100 port 0 ..."),
            (16.7, "  DHCP ...... no offer received"),
            (16.8, "  PXE boot failed, falling back to the next boot device"),
        ]
    elif dev in ("cdrom", "floppy"):
        out.append((16.7, f"Booting from {dev.upper()} ... no bootable media, trying next device"))
    elif dev == "bios":
        out.append((16.7, "Boot override: BIOS Setup requested (no keyboard), continuing boot"))
    elif dev in ("safe", "diag"):
        out.append((16.7, f"Boot override: {dev} mode requested, not supported on this board"))
    out.append((17.0, "Booting from NVMe0 ..."))
    out.append((OS_BOOT_OFFSET_S - 0.2, ""))

    for e in bootlog.os_boot_dmesg(final.node, s.power_on_at + timedelta(seconds=OS_BOOT_OFFSET_S)):
        off = (e.ts - s.power_on_at).total_seconds()
        kt = off - OS_BOOT_OFFSET_S
        out.append((off, f"[{kt:12.6f}] {e.message}"))
    out += [
        (27.0, ""),
        (27.0, "[  OK  ] Started SSH server."),
        (28.0, "[  OK  ] Reached target Multi-User System."),
        (30.0, ""),
        (30.0, f"{s.os_name} {HOST_HOSTNAME} ttyS0"),
        (30.0, ""),
    ]
    return out, False


def host_shutdown_lines(reboot: bool) -> list[str]:
    last = "reboot: Restarting system" if reboot else "reboot: Power down"
    return [
        "",
        "[  OK  ] Stopped target Multi-User System.",
        "[  OK  ] Stopped SSH server.",
        "         Unmounting /home...",
        "[  OK  ] Unmounted /home.",
        "[  OK  ] Reached target System Shutdown.",
        last,
    ]
