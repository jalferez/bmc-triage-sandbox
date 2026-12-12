"""Mock lspci, dmesg, journalctl and the reboot/poweroff commands."""

from __future__ import annotations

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
    0x0104: "RAID bus controller",
    0x0200: "Ethernet controller",
    0x0108: "Non-Volatile memory controller",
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
    if numeric:
        return (
            f"{_short(d.bdf)} {cls} [{d.class_code >> 8:04x}]: {VENDOR} {name} "
            f"[{d.vendor_id:04x}:{d.device_id:04x}] (rev 01)"
        )
    return f"{_short(d.bdf)} {cls}: {VENDOR} {name} (rev 01)"


def _lspci_verbose(d: PcieDevice, level: int) -> list[str]:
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
        elif kernel and d.driver:
            print(f"\tKernel driver in use: {d.driver}\n\tKernel modules: {d.driver}")
    return 0


# dmesg

_LEVELS = ["emerg", "alert", "crit", "err", "warn", "notice", "info", "debug"]


def dmesg(env: Env, args: list[str]) -> int:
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

    with env.session() as s:
        boot = s.node.system.host_boot_at
        entries = s.tx.list_log(LogName.DMESG)
        if clear or read_clear:
            s.tx.clear_log(LogName.DMESG)
    if clear:
        return 0
    for e in entries:
        lv = e.data.get("level", "info")
        if levels and lv not in levels:
            continue
        if human:
            print(f"[{e.ts:%a %b %d %H:%M:%S %Y}] {e.message}")
        else:
            off = (e.ts - boot).total_seconds() if boot else 0.0
            print(f"[{off:12.6f}] {e.message}")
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
