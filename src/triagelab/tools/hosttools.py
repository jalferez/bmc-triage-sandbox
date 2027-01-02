"""Mock lspci, dmesg, journalctl and the reboot/poweroff commands."""

from __future__ import annotations

import sys
from datetime import timedelta

from triagelab.console.transcripts import (
    BMC_HOSTNAME,
    bmc_shutdown_lines,
    host_shutdown_lines,
)
from triagelab.core import actions
from triagelab.core.actions import ResetType
from triagelab.core.models import LogEntry, LogName, PcieDevice, Severity
from triagelab.tools.common import Disconnected, Env, Usage, int_arg

# lspci

VENDOR = "Sandbox Devices"
_CLASS = {
    0x0600: "Host bridge",
    0x0604: "PCI bridge",
    0x0300: "VGA compatible controller",
    0x0302: "3D controller",
    0x0104: "RAID bus controller",
    0x0200: "Ethernet controller",
    0x0108: "Non-Volatile memory controller",
    0x0C03: "USB controller",
}


def _short(bdf: str) -> str:
    return bdf.removeprefix("0000:")


def _speed(gts: float) -> str:
    return f"{gts:g}GT/s"


def _match(dev: PcieDevice, sel: str) -> bool:
    sel = sel.removeprefix("0000:")
    short = _short(dev.bdf)
    if ":" not in sel:  # "00.0" style, bus omitted
        return short.endswith(sel)
    return short == sel or short.startswith(sel.rstrip("."))


def _lspci_line(d: PcieDevice, numeric: bool) -> str:
    cls = _CLASS.get(d.class_code >> 8, "Device")
    name = d.name.removeprefix("Sandbox ")
    rev = "ff" if d.fell_off else "01"  # config reads come back all ones
    if numeric:
        return (
            f"{_short(d.bdf)} {cls} [{d.class_code >> 8:04x}]: {VENDOR} {name} "
            f"[{d.vendor_id:04x}:{d.device_id:04x}] (rev {rev})"
        )
    return f"{_short(d.bdf)} {cls}: {VENDOR} {name} (rev {rev})"


def _lspci_verbose(d: PcieDevice, level: int) -> list[str]:
    if d.fell_off:
        # the device stopped answering: lspci reads 0xff for everything
        return ["\t!!! Unknown header type 7f", f"\tKernel modules: {d.driver}"]
    out = [f"\tSubsystem: {VENDOR} Device {d.device_id:04x}"]
    if d.slot:
        out.append(f"\tPhysical Slot: {d.slot.removeprefix('SLOT')}")
    out.append(
        "\tControl: I/O- Mem+ BusMaster+ SpecCycle- MemWINV- VGASnoop- ParErr- "
        "Stepping- SERR- FastB2B- DisINTx+"
    )
    out.append("\tNUMA node: 0")
    if level >= 2 and d.link:
        ln = d.link
        role = "Root Port (Slot+)" if d.kind == "root_port" else "Endpoint"
        sp = " (downgraded)" if ln.sta_speed_gts < ln.cap_speed_gts else ""
        wd = " (downgraded)" if ln.sta_width < ln.cap_width else ""
        out += [
            f"\tCapabilities: [70] Express (v2) {role}, MSI 00",
            "\t\tDevCap:\tMaxPayload 512 bytes, PhantFunc 0, Latency L0s <64ns, L1 <1us",
            f"\t\tLnkCap:\tPort #0, Speed {_speed(ln.cap_speed_gts)}, Width x{ln.cap_width}, "
            "ASPM not supported",
            f"\t\tLnkSta:\tSpeed {_speed(ln.sta_speed_gts)}{sp}, Width x{ln.sta_width}{wd}",
        ]
        ce = "+" if d.aer.correctable else "-"
        out += [
            "\tCapabilities: [100 v2] Advanced Error Reporting",
            "\t\tUESta:\tDLP- SDES- TLP- FCP- CmpltTO- CmpltAbrt- UnxCmplt- RxOF- MalfTLP- "
            "ECRC- UnsupReq- ACSViol-",
            f"\t\tCESta:\tRxErr{ce} BadTLP- BadDLLP- Rollover- Timeout- AdvNonFatalErr-",
        ]
    if d.driver:
        out += [f"\tKernel driver in use: {d.driver}", f"\tKernel modules: {d.driver}"]
    return out


def _lspci_tree(devices: list[PcieDevice]) -> list[str]:
    out = []
    host = [d for d in devices if d.kind == "host_bridge"]
    ports = [d for d in devices if d.kind == "root_port"]
    kids = {p.bdf: [d for d in devices if d.parent == p.bdf] for p in ports}

    def label(d: PcieDevice) -> str:
        return f"{VENDOR} {d.name.removeprefix('Sandbox ')}"

    def child_lines(port: PcieDevice, indent: str) -> list[str]:
        cs = kids[port.bdf]
        bus = cs[0].bdf.split(":")[1] if cs else "00"
        head = f"{_short(port.bdf)[3:]}-[{bus}]"
        if len(cs) == 1:
            return [f"{head}----{_short(cs[0].bdf)[3:]}  {label(cs[0])}"]
        lines = [f"{head}--+-{_short(cs[0].bdf)[3:]}  {label(cs[0])}"]
        pad = indent + " " * (len(head) + 2)
        for i, c in enumerate(cs[1:]):
            mark = "\\-" if i == len(cs) - 2 else "+-"
            lines.append(f"{pad}{mark}{_short(c.bdf)[3:]}  {label(c)}")
        return lines

    root0 = [p for p in ports if p.bdf.startswith("0000:00:")]
    others = [p for p in ports if not p.bdf.startswith("0000:00:")]
    top = "-[0000:00]-"
    items = [(h, None) for h in host] + [(p, "port") for p in root0]
    pad = " " * len(top)
    for i, (d, kind) in enumerate(items):
        if i == 0:
            lead = top + "+-"
        elif i == len(items) - 1:
            lead = pad + "\\-"
        else:
            lead = pad + "+-"
        if kind is None:
            out.append(f"{lead}{_short(d.bdf)[3:]}  {label(d)}")
        else:
            lines = child_lines(d, " " * (len(top) + 2))
            out.append(lead + lines[0])
            out += lines[1:]
    for p in others:
        bus = _short(p.bdf).split(":")[0]
        lead = f"-[0000:{bus}]---"
        lines = child_lines(p, " " * len(lead))
        out.append(lead + lines[0])
        out += lines[1:]
    return out


def lspci(env: Env, args: list[str]) -> int:
    level, numeric, tree, kernel, sel = 0, False, False, False, None
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-s":
            if i + 1 >= len(args):
                raise Usage("lspci: option requires an argument -- 's'")
            sel = args[i + 1]
            i += 2
            continue
        if a.startswith("-") and not a.startswith("--"):
            for ch in a[1:]:
                if ch == "v":
                    level += 1
                elif ch == "n":
                    numeric = True
                elif ch == "t":
                    tree = True
                elif ch == "k":
                    kernel = True
                elif ch == "D":
                    pass
                else:
                    raise Usage(f"lspci: invalid option -- '{ch}'")
        else:
            raise Usage(f"lspci: unexpected argument {a!r}")
        i += 1

    with env.session() as s:
        devices = s.view.node.pcie.devices
    if tree:
        print("\n".join(_lspci_tree(devices)))
        return 0
    shown = [d for d in devices if sel is None or _match(d, sel)]
    for d in shown:
        print(_lspci_line(d, numeric))
        if level:
            print("\n".join(_lspci_verbose(d, level)))
            print()
        elif kernel and d.driver and d.fell_off:
            print(f"\tKernel modules: {d.driver}")
        elif kernel and d.driver:
            print(f"\tKernel driver in use: {d.driver}\n\tKernel modules: {d.driver}")
    return 0


# dmesg

_LEVELS = ["emerg", "alert", "crit", "err", "warn", "notice", "info", "debug"]


def _dmesg_args(args: list[str]) -> tuple[bool, bool, bool, list[str] | None]:
    human, clear, read_clear, levels = False, False, False, None
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-T", "--ctime"):
            human = True
        elif a in ("-C", "--clear"):
            clear = True
        elif a in ("-c", "--read-clear"):
            read_clear = True
        elif a in ("-l", "--level"):
            if i + 1 >= len(args):
                raise Usage("dmesg: option requires an argument -- 'l'")
            levels = args[i + 1].split(",")
            i += 1
        elif a.startswith("--level="):
            levels = a.split("=", 1)[1].split(",")
        elif a in ("-H", "--human", "-x", "--decode", "-L", "--color"):
            pass
        else:
            raise Usage(f"dmesg: unrecognized option '{a}'")
        i += 1
    if levels:
        for lv in levels:
            if lv not in _LEVELS:
                raise Usage(f"dmesg: unknown level '{lv}'")
    return human, clear, read_clear, levels


def _print_dmesg(entries: list[LogEntry], base, human: bool, levels: list[str] | None) -> None:
    for e in entries:
        lv = e.data.get("level", "info")
        if levels and lv not in levels:
            continue
        if human:
            print(f"[{e.ts:%a %b %d %H:%M:%S %Y}] {e.message}")
        else:
            off = (e.ts - base).total_seconds() if base else 0.0
            print(f"[{max(0.0, off):12.6f}] {e.message}")


def dmesg(env: Env, args: list[str]) -> int:
    human, clear, read_clear, levels = _dmesg_args(args)
    with env.session() as s:
        boot = s.node.system.host_boot_at
        entries = s.tx.list_log(LogName.DMESG)
        if clear or read_clear:
            s.tx.clear_log(LogName.DMESG)
    if clear:
        return 0
    _print_dmesg(entries, boot, human, levels)
    return 0


def _bmc_kernel_start(booted):
    from triagelab.core.bootlog import BMC_BOOT_S, BMC_KERNEL_START_S

    return booted - timedelta(seconds=BMC_BOOT_S - BMC_KERNEL_START_S)


def _bmc_kernel_entries(s) -> list[LogEntry]:
    """This BMC boot's kernel messages, after the last dmesg -C."""
    booted = s.node.manager.booted_at
    start = _bmc_kernel_start(booted) if booted else None
    cleared = s.node.sim.bmc_dmesg_cleared
    return [
        e
        for e in s.tx.list_log(LogName.JOURNAL)
        if e.data.get("unit") == "kernel"
        and (start is None or e.ts >= start)
        and (cleared is None or e.ts > cleared)
    ]


def bmc_dmesg(env: Env, args: list[str]) -> int:
    """The BMC's own kernel log: its drivers, its I2C buses, its network port."""
    human, clear, read_clear, levels = _dmesg_args(args)
    with env.session() as s:
        booted = s.node.manager.booted_at
        entries = _bmc_kernel_entries(s)
        if clear or read_clear:
            s.node.sim.bmc_dmesg_cleared = s.now
    if clear:
        return 0
    _print_dmesg(entries, _bmc_kernel_start(booted) if booted else None, human, levels)
    return 0


# journalctl (BMC)


def _journal_line(e: LogEntry) -> str:
    unit = e.data.get("unit", "kernel")
    pid = e.data.get("pid")
    who = f"{unit}[{pid}]" if pid else unit
    return f"{e.ts:%b %d %H:%M:%S} {BMC_HOSTNAME} {who}: {e.message}"


def journalctl(env: Env, args: list[str]) -> int:
    n, unit, prio, this_boot = None, None, None, False
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-n", "--lines", "-u", "--unit", "-p", "--priority"):
            if i + 1 >= len(args):
                raise Usage(f"journalctl: option '{a}' requires an argument")
            val = args[i + 1]
            if a in ("-n", "--lines"):
                n = int_arg(val, "line count")
            elif a in ("-u", "--unit"):
                unit = val.removesuffix(".service")
            else:
                prio = val
            i += 2
            continue
        if a in ("-b", "--boot"):
            this_boot = True
        elif a in ("-k", "--dmesg"):
            unit, this_boot = "kernel", True
        elif a in ("--no-pager", "-e", "-x", "-l", "-a"):
            pass
        elif a in ("-f", "--follow"):
            raise Usage("journalctl: --follow isn't supported in the sandbox, run it again instead")
        else:
            raise Usage(f"journalctl: unrecognized option '{a}'")
        i += 1

    with env.session() as s:
        entries = s.tx.list_log(LogName.JOURNAL)
        booted = s.node.manager.booted_at
    if unit:
        entries = [e for e in entries if e.data.get("unit") == unit]
    if prio in ("err", "3", "crit", "2"):
        entries = [e for e in entries if e.severity is Severity.CRITICAL]
    elif prio in ("warning", "4"):
        entries = [e for e in entries if e.severity is not Severity.OK]
    if this_boot and booted:
        from triagelab.core.derive import BMC_REBOOT_S

        start = booted.timestamp() - BMC_REBOOT_S
        entries = [e for e in entries if e.ts.timestamp() >= start]
    if n is not None:
        entries = entries[-n:] if n else []
    if not entries:
        print("-- No entries --")
    for e in entries:
        print(_journal_line(e))
    return 0


# reboot / poweroff


def _print_lines(lines: list[str]) -> None:
    print("\n".join(lines), flush=True)


def bmc_reboot(env: Env, args: list[str]) -> int:
    with env.session() as s:
        actions.reset_bmc(s.tx, s.node, s.now)
        _print_lines(bmc_shutdown_lines())
        raise Disconnected(env.hostname)


def host_power(env: Env, args: list[str], reboot: bool) -> int:
    with env.session() as s:
        s.tx.append_log(
            LogEntry(
                log=LogName.DMESG,
                ts=s.now,
                message="reboot: Restarting system" if reboot else "reboot: Power down",
                data={"level": "info"},
            )
        )
        rt = ResetType.FORCE_RESTART if reboot else ResetType.GRACEFUL_SHUTDOWN
        actions.reset_system(s.tx, s.node, s.now, rt)
        _print_lines(host_shutdown_lines(reboot))
        raise Disconnected(env.hostname)


def shutdown(env: Env, args: list[str]) -> int:
    if "-r" in args:
        return host_power(env, args, reboot=True)
    return host_power(env, args, reboot=False)


def systemctl(env: Env, args: list[str]) -> int:
    words = [a for a in args if not a.startswith("-")]
    if words[:1] == ["reboot"]:
        if "--firmware-setup" in args:
            with env.session() as s:
                s.node.system.firmware.setup_on_next_boot = True
            print("Requesting the firmware to stop in Setup on the next boot.")
        return host_power(env, args, reboot=True)
    if words[:1] in (["poweroff"], ["halt"]):
        return host_power(env, args, reboot=False)
    raise Usage("systemctl: only 'reboot [--firmware-setup]' and 'poweroff' work in the sandbox")


# efibootmgr


def _efi_entry(s, opt, verbose: bool) -> str:
    from triagelab.core import uefi

    star = "*" if opt.active else " "
    line = f"Boot{opt.num:04X}{star} {opt.desc}"
    if verbose:
        line += f"\t{uefi.option_path(s.node, opt)}"
    return line


def _hex4(text: str) -> int:
    try:
        return int(text, 16)
    except ValueError:
        raise Usage(f"efibootmgr: invalid boot number '{text}'") from None


def efibootmgr(env: Env, args: list[str]) -> int:
    from triagelab.core.models import BootOption

    verbose = "-v" in args or "--verbose" in args
    opts = {a: args[i + 1] for i, a in enumerate(args[:-1]) if a.startswith("-")}
    with env.session() as s:
        fw = s.node.system.firmware
        changed = True
        if "-o" in opts or "--bootorder" in opts:
            raw = opts.get("-o") or opts["--bootorder"]
            order = [_hex4(x) for x in raw.split(",") if x]
            missing = [f"{n:04X}" for n in order if fw.option(n) is None]
            if missing:
                raise Usage(f"efibootmgr: Boot{missing[0]} does not exist")
            fw.boot_order = order
        elif "-n" in opts or "--bootnext" in opts:
            num = _hex4(opts.get("-n") or opts["--bootnext"])
            if fw.option(num) is None:
                raise Usage(f"efibootmgr: Boot{num:04X} does not exist")
            fw.boot_next = num
        elif "-N" in args or "--delete-bootnext" in args:
            fw.boot_next = None
        elif "-t" in opts or "--timeout" in opts:
            fw.timeout_s = int_arg(opts.get("-t") or opts["--timeout"], "timeout")
        elif "-b" in opts or "--bootnum" in opts:
            num = _hex4(opts.get("-b") or opts["--bootnum"])
            opt = fw.option(num)
            if opt is None:
                raise Usage(f"efibootmgr: Boot{num:04X} does not exist")
            if "-B" in args or "--delete-bootnum" in args:
                fw.boot_options = [o for o in fw.boot_options if o.num != num]
                fw.boot_order = [n for n in fw.boot_order if n != num]
            elif "-A" in args or "--inactive" in args:
                opt.active = False
            elif "-a" in args or "--active" in args:
                opt.active = True
            else:
                raise Usage("efibootmgr: -b needs one of -a, -A or -B")
            fw.boot_options = list(fw.boot_options)
        elif "-c" in args or "--create" in args:
            label = opts.get("-L") or opts.get("--label") or "Linux"
            loader = opts.get("-l") or opts.get("--loader") or "\\EFI\\sandbox\\shimx64.efi"
            disk = opts.get("-d") or opts.get("--disk") or "/dev/nvme0n1"
            if not disk.startswith("/dev/nvme0n1"):
                raise Usage(f"efibootmgr: {disk} has no EFI System Partition the firmware can see")
            used = {o.num for o in fw.boot_options}
            num = next(n for n in range(0x10000) if n not in used)
            new = BootOption(
                num=num, desc=label, kind="os", device="nvme0", file=loader.replace("/", "\\")
            )
            fw.boot_options = [*fw.boot_options, new]
            fw.boot_order = [num, *fw.boot_order]
        else:
            changed = False
        if changed:
            fw.boot_options = list(fw.boot_options)
        cur = s.node.system.boot_entry
        if cur is not None:
            print(f"BootCurrent: {cur:04X}")
        if fw.boot_next is not None:
            print(f"BootNext: {fw.boot_next:04X}")
        print(f"Timeout: {fw.timeout_s} seconds")
        print(f"BootOrder: {','.join(f'{n:04X}' for n in fw.boot_order)}")
        for o in sorted(fw.boot_options, key=lambda o: o.num):
            print(_efi_entry(s, o, verbose))
    return 0


def _nvme_gone(s) -> bool:
    return bool(s.view.nvme_dropped)


def lsblk(env: Env, args: list[str]) -> int:
    with env.session() as s:
        gone = _nvme_gone(s)
    print("NAME        MAJ:MIN RM   SIZE RO TYPE MOUNTPOINTS")
    print("sda           8:0    1  29.8G  0 disk ")
    print("└─sda1        8:1    1  29.8G  0 part ")
    if not gone:
        print("nvme0n1     259:0    0   3.5T  0 disk ")
        print("├─nvme0n1p1 259:1    0   512M  0 part /boot/efi")
        print("└─nvme0n1p2 259:2    0   3.5T  0 part /")
    return 0


# nvme-cli

from triagelab.core.firmware import installed as _fw_installed  # noqa: E402
from triagelab.core.hwerrors import NVME_MODEL, NVME_SN  # noqa: E402


def nvme(env: Env, args: list[str]) -> int:
    if not args or args[0] in ("help", "-h", "--help"):
        print("usage: nvme <command> [<device>] [<args>]")
        print("  list                 list all NVMe devices")
        print("  smart-log <device>   SMART / health log, e.g. nvme smart-log /dev/nvme0")
        print("  error-log <device>   controller error log")
        return 0
    cmd = args[0]
    with env.session() as s:
        gone = _nvme_gone(s)
        temp = s.view.readings.get("nvme0_temp")
        fw = _fw_installed(s.node, "NVME")
    if cmd == "list":
        print(
            f"{'Node':<21} {'SN':<20} {'Model':<40} {'Namespace':<9} "
            f"{'Usage':<26} {'Format':<16} FW Rev"
        )
        print(f"{'-' * 21} {'-' * 20} {'-' * 40} {'-' * 9} {'-' * 26} {'-' * 16} {'-' * 8}")
        if not gone:
            print(
                f"{'/dev/nvme0n1':<21} {NVME_SN:<20} {NVME_MODEL:<40} {1:<9} "
                f"{'3.84  TB /   3.84  TB':<26} {'512   B +  0 B':<16} {fw}"
            )
        return 0
    if cmd in ("smart-log", "error-log"):
        dev = args[1] if len(args) > 1 else ""
        if not dev.startswith("/dev/nvme0"):
            raise Usage(f"nvme {cmd}: give a device, e.g. /dev/nvme0")
        if gone:
            print(f"open: No such file or directory: {dev}")
            return 1
        if cmd == "error-log":
            print("Error Log Entries for device:nvme0 entries:64")
            print(".................")
            print(" Entry[ 0]")
            print(".................")
            print("error_count\t: 0")
            return 0
        t = round(temp.value) if temp and temp.value is not None else 39
        rows = [
            ("critical_warning", "0"),
            ("temperature", f"{t} °C ({t + 273} K)"),
            ("available_spare", "100%"),
            ("available_spare_threshold", "10%"),
            ("percentage_used", "3%"),
            ("endurance group critical warning summary", "0"),
            ("Data Units Read", "48,212,877 (24.68 TB)"),
            ("Data Units Written", "61,004,312 (31.23 TB)"),
            ("host_read_commands", "912,334,101"),
            ("host_write_commands", "1,433,870,226"),
            ("controller_busy_time", "1,204"),
            ("power_cycles", "41"),
            ("power_on_hours", "14,302"),
            ("unsafe_shutdowns", "7"),
            ("media_errors", "0"),
            ("num_err_log_entries", "0"),
            ("Warning Temperature Time", "0"),
            ("Critical Composite Temperature Time", "0"),
        ]
        print("Smart Log for NVME device:nvme0 namespace-id:ffffffff")
        for k, v in rows:
            print(f"{k:<40}: {v}")
        return 0
    raise Usage(f"nvme: unknown command '{cmd}', try nvme help")


# edac-util


def edac_util(env: Env, args: list[str]) -> int:
    from triagelab.core import hwerrors

    verbose = any(a in ("-v", "--verbose") for a in args)
    if any(a in ("-s", "--status") for a in args):
        print("edac-util: EDAC drivers are loaded. 2 MCs detected")
        return 0
    with env.session() as s:
        if not s.view.host_up:
            raise Usage("edac-util: host is not running")
        counts = dict(s.view.ecc)
        locs = [d.loc for d in s.node.system.memory if d.present]
    lines = []
    for mc in (0, 1):
        mine = [d for d in locs if hwerrors.mem_location(d)[0] == mc]
        if verbose:
            lines.append(f"mc{mc}: 0 Uncorrected Errors with no DIMM info")
            lines.append(f"mc{mc}: 0 Corrected Errors with no DIMM info")
        for slot in sorted(mine, key=lambda x: hwerrors.mem_location(x)[1]):
            ch = hwerrors.mem_location(slot)[1]
            n = counts.get(slot, 0)
            if verbose:
                lines.append(f"mc{mc}: csrow{ch}: 0 Uncorrected Errors")
            if verbose or n:
                lines.append(
                    f"mc{mc}: csrow{ch}: {hwerrors.edac_label(slot)}: {n} Corrected Errors"
                )
    if not lines:
        print("edac-util: No errors to report.")
    else:
        print("\n".join(lines))
    return 0


# uname / hostname: without these the real machine's name and kernel show up


def hostname(env: Env, args: list[str]) -> int:
    if args and not args[0].startswith("-"):
        print("hostname: you must be root to change the host name", file=sys.stderr)
        return 1
    print(env.hostname)
    return 0


def uname(env: Env, args: list[str]) -> int:
    with env.session() as s:
        release = s.node.system.os_name.split()[-1]
    if env.ctx == "bmc":
        release, machine, os_name = "6.6.0-sbx-bmc", "armv7l", "GNU/Linux"
    else:
        machine, os_name = "x86_64", "GNU/Linux"
    fields = {
        "s": "Linux",
        "n": env.hostname,
        "r": release,
        "v": "#1 SMP",
        "m": machine,
        "o": os_name,
    }
    order = "snrvmo"
    flags = "".join(a.lstrip("-") for a in args if a.startswith("-"))
    if "a" in flags or "-all" in args:
        print(" ".join(fields[k] for k in order))
        return 0
    long = {"--kernel-name": "s", "--nodename": "n", "--kernel-release": "r",
            "--kernel-version": "v", "--machine": "m", "--operating-system": "o"}  # fmt: skip
    want = {long[a] for a in args if a in long} | {c for c in flags if c in order}
    bad = [c for c in flags if c not in order + "a"] if not any(a in long for a in args) else []
    if bad:
        print(f"uname: invalid option -- '{bad[0]}'", file=sys.stderr)
        return 1
    print(" ".join(fields[k] for k in order if k in (want or {"s"})))
    return 0
