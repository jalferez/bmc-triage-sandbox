"""What scrolls by on the serial consoles when the BMC or the host boots.

Each line has a time offset (seconds from the start of that boot) so the
console can play it back in real time. The text is built from the node state,
so broken hardware shows up in the boot output.
"""

from __future__ import annotations

from datetime import timedelta

from triagelab.core import bootlog
from triagelab.core.actions import loader_present
from triagelab.core.derive import BMC_REBOOT_S, FW_STOP_S, OS_BOOT_OFFSET_S, derive
from triagelab.core.faults import parse_i2c_target
from triagelab.core.models import NodeState

Line = tuple[float, str]

BMC_HOSTNAME = "node01-bmc"
HOST_HOSTNAME = "node01"
KERNEL_START_S = 3.2

# i2c driver name per device model, and what it prints when it binds
_I2C_DRIVERS = {
    "SBX-VMON12": ("sbx-vmon", "voltage monitor, 12 channels"),
    "SBX-PS3200-PMBUS": ("sbx-pmbus", "PMBus PSU, SBX-PS3200"),
    "SBX-GPU-SMB": ("sbx-gpumon", "GPU management controller (temps, power, HBM errors)"),
    "SBX-TMP-A": ("sbx-tmp", "temperature sensor"),
    "SBX-EE256": ("at24", "256 byte EEPROM, read-only"),
    "SBX-LEAK6": ("sbx-leak", "leak detection controller, 6 rope inputs"),
    "SBX-CLM": ("sbx-clm", "coolant loop monitor (flow, pressure, temperature)"),
    "SBX-VR12-PMBUS": ("sbx-pmbus", "PMBus CPU voltage regulator"),
    "SBX-RTC": ("rtc-sbx", "real-time clock"),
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
        "Cooling Manager",
        "Leak Detection",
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
        "[  OK  ] Stopped Cooling Manager.",
        "[  OK  ] Reached target Reboot.",
        "reboot: Restarting system",
    ]


POST_KEYS_LINE = "Press <F2> or <DEL> for Setup, <F11> for Boot Manager, <F12> for Network Boot"


def attempt_lines(node: NodeState, num: int) -> list[str]:
    """What the boot manager prints when it tries one boot option."""
    opt = node.system.firmware.option(num)
    if opt is None:
        return [f"Boot{num:04X} not found"]
    if opt.kind == "pxe":
        ver = "IPv6" if "v6" in opt.desc else "IPv4"
        return [
            f">>Start PXE over {ver} on NX-100 Port 0.",
            "  Station IP address is 0.0.0.0",
            "  PXE-E16: No valid offer received.",
            f"Boot Failed: {opt.desc}",
        ]
    if opt.kind == "shell":
        return [f"Booting `{opt.desc}'"]
    if opt.kind == "usb":
        if loader_present(node, opt):
            return [f"Booting `{opt.desc}'"]
        return [f"Boot Failed: {opt.desc} (no \\EFI\\BOOT\\BOOTX64.EFI on the media)"]
    if loader_present(node, opt):
        return [f"Booting `{opt.desc}'"]
    return [f"Boot Failed: {opt.desc} ({opt.file} not found)"]


def os_lines(node: NodeState, start_s: float) -> list[Line]:
    """Boot loader + kernel + userspace, starting `start_s` seconds after power on."""
    s = node.system
    assert s.power_on_at is not None
    boot_at = s.power_on_at + timedelta(seconds=start_s + (OS_BOOT_OFFSET_S - FW_STOP_S))
    final = derive(node, boot_at + timedelta(seconds=12))
    out: list[Line] = [
        (start_s + 0.3, "Loading Linux 6.8.0-sbx ..."),
        (start_s + 0.9, "Loading initial ramdisk ..."),
        (start_s + 1.4, ""),
    ]
    k0 = start_s + (OS_BOOT_OFFSET_S - FW_STOP_S)
    for e in bootlog.os_boot_dmesg(final.node, boot_at):
        off = (e.ts - s.power_on_at).total_seconds()
        out.append((off, f"[{off - k0:12.6f}] {e.message}"))
    end = k0 + 12.0
    out += [
        (end - 3.0, ""),
        (end - 3.0, "[  OK  ] Started SSH server."),
        (end - 2.0, "[  OK  ] Reached target Multi-User System."),
        (end, ""),
        (end, f"{s.os_name} {HOST_HOSTNAME} ttyS0"),
        (end, ""),
    ]
    return out


def host_boot_lines(node: NodeState) -> tuple[list[Line], str]:
    """Returns (lines, where it ends up). Needs the host powered on.

    where: "login" (OS up), "stalled" (POST hung), or the firmware screen it
    stops in: "setup", "bootmgr", "shell", "noboot".
    """
    s = node.system
    assert s.power_on_at is not None
    final = derive(node, s.power_on_at + timedelta(seconds=FW_STOP_S - 1))
    stalled = final.post_stalled
    bad_mem = {f.target for f in node.active_faults("mem_training_failure")}

    out: list[Line] = [
        (0.2, ""),
        (0.2, f"{s.bios_version}"),
        (0.3, f"{s.model}   Serial: {s.serial}"),
        (0.4, ""),
        *([(0.5, f"!! {s.post_notice}"), (0.5, "")] if s.post_notice else []),
        (0.6, POST_KEYS_LINE),
        (0.6, "(no F-keys? s = Setup, b = Boot Manager, n = Network Boot)"),
        (0.7, ""),
    ]
    for i, c in enumerate(s.cpus):
        out.append((1.0 + i * 0.4, f"{c.id}: {c.model}"))
    out.append((4.0, ""))
    out.append((4.0, "Memory training..."))
    t = 4.5
    for d in s.memory:
        t += 0.8
        if stalled and d.loc in bad_mem:
            out.append((t, f"  {d.loc:<9} {d.size_gb}GB {d.speed_mts} MT/s ....... FAILED"))
        else:
            out.append((t, f"  {d.loc:<9} {d.size_gb}GB {d.speed_mts} MT/s ....... OK"))
    if stalled:
        out += [
            (t + 1.0, ""),
            (t + 1.0, f"!! Memory training failed. POST code {final.post_code:#04x}"),
            (t + 1.1, "!! System halted."),
        ]
        return out, "stalled"

    total = sum(d.size_gb for d in s.memory if d.present)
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
    out.append((FW_STOP_S - 0.2, ""))

    t = FW_STOP_S
    if s.fw_stop in ("setup", "bootmgr") and not s.boot_attempts:
        label = "Setup" if s.fw_stop == "setup" else "Boot Manager"
        out.append((t, f"Entering {label} ..."))
        return out, s.fw_stop
    dev = s.current_boot_device
    if dev in ("cdrom", "floppy"):
        out.append((t, f"Boot override {dev.upper()}: no such device, using BootOrder"))
    elif dev in ("safe", "diag"):
        out.append((t, f"Boot override: {dev} mode requested, not supported on this board"))
    for num in s.boot_attempts:
        for line in attempt_lines(node, num):
            t += 0.15
            out.append((t, line))
    if s.fw_stop == "noboot":
        out += [
            (t + 0.3, ""),
            (t + 0.3, "No bootable option or device was found."),
            (t + 0.4, "Press any key to enter Setup."),
        ]
        return out, "noboot"
    if s.fw_stop == "shell":
        return out, "shell"
    out += os_lines(node, FW_STOP_S + s.os_delay_s)
    return out, "login"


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
