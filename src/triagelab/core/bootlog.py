"""Log entries for BMC start, host power on and OS boot.

dmesg is generated from the current state, so hardware changes (like a
downgraded link) show up on the next boot.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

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


def _gbps(speed_gts: float, width: int) -> float:
    # 128b/130b encoding for 8 GT/s and up, 8b/10b below
    eff = 128 / 130 if speed_gts >= 8 else 0.8
    return speed_gts * width * eff


def _link_str(d: PcieDevice) -> str:
    assert d.link is not None
    return f"{d.link.sta_speed_gts:g} GT/s PCIe x{d.link.sta_width} link"


RTC_RESET = datetime(2025, 1, 1, tzinfo=UTC)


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
    ] + [
        journal(at - timedelta(seconds=BMC_SERVICES_BEFORE_UP_S - i), unit, pid, msg)
        for i, (unit, pid, msg) in enumerate(BMC_SERVICE_JOURNAL)
    ]


# (unit, pid, message) written to the BMC journal on every BMC boot
BMC_SERVICE_JOURNAL = [
    ("systemd", 1, "Started Journal Service."),
    ("sbx-statemgr", 288, "BMC state: Ready"),
    ("sbx-sensord", 412, "monitoring 54 sensors on i2c-1 to i2c-7 and PECI"),
    ("sbx-coold", 398, "cooling manager started: direct liquid cooling, no fans"),
    ("sbx-leakd", 405, "leak detection armed, 6 channels, response: power-off after 20s"),
    ("sbx-seld", 301, "SEL logger started"),
    ("sbx-ipmid", 455, "listening on KCS and LAN (623/udp)"),
    ("sbx-redfishd", 470, "Redfish service listening on 443/tcp"),
]
BMC_SERVICES_BEFORE_UP_S = 8


def journal(ts: datetime, unit: str, pid: int, msg: str, sev: Severity = Severity.OK) -> LogEntry:
    return LogEntry(
        log=LogName.JOURNAL, ts=ts, message=msg, severity=sev, data={"unit": unit, "pid": pid}
    )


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
    add("Command line: BOOT_IMAGE=/vmlinuz root=/dev/nvme0n1p2 ro console=ttyS0,115200")
    add(f"DMI: {s.model}, BIOS {s.bios_version}")
    total_gb = sum(d.size_gb for d in s.memory if d.present)
    add(f"Memory: {total_gb * 1024 * 1024}K/{total_gb * 1024 * 1024}K available")
    ncpu = sum(c.cores for c in s.cpus) * (2 if s.firmware.hyperthreading else 1)
    add(f"smpboot: Allowing {ncpu} CPUs, 0 hotplug CPUs", dt=0.012)
    add(f"smp: Brought up {len(s.cpus)} nodes, {ncpu} CPUs", dt=0.21)
    for c in s.cpus:
        add(f"{c.id.lower()}: {c.model}", dt=0.0004)
    add("ACPI: PCI Root Bridge [PCI0] (domain 0000 [bus 00-ff])", dt=0.31)
    # the clock comes from the board RTC, which a dead CMOS battery resets
    clock = RTC_RESET if s.rtc_lost else boot_at
    add(
        f"rtc_cmos 00:01: setting system clock to {clock:%Y-%m-%dT%H:%M:%S} UTC "
        f"({int(clock.timestamp())})",
        dt=0.05,
    )

    for d in node.pcie.devices:
        kind = {"host_bridge": "Host bridge", "root_port": "PCI bridge"}.get(d.kind, "device")
        add(
            f"pci {d.bdf}: [{d.vendor_id:04x}:{d.device_id:04x}] type "
            f"{'01' if d.kind == 'root_port' else '00'} class {d.class_code:#08x} ({kind})",
            dt=0.0011,
        )
    for d in node.pcie.devices:
        if d.kind == "endpoint" and d.link is not None:
            ln = d.link
            bw = _gbps(ln.sta_speed_gts, ln.sta_width)
            msg = f"pci {d.bdf}: {bw:.3f} Gb/s available PCIe bandwidth"
            if (ln.sta_speed_gts, ln.sta_width) < (ln.cap_speed_gts, ln.cap_width):
                msg += (
                    f", limited by {_link_str(d)} at {d.parent}"
                    f" (capable of {_gbps(ln.cap_speed_gts, ln.cap_width):.3f} Gb/s with "
                    f"{ln.cap_speed_gts:g} GT/s PCIe x{ln.cap_width} link)"
                )
            else:
                msg = msg.replace("bandwidth", f"bandwidth ({_link_str(d)})")
            add(msg, dt=0.0009)

    add("pcieport 0000:00:1c.0: AER: enabled with IRQ 24", dt=0.42)
    add("EDAC MC0: Giving out device to module sbx_edac controller SBX_MC: DEV mc0 (POLLED)")

    drivers = {
        "sbxnic": "sbxnic {bdf}: Sandbox NX-100 network driver 3.2.0, firmware {nic}, link up",
        "nvme": "nvme nvme0: pci function {bdf}, 1 namespace(s), 3.84 TB",
        "sbxraid": "sbxraid {bdf}: controller ready, 8 ports, firmware 7.1.4",
        "sbxvga": "sbxvga {bdf}: framebuffer 1024x768 enabled",
        "xhci_hcd": "xhci_hcd {bdf}: xHCI Host Controller, USB 3.2, 4 ports",
    }
    for d in node.pcie.devices:
        if d.driver in drivers:
            nic = node.updates.installed.get("NIC", "")
            add(drivers[d.driver].format(bdf=d.bdf, nic=nic), dt=0.15)

    if node.system.gpus:
        gpu_fw = node.updates.installed.get("GPU", "")
        add(f"sbxgpu: Sandbox GPU driver 2.4.1, {len(node.system.gpus)} GPUs", dt=0.2)
        for g in node.system.gpus:
            dev = next(d for d in node.pcie.devices if d.slot == g.slot and d.kind == "endpoint")
            ln = dev.link
            speed = f", PCIe {ln.sta_speed_gts:g} GT/s x{ln.sta_width}" if ln else ""
            add(
                f"sbxgpu {dev.bdf}: {g.id}: {g.model.removeprefix('Sandbox ')}, "
                f"{g.hbm_gb} GB HBM3, firmware {gpu_fw}{speed}",
                dt=0.31,
            )
            if any(f.target == g.id for f in node.active_faults("hbm_remap_failure")):
                add(
                    f"sbxgpu {dev.bdf}: {g.id}: HBM row remapping failure on record, "
                    "this GPU should be replaced",
                    "warn",
                    dt=0.001,
                )
    add("usb 1-2: new SuperSpeed USB device, product: SBX-TOOLS", dt=0.4)
    add("sd 0:0:0:0: [sda] 62521344 512-byte logical blocks: (32.0 GB/29.8 GiB)", dt=0.2)
    add("systemd[1]: Detected architecture x86-64.", dt=1.2)
    if s.rtc_lost:
        add("systemd[1]: System time before build time, advancing clock.", "warn", dt=0.001)
    add("systemd[1]: Reached target Multi-User System.", dt=4.2)
    return out
