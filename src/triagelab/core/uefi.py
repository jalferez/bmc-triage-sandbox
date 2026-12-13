"""What the host firmware sees: block devices, file systems, device paths,
handles, SMBIOS tables and UEFI variables.

The UEFI shell, Setup, the Boot Manager and efibootmgr on the host all read
from here, so a boot option you add in one shows up in the others.

Files on the two FAT file systems come from a fixed image plus whatever was
written from the shell (stored in firmware.esp_files, so it survives reboots).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from triagelab.core.models import BootOption, NodeState, PcieDevice

GLOBAL_GUID = "8BE4DF61-93CA-11D2-AA0D-00E098032B8C"  # EFI global variable namespace
IMAGE_DATE = datetime(2025, 3, 3, 9, 0)
DELETED = "\x00deleted"
DIR = "\x00dir"
BIN = "\x00bin:"  # a copied binary: only the size is kept

ESP_GUID = "3C5E2B7A-1D4F-4A8B-9E21-6F0A1B2C3D01"
ROOT_GUID = "3C5E2B7A-1D4F-4A8B-9E21-6F0A1B2C3D02"
NVME_EUI = "00-A0-F1-00-00-00-00-01"

GRUB_CFG = """set timeout=3
set default=0

menuentry 'Sandbox Linux 6.8.0-sbx' {
    search --no-floppy --fs-uuid --set=root 5b1f2a3c-7d4e-4f10-8a2b-3c4d5e6f7a80
    linux /vmlinuz-6.8.0-sbx root=/dev/nvme0n1p2 ro console=ttyS0,115200
    initrd /initrd.img-6.8.0-sbx
}

menuentry 'UEFI Firmware Settings' {
    fwsetup
}
"""

README = """SBX-TOOLS service stick
=======================

diag\\sbxdiag.efi     hardware check (memory, PCIe links, coolant loop, BMC)
                     not signed: turn Secure Boot off in Setup to run it
scripts\\hello.nsh    first shell script, prints the mapping table
scripts\\info.nsh     collects system info (ver, smbios, pci, memmap)
scripts\\bootorder.nsh shows the boot options and the order they are tried

Run a script:   fs1:  then  scripts\\hello.nsh
Run a program:  fs1:\\diag\\sbxdiag.efi
"""

HELLO_NSH = """# my first UEFI shell script
echo -off
echo "Hello from the UEFI shell"
echo "Mapping table:"
map
"""

INFO_NSH = """# dump the basics you'd paste into a ticket
echo -off
ver
smbiosview -t 1
smbiosview -t 17
pci
memmap
"""

BOOTORDER_NSH = """echo -off
echo "Boot options in BootOrder:"
bcfg boot dump
echo "Raw BootOrder variable:"
dmpstore BootOrder
"""


@dataclass
class FileEntry:
    path: str  # with leading backslash, original case
    size: int
    content: str | None  # None for binaries
    is_dir: bool = False
    date: datetime = IMAGE_DATE

    @property
    def name(self) -> str:
        return self.path.rsplit("\\", 1)[-1]


# fs -> path -> (size, text or None)
_IMAGE: dict[str, dict[str, tuple[int, str | None]]] = {
    "fs0": {
        "\\EFI\\BOOT\\BOOTX64.EFI": (954312, None),
        "\\EFI\\BOOT\\fbx64.efi": (87064, None),
        "\\EFI\\sandbox\\shimx64.efi": (954312, None),
        "\\EFI\\sandbox\\grubx64.efi": (2412544, None),
        "\\EFI\\sandbox\\mmx64.efi": (860544, None),
        "\\EFI\\sandbox\\grub.cfg": (0, GRUB_CFG),
        "\\EFI\\sandbox\\BOOTX64.CSV": (
            0,
            "shimx64.efi,Sandbox Linux,,This is the boot entry for Sandbox Linux\n",
        ),
    },
    "fs1": {
        "\\README.TXT": (0, README),
        "\\diag\\sbxdiag.efi": (412160, None),
        "\\scripts\\hello.nsh": (0, HELLO_NSH),
        "\\scripts\\info.nsh": (0, INFO_NSH),
        "\\scripts\\bootorder.nsh": (0, BOOTORDER_NSH),
    },
}

FS_VOLUME = {"fs0": "ESP", "fs1": "SBX-TOOLS"}
FS_DEVICE = {"nvme0": "fs0", "usb0": "fs1"}
DEVICE_FS = {v: k for k, v in FS_DEVICE.items()}


def norm(path: str) -> str:
    p = path.replace("/", "\\")
    if not p.startswith("\\"):
        p = "\\" + p
    while "\\\\" in p:
        p = p.replace("\\\\", "\\")
    if len(p) > 1:
        p = p.rstrip("\\")
    return p


def _key(fs: str, path: str) -> str:
    return f"{fs}:{norm(path)}"


def entries(node: NodeState, fs: str) -> dict[str, FileEntry]:
    """Every file and directory on a file system, keyed by lower-case path."""
    out: dict[str, FileEntry] = {}

    def add_dirs(path: str, date: datetime) -> None:
        parts = path.split("\\")[1:-1]
        cur = ""
        for part in parts:
            cur += "\\" + part
            out.setdefault(cur.lower(), FileEntry(cur, 0, None, True, date))

    for path, (size, text) in _IMAGE.get(fs, {}).items():
        add_dirs(path, IMAGE_DATE)
        out[path.lower()] = FileEntry(path, size or len(text or ""), text)
    for key, text in node.system.firmware.esp_files.items():
        kfs, path = key.split(":", 1)
        if kfs != fs:
            continue
        if text == DELETED:
            gone = path.lower()
            for k in [k for k in out if k == gone or k.startswith(gone + "\\")]:
                del out[k]
            continue
        add_dirs(path, IMAGE_DATE)
        if text == DIR:
            out[path.lower()] = FileEntry(path, 0, None, True)
        elif text.startswith(BIN):
            out[path.lower()] = FileEntry(path, int(text[len(BIN) :]), None)
        else:
            out[path.lower()] = FileEntry(path, len(text), text)
    out["\\"] = FileEntry("\\", 0, None, True)
    return out


def lookup(node: NodeState, fs: str, path: str) -> FileEntry | None:
    return entries(node, fs).get(norm(path).lower())


def file_exists(node: NodeState, fs: str, path: str) -> bool:
    e = lookup(node, fs, path)
    return e is not None and not e.is_dir


def list_dir(node: NodeState, fs: str, path: str) -> list[FileEntry]:
    base = norm(path).lower()
    prefix = "\\" if base == "\\" else base + "\\"
    out = []
    for k, e in entries(node, fs).items():
        if k != "\\" and k.startswith(prefix) and "\\" not in k[len(prefix) :]:
            out.append(e)
    return sorted(out, key=lambda e: (not e.is_dir, e.name.lower()))


def write_file(node: NodeState, fs: str, path: str, text: str, append: bool = False) -> None:
    fw = node.system.firmware
    old = lookup(node, fs, path)
    if append and old and old.content is not None:
        text = old.content + text
    files = dict(fw.esp_files)
    files[_key(fs, path)] = text
    fw.esp_files = files


def write_binary(node: NodeState, fs: str, path: str, size: int) -> None:
    files = dict(node.system.firmware.esp_files)
    files[_key(fs, path)] = f"{BIN}{size}"
    node.system.firmware.esp_files = files


def make_dir(node: NodeState, fs: str, path: str) -> None:
    files = dict(node.system.firmware.esp_files)
    files[_key(fs, path)] = DIR
    node.system.firmware.esp_files = files


def delete(node: NodeState, fs: str, path: str) -> None:
    files = dict(node.system.firmware.esp_files)
    gone = norm(path).lower()
    for k in [k for k in files if k.split(":", 1)[1].lower().startswith(gone)]:
        if k.split(":", 1)[0] == fs:
            del files[k]
    files[_key(fs, path)] = DELETED
    node.system.firmware.esp_files = files


# devices and device paths


def _root_uid(node: NodeState, bus: int) -> int:
    buses = sorted({int(d.bdf[5:7], 16) for d in node.pcie.devices if d.kind != "endpoint"})
    return buses.index(bus) if bus in buses else 0


def pci_path(node: NodeState, bdf: str) -> str:
    """UEFI device path text for a PCIe function, e.g. PciRoot(0x3)/Pci(0x0,0x0)/Pci(0x0,0x0)."""
    by_bdf = {d.bdf: d for d in node.pcie.devices}
    chain: list[PcieDevice] = []
    d = by_bdf.get(bdf)
    while d is not None and d.kind != "host_bridge":
        chain.append(d)
        d = by_bdf.get(d.parent) if d.parent else None
    chain.reverse()
    if not chain:
        return "PciRoot(0x0)"
    top = chain[0]
    uid = _root_uid(node, int(top.bdf[5:7], 16))
    nodes = []
    for c in chain:
        dev, fn = c.bdf[8:10], c.bdf[11]
        nodes.append(f"Pci({int(dev, 16):#x},{int(fn, 16):#x})")
    return f"PciRoot({uid:#x})/" + "/".join(nodes)


def _bdf_for(node: NodeState, driver: str, func: str = ".0") -> str | None:
    for d in node.pcie.devices:
        if d.driver == driver and d.bdf.endswith(func):
            return d.bdf
    return None


@dataclass
class BlockDev:
    name: str  # blk0, fs0...
    alias: str
    path: str
    media: str
    desc: str
    fs: str | None = None


def nic_mac(port: int) -> str:
    return f"02005E20000{port + 1}"


def mapping(node: NodeState) -> list[BlockDev]:
    """The shell's mapping table: file systems first, then raw block devices."""
    out: list[BlockDev] = []
    nvme = _bdf_for(node, "nvme")
    usb = _bdf_for(node, "xhci_hcd")
    if nvme:
        disk = f"{pci_path(node, nvme)}/NVMe(0x1,{NVME_EUI})"
        esp = f"{disk}/HD(1,GPT,{ESP_GUID},0x800,0x100000)"
        root = f"{disk}/HD(2,GPT,{ROOT_GUID},0x100800,0x1BEF7800)"
        out.append(BlockDev("FS0", "HD0a0b", esp, "HardDisk", "NVMe0 EFI System Partition", "fs0"))
    if usb:
        stick = f"{pci_path(node, usb)}/USB(0x2,0x0)"
        part = f"{stick}/HD(1,MBR,0x5BD0A11E,0x800,0x3B9F800)"
        out.append(BlockDev("FS1", "HD1a0a", part, "Removable HardDisk", "SBX-TOOLS", "fs1"))
    if nvme:
        out.append(BlockDev("BLK0", "", disk, "HardDisk", "NVMe0 namespace 1, 3.84 TB"))
        out.append(BlockDev("BLK1", "", esp, "HardDisk", "NVMe0 partition 1 (ESP, FAT32)"))
        out.append(BlockDev("BLK2", "", root, "HardDisk", "NVMe0 partition 2 (Linux, ext4)"))
    if usb:
        out.append(BlockDev("BLK3", "", stick, "Removable HardDisk", "SBX-TOOLS 32 GB"))
        out.append(BlockDev("BLK4", "", part, "Removable HardDisk", "SBX-TOOLS partition 1"))
    return out


def option_path(node: NodeState, opt: BootOption) -> str:
    """Device path text for a boot option, the way bcfg/efibootmgr -v show it."""
    if opt.kind == "shell":
        return (
            "Fv(5C60F367-A505-419A-859E-2A4FF6CA6FE5)/FvFile(7C04A583-9E3E-4F1C-AD65-E05268D0B4D1)"
        )
    if opt.kind == "pxe":
        nic = _bdf_for(node, "sbxnic") or "0000:3b:00.0"
        ip = (
            "IPv4(0.0.0.0)" if "v4" in opt.desc else "IPv6(0000:0000:0000:0000:0000:0000:0000:0000)"
        )
        return f"{pci_path(node, nic)}/MAC({nic_mac(0)},0x1)/{ip}"
    fs = FS_DEVICE.get(opt.device)
    dev = next((b for b in mapping(node) if b.fs == fs), None)
    base = dev.path if dev else "VenHw(unknown)"
    return f"{base}/{opt.file}" if opt.file else base


# handles: a stable number per thing the firmware knows about


@dataclass
class Handle:
    num: int
    name: str
    protocols: list[str]
    parent: int | None = None
    path: str = ""
    children: list[int] = field(default_factory=list)


def handles(node: NodeState) -> list[Handle]:
    out: list[Handle] = []
    n = 0x40

    def add(name: str, protos: list[str], parent: int | None = None, path: str = "") -> int:
        nonlocal n
        h = Handle(n, name, protos, parent, path)
        out.append(h)
        if parent is not None:
            next(x for x in out if x.num == parent).children.append(n)
        n += 1
        return h.num

    roots: dict[int, int] = {}
    for d in node.pcie.devices:
        if d.kind == "root_port" or (d.kind == "endpoint" and d.parent == "0000:00:00.0"):
            bus = int(d.bdf[5:7], 16)
            uid = _root_uid(node, bus)
            if uid not in roots:
                roots[uid] = add(
                    f"PciRoot({uid:#x})",
                    ["DevicePath", "PciRootBridgeIo"],
                    path=f"PciRoot({uid:#x})",
                )
    pci_handles: dict[str, int] = {}
    for d in node.pcie.devices:
        if d.kind == "host_bridge":
            continue
        parent_dev = d.parent
        if d.kind == "root_port" or parent_dev == "0000:00:00.0":
            parent = roots[_root_uid(node, int(d.bdf[5:7], 16))]
        else:
            parent = pci_handles.get(parent_dev or "", roots.get(0, 0x40))
        protos = ["DevicePath", "PciIo"]
        if d.driver == "nvme":
            protos.append("NvmExpressPassThru")
        elif d.driver == "sbxnic":
            protos += ["SimpleNetwork", "PxeBaseCode"] if node.system.firmware.pxe_enabled else []
        elif d.driver == "sbxvga":
            protos.append("GraphicsOutput")
        elif d.driver == "xhci_hcd":
            protos.append("UsbHostController2")
        elif d.driver == "sbxraid":
            protos.append("HiiConfigAccess")
        pci_handles[d.bdf] = add(d.name, protos, parent, pci_path(node, d.bdf))
    blk = {b.name: b for b in mapping(node)}
    nvme = _bdf_for(node, "nvme")
    if nvme and "BLK0" in blk:
        disk = add(
            "NVMe0 Namespace 1",
            ["DevicePath", "BlockIo", "DiskIo"],
            pci_handles[nvme],
            blk["BLK0"].path,
        )
        add(
            "EFI System Partition (fs0)",
            ["DevicePath", "BlockIo", "DiskIo", "SimpleFileSystem", "PartitionInfo"],
            disk,
            blk["BLK1"].path,
        )
        add(
            "Linux filesystem (no driver)",
            ["DevicePath", "BlockIo", "DiskIo", "PartitionInfo"],
            disk,
            blk["BLK2"].path,
        )
    usb = _bdf_for(node, "xhci_hcd")
    if usb and "BLK3" in blk:
        stick = add(
            "SBX-TOOLS USB Flash Drive",
            ["DevicePath", "UsbIo", "BlockIo", "DiskIo"],
            pci_handles[usb],
            blk["BLK3"].path,
        )
        add(
            "SBX-TOOLS (fs1)",
            ["DevicePath", "BlockIo", "DiskIo", "SimpleFileSystem", "PartitionInfo"],
            stick,
            blk["BLK4"].path,
        )
    return out


DRIVERS = [
    # (version, type, name)
    ("0000000A", "B", "PCI Bus Driver"),
    ("00000010", "B", "NVM Express Driver"),
    ("0000000A", "D", "Partition Driver (MBR/GPT)"),
    ("0000000A", "D", "Disk I/O Driver"),
    ("0000000A", "D", "FAT File System Driver"),
    ("00000030", "B", "XHCI Driver"),
    ("0000000A", "B", "USB Bus Driver"),
    ("0000000A", "D", "USB Mass Storage Driver"),
    ("03020000", "B", "NX-100 UNDI / PXE Driver"),
    ("07010004", "D", "SR-8 RAID Configuration Driver"),
    ("00000001", "D", "Graphics Output Driver (BMC VGA)"),
    ("0000000A", "D", "Serial Terminal Driver"),
]


# SMBIOS


def smbios(node: NodeState) -> list[tuple[int, int, list[str]]]:
    """(type, handle, lines) for each SMBIOS record."""
    s = node.system
    fru0 = next((f for f in node.frus if f.id == 0), None)
    board = fru0.board if fru0 else None
    product = fru0.product if fru0 else None
    out: list[tuple[int, int, list[str]]] = []
    out.append(
        (
            0,
            0x0000,
            [
                "Vendor: Sandbox Systems",
                f"BiosVersion: {s.bios_version}",
                "BiosReleaseDate: 03/03/2025",
                "BiosSize: 32768 KB",
                "BIOS Characteristics: PCI, PXE boot, UEFI, Selectable boot, ACPI, USB legacy",
                "System BIOS Major Release: 2",
                "System BIOS Minor Release: 3",
            ],
        )
    )
    out.append(
        (
            1,
            0x0001,
            [
                "Manufacturer: Sandbox Systems",
                f"ProductName: {s.model}",
                f"Version: {product.version if product else 'A01'}",
                f"SerialNumber: {s.serial}",
                f"UUID: {node.manager.guid.upper()}",
                "Wakeup Type: Power Switch",
                "SKUNumber: SCN-1-BASE",
                "Family: Sandbox Compute",
            ],
        )
    )
    out.append(
        (
            2,
            0x0002,
            [
                "Manufacturer: Sandbox Systems",
                f"ProductName: {board.product if board else 'SCN-1 Mainboard'}",
                f"SerialNumber: {board.serial if board else ''}",
                "Board Type: Motherboard",
            ],
        )
    )
    out.append(
        (
            3,
            0x0003,
            [
                "Manufacturer: Sandbox Systems",
                "Type: Rack Mount Chassis",
                f"SerialNumber: {fru0.chassis.serial if fru0 and fru0.chassis else ''}",
                f"AssetTag: {node.manager.asset_tag}",
                "Thermal state: Safe",
                "Cooling: Direct liquid (no fans)",
            ],
        )
    )
    for i, c in enumerate(s.cpus):
        threads = c.cores * (2 if s.firmware.hyperthreading else 1)
        out.append(
            (
                4,
                0x0010 + i,
                [
                    f"Socket: {c.id}",
                    "Processor Type: Central Processor",
                    "Manufacturer: Sandbox Devices",
                    f"Version: {c.model}",
                    "Max Speed: 3800 MHz",
                    "Current Speed: 2400 MHz",
                    f"Core Count: {c.cores}",
                    f"Thread Count: {threads}",
                    "Status: CPU Socket Populated, CPU Enabled",
                ],
            )
        )
    for i, slot in enumerate(sorted({d.slot for d in node.pcie.devices if d.slot})):
        dev = next(d for d in node.pcie.devices if d.slot == slot and d.link)
        out.append(
            (
                9,
                0x0020 + i,
                [
                    f"SlotDesignation: {slot}",
                    f"Slot Type: PCI Express Gen4 x{dev.link.cap_width if dev.link else 0}",
                    "Current Usage: In use",
                    f"Bus Address: {dev.bdf}",
                ],
            )
        )
    for i, d in enumerate(s.dimms):
        bad = d.status.value != "OK"
        out.append(
            (
                17,
                0x0030 + i,
                [
                    f"DeviceLocator: {d.slot}",
                    f"BankLocator: {'CPU0' if d.slot.startswith('DIMM_A') else 'CPU1'}",
                    f"Size: {'No Module Installed' if bad or not d.present else f'{d.size_gb} GB'}",
                    "Form Factor: DIMM",
                    "Memory Type: DDR5",
                    f"Speed: {d.speed_mts} MT/s",
                    "Manufacturer: Sandbox Memory",
                    f"SerialNumber: SBXD{i:04d}",
                    f"PartNumber: SBX-{d.size_gb}G{d.speed_mts}R",
                ],
            )
        )
    out.append(
        (
            38,
            0x0040,
            [
                "Interface Type: KCS (Keyboard Control Style)",
                "IPMI Specification Revision: 2.0",
                "I2C Target Address: 0x10",
                "Base Address: 0x0000000000000CA2 (I/O)",
            ],
        )
    )
    return out


# UEFI variables


def _hexdump(data: bytes) -> list[str]:
    lines = []
    for off in range(0, len(data), 16):
        chunk = data[off : off + 16]
        hx = " ".join(f"{b:02X}" for b in chunk[:8])
        if len(chunk) > 8:
            hx += "-" + " ".join(f"{b:02X}" for b in chunk[8:])
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"  {off:08X}: {hx:<48} *{asc}*")
    return lines


def _u16list(nums: list[int]) -> bytes:
    return b"".join(n.to_bytes(2, "little") for n in nums)


def _load_option(node: NodeState, opt: BootOption) -> bytes:
    # attributes, path length, description (UCS-2), then the device path as text
    attrs = 0x00000001 if opt.active else 0x00000000
    path = option_path(node, opt).encode()
    desc = (opt.desc + "\x00").encode("utf-16-le")
    return attrs.to_bytes(4, "little") + len(path).to_bytes(2, "little") + desc + path


def variables(node: NodeState) -> list[tuple[str, str, bytes]]:
    """(attributes, name, data) for the variables dmpstore shows."""
    fw = node.system.firmware
    out: list[tuple[str, str, bytes]] = []
    for opt in fw.boot_options:
        out.append(("NV+RT+BS", f"Boot{opt.num:04X}", _load_option(node, opt)))
    out.append(("NV+RT+BS", "BootOrder", _u16list(fw.boot_order)))
    if fw.boot_next is not None:
        out.append(("NV+RT+BS", "BootNext", _u16list([fw.boot_next])))
    if node.system.boot_entry is not None:
        out.append(("RT+BS", "BootCurrent", _u16list([node.system.boot_entry])))
    out.append(("NV+RT+BS", "Timeout", _u16list([fw.timeout_s])))
    out.append(("RT+BS", "SecureBoot", bytes([1 if fw.secure_boot else 0])))
    out.append(("RT+BS", "SetupMode", bytes([0])))
    out.append(("NV+RT+BS", "PlatformLang", b"en-US\x00"))
    out.append(("RT+BS", "OsIndicationsSupported", (0x1).to_bytes(8, "little")))
    out.append(
        ("NV+RT+BS", "OsIndications", (1 if fw.setup_on_next_boot else 0).to_bytes(8, "little"))
    )
    return out


def dmpstore_lines(node: NodeState, name: str | None = None) -> list[str]:
    out = []
    for attrs, vname, data in variables(node):
        if name and vname.lower() != name.lower():
            continue
        out.append(f"Variable {attrs} '{GLOBAL_GUID}:{vname}' DataSize = 0x{len(data):02X}")
        out += _hexdump(data)
    return out
