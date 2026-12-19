"""Log lines for hardware errors, in the formats Linux and the BMC really use.

The wording and layout follow the upstream Linux kernel (EDAC, MCE, APEI/BERT,
nvme, ext4) and the IPMI spec's event types, so what you learn reading these
carries over to a real box. Every number in them (addresses, serials, TSC
values, sectors) is made up.
"""

from __future__ import annotations

import random

# the one NVMe drive, as nvme-cli and Redfish both report it
NVME_SN = "SBX4N0A13579"
NVME_MODEL = "Sandbox NV-4 3.84TB"
NVME_BYTES = 3_840_755_982_336

# memory


def mem_location(loc: str) -> tuple[int, int]:
    """CPU1_MEM2 -> (socket 1, channel 2)."""
    cpu, mem = loc.split("_")
    return int(cpu.removeprefix("CPU")), int(mem.removeprefix("MEM"))


def module_of(loc: str) -> str:
    """The part you'd actually replace: the CPU's compute module, memory included."""
    return f"CPU{mem_location(loc)[0]}_MODULE"


def edac_label(loc: str) -> str:
    return loc  # the firmware's SMBIOS locator, which ghes_edac reports as is


def _rng(*parts: object) -> random.Random:
    return random.Random(":".join(str(p) for p in parts))


def ce_line(slot: str, count: int, seq: int) -> str:
    """One EDAC corrected error report (the kernel batches them, hence the count)."""
    sock, ch = mem_location(slot)
    r = _rng(slot, seq)
    page = 0x1D3C000 + r.randrange(0x4000)
    off = r.randrange(0x40) * 0x40
    row, col, bank = r.randrange(0x10000), r.randrange(0x400) * 8, r.randrange(16)
    return (
        f"EDAC MC{sock}: {count} CE {edac_label(slot)} on {edac_label(slot)} "
        f"(node:{sock} card:0 module:{ch} rank:0 bank:{bank} row:{row} col:{col} "
        f"page:{page:#x} offset:{off:#x} grain:64 syndrome:0x0 - APEI location: "
        f"node:{sock} card:0 module:{ch} rank:0 bank:{bank} row:{row} col:{col} "
        f"status(0x0000000000000400): Storage error in DRAM memory)"
    )


MCE_LOGGED = "mce: [Hardware Error]: Machine check events logged"


def _addr(slot: str) -> int:
    return 0x1D3C0F2A40 + _rng(slot).randrange(0x100000) * 0x40


def panic_lines(slot: str, epoch: int) -> list[tuple[str, str]]:
    """A fatal uncorrected memory error: what's on the console as the kernel dies."""
    sock, _ = mem_location(slot)
    cpu = sock * 32
    return [
        (
            "emerg",
            f"mce: [Hardware Error]: CPU {cpu}: Machine Check Exception: 5 Bank 13: "
            "be00000000800090",
        ),
        (
            "emerg",
            "mce: [Hardware Error]: RIP !INEXACT! 10:<ffffffff8a2b1c3e> {clear_page_erms+0xe/0x20}",
        ),
        (
            "emerg",
            f"mce: [Hardware Error]: TSC 3a5f1c2d8e94 ADDR {_addr(slot):x} MISC 9001c0010a086",
        ),
        (
            "emerg",
            f"mce: [Hardware Error]: PROCESSOR 0:806f8 TIME {epoch} SOCKET {sock} "
            f"APIC {cpu * 2:x} microcode 2b000590",
        ),
        ("emerg", "mce: [Hardware Error]: Run the above through 'mcelog --ascii'"),
        ("emerg", "mce: [Hardware Error]: Machine check: Processor context corrupt"),
        ("emerg", "Kernel panic - not syncing: Fatal machine check"),
    ]


def bert_lines(slot: str) -> list[tuple[str, str]]:
    """Next boot: firmware hands the kernel the error record from the crash."""
    sock, ch = mem_location(slot)
    r = _rng(slot, "bert")
    return [
        ("err", "BERT: Error records from previous boot:"),
        ("err", "[Hardware Error]: event severity: fatal"),
        ("err", "[Hardware Error]:  Error 0, type: fatal"),
        ("err", "[Hardware Error]:   section_type: memory error"),
        ("err", f"[Hardware Error]:   physical_address: 0x{_addr(slot):016x}"),
        (
            "err",
            f"[Hardware Error]:   node:{sock} card:0 module:{ch} rank:0 bank:{r.randrange(16)} "
            f"row:{r.randrange(65536)} column:{r.randrange(1024)}",
        ),
        ("err", "[Hardware Error]:   error_type: 3, multi-bit ECC"),
    ]


# nvme


def nvme_drop_lines(
    bdf: str, ctrl: str = "nvme0", seed: object = 0
) -> list[tuple[float, str, str]]:
    """(seconds before the drop is complete, level, message). The drive stops
    answering, the 30 s I/O timeout fires, the reset fails, the block device
    goes away and ext4 on the root partition gives up."""
    r = _rng(bdf, seed)
    tag, qid = r.randrange(1, 1024), r.randrange(1, 32)
    sector = r.randrange(1_000_000, 900_000_000)
    disk = f"{ctrl}n1"
    return [
        (-4.0, "warn", f"nvme {ctrl}: I/O {tag} QID {qid} timeout, aborting"),
        (-3.9, "warn", f"nvme {ctrl}: I/O {tag} QID {qid} timeout, reset controller"),
        (
            -3.0,
            "warn",
            f"nvme {ctrl}: controller is down; will reset: CSTS=0xffffffff, PCI_STATUS=0xffff",
        ),
        (-3.0, "warn", f"nvme {ctrl}: Does your device have a faulty power saving mode enabled?"),
        (
            -3.0,
            "warn",
            f'nvme {ctrl}: Try "nvme_core.default_ps_max_latency_us=0 pcie_aspm=off" '
            "and report a bug",
        ),
        (-2.0, "info", f"nvme 0000:{bdf[5:]}: enabling device (0000 -> 0002)"),
        (-1.9, "warn", f"nvme {ctrl}: Disabling device after reset failure: -19"),
        (-1.9, "info", f"{disk}: detected capacity change from 7501476528 to 0"),
        (
            -1.8,
            "err",
            f"I/O error, dev {disk}, sector {sector} op 0x1:(WRITE) flags 0x800 "
            "phys_seg 1 prio class 2",
        ),
        (
            -1.8,
            "err",
            f"EXT4-fs warning (device {disk}p2): ext4_end_bio:343: I/O error 10 "
            f"writing to inode 2883593 starting block {sector // 8})",
        ),
        (
            -1.7,
            "err",
            f"Buffer I/O error on dev {disk}p2, logical block {sector // 8}, lost async page write",
        ),
        (
            -1.0,
            "crit",
            f"EXT4-fs error (device {disk}p2): __ext4_find_entry:1683: inode #2: "
            "comm systemd-journal: reading directory lblock 0",
        ),
        (-1.0, "err", f"EXT4-fs (device {disk}p2): I/O error while writing superblock"),
        (0.0, "crit", f"EXT4-fs (device {disk}p2): Remounting filesystem read-only"),
    ]


# fatal PCIe errors


def pcie_fatal_lines(
    port: str, dev: str, driver: str, ids: tuple[int, int], port_ids: tuple[int, int], link: bool
) -> list[tuple[str, str]]:
    """The kernel's last words on a fatal PCIe error. link=True: the link itself
    failed (reported by the root port), otherwise the card did something fatal."""
    if link:
        who, src, drv = port, port, "pcieport"
        typ, status, bit = "Data Link Layer, (Receiver ID)", 0x00000020, "[ 5] SDES"
        vid, did = port_ids
    else:
        who, src, drv = dev, dev, driver
        typ, status, bit = "Transaction Layer, (Requester ID)", 0x00004000, "[14] CmpltTO"
        vid, did = ids
    out = [
        ("crit", f"pcieport {port}: AER: Uncorrected (Fatal) error received: {src}"),
        ("crit", f"{drv} {who}: AER: PCIe Bus Error: severity=Uncorrected (Fatal), type={typ}"),
        (
            "crit",
            f"{drv} {who}: AER:   device [{vid:04x}:{did:04x}] error status/mask="
            f"{status:08x}/00400000",
        ),
        ("crit", f"{drv} {who}: AER:    {bit:<26}(First)"),
    ]
    if link:
        out.append(("err", f"pcieport {port}: pciehp: Slot(2): Link Down"))
    out += [
        ("emerg", "{1}[Hardware Error]: Hardware error from APEI Generic Hardware Error Source: 0"),
        ("emerg", "{1}[Hardware Error]: event severity: fatal"),
        ("emerg", "Kernel panic - not syncing: Fatal hardware error!"),
    ]
    return out


def pcie_warning_lines(port: str, dev: str, driver: str, link: bool) -> list[tuple[str, str]]:
    """Correctable errors that show up in the minute before it goes fatal."""
    if link:
        return [
            ("warn", f"pcieport {port}: AER: Corrected error message received from {port}"),
            (
                "warn",
                f"pcieport {port}: PCIe Bus Error: severity=Corrected, "
                "type=Data Link Layer, (Transmitter ID)",
            ),
            ("warn", f"pcieport {port}:    [ 7] BadDLLP"),
            ("warn", f"pcieport {port}:    [12] Timeout"),
        ]
    return [
        ("warn", f"pcieport {port}: AER: Corrected error message received from {dev}"),
        (
            "warn",
            f"{driver} {dev}: PCIe Bus Error: severity=Corrected, "
            "type=Physical Layer, (Receiver ID)",
        ),
        ("warn", f"{driver} {dev}:    [ 0] RxErr"),
    ]


def pcie_bert_lines(bdf: str, ids: tuple[int, int], cls: int, slot: str, link: bool):
    port_type = "4, root port" if link else "0, PCIe end point"
    status = 0x00000020 if link else 0x00004000
    return [
        ("err", "BERT: Error records from previous boot:"),
        ("err", "[Hardware Error]: event severity: fatal"),
        ("err", "[Hardware Error]:  Error 0, type: fatal"),
        ("err", "[Hardware Error]:   section_type: PCIe error"),
        ("err", f"[Hardware Error]:   port_type: {port_type}"),
        ("err", "[Hardware Error]:   version: 3.0"),
        ("err", "[Hardware Error]:   command: 0x0547, status: 0x4010"),
        ("err", f"[Hardware Error]:   device_id: {bdf}"),
        ("err", f"[Hardware Error]:   slot: {slot.removeprefix('SLOT')}"),
        ("err", f"[Hardware Error]:   vendor_id: 0x{ids[0]:04x}, device_id: 0x{ids[1]:04x}"),
        ("err", f"[Hardware Error]:   class_code: {cls:06x}"),
        (
            "err",
            f"[Hardware Error]:   aer_uncor_status: 0x{status:08x}, aer_uncor_mask: 0x00400000",
        ),
    ]
