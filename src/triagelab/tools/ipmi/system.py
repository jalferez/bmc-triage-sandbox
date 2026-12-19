"""ipmitool sel / chassis / power / mc / fru / spd."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from triagelab.core import actions, i2cmap
from triagelab.core import fru as frufmt
from triagelab.core.actions import ActionError, ResetType
from triagelab.core.models import LogEntry, LogName, NodeState, PowerState
from triagelab.tools.common import Disconnected, Usage
from triagelab.tools.ipmi.common import Cmd, need, parse_num

# sel

_VIRTUAL_SENSORS = {
    "BMC FW": 0xA0,
    "Host Power": 0xA1,
    "Boot Status": 0xA2,
    "OS Boot": 0xA3,
    "SEL": 0xA4,
    "POST Status": 0xA5,
    "PCIe Bus": 0xA9,
}


def sel_sensor_number(node: NodeState, e: LogEntry) -> int:
    for s in node.chassis.sensors:
        if s.name == e.sensor:
            return s.number
    if e.sensor in _VIRTUAL_SENSORS:
        return _VIRTUAL_SENSORS[e.sensor]
    if e.sensor and e.sensor.endswith(" FW"):
        return 0xA8  # Version Change
    if e.sensor and e.sensor.startswith("DIMM_"):
        slots = [d.slot for d in node.system.dimms]
        return 0xB0 + (slots.index(e.sensor) if e.sensor in slots else 0)
    if e.sensor and e.sensor.startswith("PSU") and e.sensor[3:4].isdigit():
        return 0xC0 + int(e.sensor[3])
    if e.data.get("sensor_number") is not None:
        return int(e.data["sensor_number"])
    return 0xFF


def _desc(e: LogEntry, extended: bool) -> str:
    msg = e.message
    for prefix in (e.sensor, e.sensor_type):
        if prefix and msg.startswith(f"{prefix}: "):
            msg = msg[len(prefix) + 2 :]
            break
    if not extended and " (reading" in msg:
        msg = msg[: msg.index(" (reading")]
    return msg


def sel_line(node: NodeState, rec_id: int, e: LogEntry, extended: bool) -> str:
    stype = e.sensor_type or "System Event"
    if extended and e.sensor:
        who = f"{stype} {e.sensor}"
    else:
        who = f"{stype} #{sel_sensor_number(node, e):#04x}"
    return (
        f"{rec_id:>4x} | {e.ts:%m/%d/%Y} | {e.ts:%H:%M:%S} | {who} | "
        f"{_desc(e, extended)} | {e.direction or 'Asserted'}"
    )


def sel_info(entries: list[LogEntry]) -> list[str]:
    used = len(entries) * 16
    last = f"{entries[-1].ts:%m/%d/%Y %H:%M:%S}" if entries else "Not Available"
    return [
        "SEL Information",
        "Version          : 1.5 (v1.5, v2 compliant)",
        f"Entries          : {len(entries)}",
        f"Free Space       : {65536 - used} bytes",
        f"Percent Used     : {used * 100 // 65536}%",
        f"Last Add Time    : {last}",
        "Last Del Time    : Not Available",
        "Overflow         : false",
        "Supported Cmds   : 'Delete' 'Reserve' 'Get Alloc Info'",
    ]


SEL_USAGE = """\
SEL Commands:  info clear delete list elist get add time save readraw writeraw interpret
   info
   list [first <n> | last <n>]
   elist [first <n> | last <n>]
   get <id>
   delete <id> [<id> ...]
   clear
   time get | time set "MM/DD/YYYY HH:MM:SS"
   save <file>"""


def _sel_time(c: Cmd) -> datetime:
    return c.s.now + timedelta(seconds=c.node.manager.sel_time_offset_s)


def sel_cmd(c: Cmd) -> list[str]:
    sub = c.arg(0, "info")
    entries = c.s.tx.list_log(LogName.SEL)
    numbered = list(enumerate(entries, start=1))
    if sub == "info":
        return sel_info(entries)
    if sub in ("list", "elist"):
        if c.arg(1) in ("first", "last"):
            n = parse_num(c.arg(2, "0"), "count")
            numbered = numbered[:n] if c.arg(1) == "first" else numbered[-n:] if n else []
        lines = [sel_line(c.node, i, e, sub == "elist") for i, e in numbered]
        return lines or ["SEL has no entries"]
    if sub == "clear":
        actions.clear_sel(c.s.tx, c.node, c.s.now)
        return ["Clearing SEL.  Please allow a few seconds to erase."]
    if sub in ("get", "delete"):
        need(len(c.args) > 1, f"usage: sel {sub} <id>")
        out = []
        for raw in c.args[1:]:
            rid = parse_num(raw, "SEL record id")
            hit = next((e for i, e in numbered if i == rid), None)
            if hit is None:
                out.append(f"Error: SEL record {rid:#06x} not found")
                continue
            if sub == "delete":
                c.s.tx.delete_log_entry(hit.id or 0)
                out.append(f"Deleted entry {rid}")
                continue
            dirn = "Deassertion Event" if hit.direction == "Deasserted" else "Assertion Event"
            etype = "Threshold" if "going" in hit.message else "Sensor-specific Discrete"
            out += [
                f"SEL Record ID          : {rid:04x}",
                " Record Type           : 02",
                f" Timestamp             : {hit.ts:%m/%d/%Y %H:%M:%S}",
                " Generator ID          : 0020",
                " EvM Revision          : 04",
                f" Sensor Type           : {hit.sensor_type or 'System Event'}",
                f" Sensor Number         : {sel_sensor_number(c.node, hit):02x}",
                f" Event Type            : {etype}",
                f" Event Direction       : {dirn}",
                f" Description           : {_desc(hit, True)}",
                "",
            ]
        return out
    if sub == "time":
        if c.arg(1) == "get":
            return [f"{_sel_time(c):%m/%d/%Y %H:%M:%S}"]
        if c.arg(1) == "set":
            text = " ".join(c.args[2:]).strip('"')
            try:
                when = datetime.strptime(text, "%m/%d/%Y %H:%M:%S").replace(tzinfo=c.s.now.tzinfo)
            except ValueError:
                raise Usage(
                    'Specified time could not be parsed, use "MM/DD/YYYY HH:MM:SS"'
                ) from None
            c.node.manager.sel_time_offset_s = (when - c.s.now).total_seconds()
            return [f"{when:%m/%d/%Y %H:%M:%S}"]
        raise Usage('sel time get | sel time set "MM/DD/YYYY HH:MM:SS"')
    if sub == "save":
        need(len(c.args) > 1, "usage: sel save <file>")
        lines = [sel_line(c.node, i, e, True) for i, e in numbered]
        Path(c.args[1]).write_text("\n".join(lines) + "\n")
        return [f"Saved {len(lines)} SEL entries to {c.args[1]}"]
    raise Usage(SEL_USAGE)


# chassis / power

_POWER = {
    "on": (ResetType.ON, "Up/On"),
    "up": (ResetType.ON, "Up/On"),
    "off": (ResetType.FORCE_OFF, "Down/Off"),
    "down": (ResetType.FORCE_OFF, "Down/Off"),
    "soft": (ResetType.GRACEFUL_SHUTDOWN, "Soft"),
    "cycle": (ResetType.POWER_CYCLE, "Cycle"),
    "reset": (ResetType.FORCE_RESTART, "Reset"),
}
_BOOTDEVS = ["none", "pxe", "disk", "safe", "diag", "cdrom", "bios", "floppy"]
POWER_USAGE = "chassis power Commands: status, on, off, cycle, reset, diag, soft"


def power_cmd(c: Cmd, sub: str) -> list[str]:
    on = c.node.system.power_state is PowerState.ON
    if sub == "status":
        return [f"Chassis Power is {'on' if on else 'off'}"]
    if sub == "diag":
        if c.view.host_up:
            c.s.tx.append_log(
                LogEntry(
                    log=LogName.DMESG,
                    ts=c.s.now,
                    message="NMI: diagnostic interrupt received on CPU 0, continuing",
                    data={"level": "warn"},
                )
            )
        return ["Chassis Power Control: Diag"]
    if sub not in _POWER:
        raise Usage(POWER_USAGE)
    rt, label = _POWER[sub]
    was_up = c.view.host_up
    changed = False
    try:
        actions.reset_system(c.s.tx, c.node, c.s.now, rt)
        changed = True
    except ActionError:
        pass  # the BMC accepts the command and ignores it, like real hardware
    if changed:
        c.node.system.last_restart_cause = "chassis power control command"
    if c.env.ctx == "host" and was_up and changed and rt is not ResetType.ON:
        print(f"Chassis Power Control: {label}")
        raise Disconnected(c.env.hostname)
    return [f"Chassis Power Control: {label}"]


def chassis_status(c: Cmd) -> list[str]:
    v = c.view
    cooling_ids = ("coolant_flow", "coolant_p_in", "coolant_p_out", "coolant_out_temp")
    fan_fault = bool(v.leak_wet) or any(
        v.reading(sid).status not in ("ok", "ns") for sid in cooling_ids
    )
    on = v.node.system.power_state is PowerState.ON
    intrusion = "inactive" if v.node.chassis.intrusion == "Normal" else "active"
    return [
        f"System Power         : {'on' if on else 'off'}",
        "Power Overload       : false",
        "Power Interlock      : inactive",
        "Main Power Fault     : false",
        "Power Control Fault  : false",
        f"Power Restore Policy : {c.node.system.restore_policy}",
        "Last Power Event     : command",
        f"Chassis Intrusion    : {intrusion}",
        "Front-Panel Lockout  : inactive",
        "Drive Fault          : false",
        f"Cooling/Fan Fault    : {'true' if fan_fault else 'false'}",
    ]


CHASSIS_USAGE = """\
Chassis Commands:
   status, power, policy, restart_cause, poh, identify, selftest, bootdev, bootparam"""


def chassis_cmd(c: Cmd) -> list[str]:
    sub = c.arg(0)
    sysm = c.node.system
    if sub == "status":
        return chassis_status(c)
    if sub == "power":
        return power_cmd(c, c.arg(1))
    if sub == "identify":
        arg = c.arg(1, "15")
        if arg == "force":
            sysm.identify_forced, sysm.identify_until = True, None
            return ["Chassis identify interval: indefinite"]
        secs = parse_num(arg, "interval")
        sysm.identify_forced = False
        sysm.identify_until = c.s.now + timedelta(seconds=secs) if secs else None
        return ["Chassis identify interval: " + (f"{secs} seconds" if secs else "off")]
    if sub == "policy":
        p = c.arg(1)
        if p == "list":
            return ["Supported chassis power policy:  always-off always-on previous"]
        need(
            p in ("always-on", "always-off", "previous"),
            "chassis policy <state>\n   list        : return supported policies\n"
            "   always-on   : turn on when power is restored\n"
            "   previous    : return to previous state when power is restored\n"
            "   always-off  : stay off after power is restored",
        )
        sysm.restore_policy = p
        return [f"Set chassis power restore policy to {p}"]
    if sub == "restart_cause":
        return [f"System restart cause: {sysm.last_restart_cause}"]
    if sub == "poh":
        hours = sysm.poh_base_h
        if sysm.power_on_at:
            hours += int((c.s.now - sysm.power_on_at).total_seconds() // 3600)
        return [f"POH Counter  : {hours} hours total ({hours // 24} days, {hours % 24} hours)"]
    if sub == "selftest":
        return ["Self Test Results    : passed"]
    if sub == "bootdev":
        dev = c.arg(1)
        need(
            dev in _BOOTDEVS,
            "bootdev <device> [clear-cmos=yes|no] [options=efiboot,persistent]\n"
            "  none  : Do not change boot device order\n"
            "  pxe   : Force PXE boot\n"
            "  disk  : Force boot from default Hard-drive\n"
            "  safe  : Force boot from default Hard-drive, request Safe Mode\n"
            "  diag  : Force boot from Diagnostic Partition\n"
            "  cdrom : Force boot from CD/DVD\n"
            "  bios  : Force boot into BIOS Setup",
        )
        sysm.boot_override = dev
        sysm.boot_override_persistent = any("persistent" in a for a in c.args[2:])
        return [f"Set Boot Device to {dev}"]
    if sub == "bootparam":
        need(c.arg(1) == "get" and c.arg(2) == "5", "usage: chassis bootparam get 5")
        dev = sysm.boot_override
        valid = dev != "none"
        persistent = valid and sysm.boot_override_persistent
        applies = "all future boots" if persistent else "only next boot"
        # byte 1: valid, persistent, EFI. This board is UEFI only, so the EFI bit is always set.
        flags = (0x80 if valid else 0) | (0x40 if persistent else 0) | 0x20
        selector = _BOOT_SELECTOR.get(dev, 0) << 2
        return [
            "Boot parameter version: 1",
            "Boot parameter 5 is valid/unlocked",
            f"Boot parameter data: {flags:02x}{selector:02x}000000",
            " Boot Flags :",
            f"   - Boot Flag {'Valid' if valid else 'Invalid'}",
            f"   - Options apply to {applies}",
            "   - BIOS EFI boot",
            "   - Boot Device Selector : "
            + {
                "none": "No override",
                "pxe": "Force PXE",
                "disk": "Force Boot from default Hard-Drive",
                "safe": "Force Boot from default Hard-Drive, request Safe-Mode",
                "diag": "Force Boot from Diagnostic Partition",
                "cdrom": "Force Boot from CD/DVD",
                "bios": "Force Boot into BIOS Setup",
                "floppy": "Force Boot from Floppy/primary removable media",
            }[dev],
        ]
    raise Usage(CHASSIS_USAGE)


_BOOT_SELECTOR = {"pxe": 1, "disk": 2, "safe": 3, "diag": 4, "cdrom": 5, "bios": 6, "floppy": 15}


# mc


def mc_info(node: NodeState) -> list[str]:
    major, minor = node.manager.firmware_version.split(".")[:2]
    return [
        "Device ID                 : 32",
        "Device Revision           : 1",
        f"Firmware Revision         : {major}.{int(minor):02d}",
        "IPMI Version              : 2.0",
        "Manufacturer ID           : 0",
        "Manufacturer Name         : Sandbox Systems",
        "Product ID                : 4096 (0x1000)",
        "Product Name              : Sandbox BMC",
        "Device Available          : yes",
        "Provides Device SDRs      : no",
        "Additional Device Support :",
        "    Sensor Device",
        "    SDR Repository Device",
        "    SEL Device",
        "    FRU Inventory Device",
        "    Chassis Device",
        "Aux Firmware Rev Info     : ",
        "    0x00",
        "    0x00",
        "    0x00",
        "    0x00",
    ]


MC_USAGE = """\
MC Commands:
  reset <warm|cold>
  guid
  info
  watchdog <get|reset|off>
  selftest
  getenables
  getsysinfo <argument>"""


def mc_cmd(c: Cmd) -> list[str]:
    sub = c.arg(0)
    m = c.node.manager
    if sub == "info":
        return mc_info(c.node)
    if sub == "reset":
        kind = c.arg(1)
        need(kind in ("warm", "cold"), "MC reset command: mc reset <warm|cold>")
        actions.reset_bmc(c.s.tx, c.node, c.s.now)
        if c.env.ctx == "bmc":
            print(f"Sent {kind} reset command to MC")
            raise Disconnected(c.env.hostname)
        return [f"Sent {kind} reset command to MC"]
    if sub == "guid":
        return [f"System GUID  : {m.guid}", "Timestamp    : 03/03/2025 09:00:00"]
    if sub == "selftest":
        fru0 = next((f for f in c.node.frus if f.id == 0), None)
        if fru0 and (fru0.bus, fru0.addr) in c.view.dead_i2c:
            return ["Selftest: device error", " -> BMC FRU device inaccessible"]
        return ["Selftest: passed"]
    if sub == "watchdog":
        w = c.arg(1)
        if w == "get":
            return [
                "Watchdog Timer Use:     SMS/OS (0x44)",
                "Watchdog Timer Is:      Stopped",
                "Watchdog Timer Actions: No action (0x00)",
                "Pre-timeout interval:   0 seconds",
                "Timer Expiration Flags: 0x00",
                "Initial Countdown:      0 sec",
                "Present Countdown:      0 sec",
            ]
        if w == "reset":
            return ["IPMI Watchdog Timer Reset -  countdown restarted!"]
        if w == "off":
            return ["IPMI Watchdog Timer Off -  timer stopped"]
        raise Usage("usage: mc watchdog <get|reset|off>")
    if sub == "getenables":
        return [
            "Receive Message Queue Interrupt          : disabled",
            "Event Message Buffer Full Interrupt      : disabled",
            "Event Message Buffer                     : disabled",
            "System Event Logging                     : enabled",
            "OEM 0                                    : disabled",
            "OEM 1                                    : disabled",
            "OEM 2                                    : disabled",
        ]
    if sub == "getsysinfo":
        sysm = c.node.system
        info = {
            "system_fw_version": sysm.bios_version,
            "primary_os_name": sysm.os_name,
            "os_name": sysm.os_name if c.view.host_up else "",
            "system_name": sysm.id,
            "present_os_version": sysm.os_name.split()[-1] if c.view.host_up else "",
        }
        key = c.arg(1)
        need(
            key in info,
            "usage: mc getsysinfo <system_fw_version|primary_os_name|os_name|"
            "system_name|present_os_version>",
        )
        return [info[key]]
    raise Usage(MC_USAGE)


# fru


def fru_lines(c: Cmd, only: int | None = None) -> list[str]:
    out: list[str] = []
    for f in c.node.frus:
        if only is not None and f.id != only:
            continue
        if out:
            out.append("")
        out.append(f"FRU Device Description : {f.name} (ID {f.id})")
        try:
            raw = bytes(
                i2cmap.read(c.view, f.bus, f.addr, reg) for reg in range(frufmt.EEPROM_SIZE)
            )
            d = frufmt.decode(raw)
        except i2cmap.I2cError:
            out.append(" Device not present (Timeout)")
            continue
        except frufmt.FruError as e:
            out.append(f" Error: {e}")
            continue
        if d.chassis:
            out += [
                f" Chassis Type          : {d.chassis['type']}",
                f" Chassis Part Number   : {d.chassis['part']}",
                f" Chassis Serial        : {d.chassis['serial']}",
            ]
        if d.board:
            out += [
                f" Board Mfg Date        : {d.board['date']}",
                f" Board Mfg             : {d.board['mfg']}",
                f" Board Product         : {d.board['product']}",
                f" Board Serial          : {d.board['serial']}",
                f" Board Part Number     : {d.board['part']}",
            ]
        if d.product:
            p = d.product
            out += [
                f" Product Manufacturer  : {p['mfg']}",
                f" Product Name          : {p['name']}",
                f" Product Part Number   : {p['part']}",
                f" Product Version       : {p['version']}",
                f" Product Serial        : {p['serial']}",
            ]
            if p["asset_tag"]:
                out.append(f" Product Asset Tag     : {p['asset_tag']}")
    if only is not None and not out:
        return [f"FRU Device ID {only} not found"]
    return out


_FIELDS = {
    "c": ("chassis", ["part", "serial"]),
    "b": ("board", ["mfg", "product", "serial", "part"]),
    "p": ("product", ["mfg", "name", "part", "version", "serial", "asset_tag"]),
}

FRU_USAGE = """\
FRU Commands:  print read write upgEkey edit internaluse get
   print [<fru id>]
   read <fru id> <file>
   edit <fru id> field <c|b|p> <index> <string>"""


def fru_cmd(c: Cmd) -> list[str]:
    sub = c.arg(0, "print")
    if sub in ("print", "list"):
        only = parse_num(c.arg(1), "fru id") if c.arg(1) else None
        return fru_lines(c, only)
    if sub == "read":
        need(len(c.args) >= 3, "usage: fru read <fru id> <file>")
        fid = parse_num(c.arg(1), "fru id")
        f = next((x for x in c.node.frus if x.id == fid), None)
        need(f is not None, f"FRU Device ID {fid} not found")
        assert f is not None
        try:
            raw = bytes(i2cmap.read(c.view, f.bus, f.addr, r) for r in range(256))
        except i2cmap.I2cError:
            return ["Error: FRU device not present"]
        Path(c.arg(2)).write_bytes(raw)
        return [f"Fru Size         : {len(raw)} bytes", "Done"]
    if sub == "edit":
        need(
            len(c.args) >= 6 and c.arg(2) == "field",
            "usage: fru edit <fru id> field <c|b|p> <index> <string>",
        )
        fid = parse_num(c.arg(1), "fru id")
        f = next((x for x in c.node.frus if x.id == fid), None)
        need(f is not None, f"FRU Device ID {fid} not found")
        assert f is not None
        section, idx = c.arg(3), parse_num(c.arg(4), "field index")
        need(section in _FIELDS, "Section must be c (chassis), b (board) or p (product)")
        area_name, keys = _FIELDS[section]
        area = getattr(f, area_name)
        need(area is not None and idx < len(keys), "No such field in this FRU")
        setattr(area, keys[idx], " ".join(c.args[5:]))
        if section == "p" and keys[idx] == "asset_tag" and fid == 0:
            c.node.manager.asset_tag = " ".join(c.args[5:])
        return [f"Read/Modify/Write FRU {fid}: {area_name} field {idx} updated", "Done."]
    raise Usage(FRU_USAGE)


# spd


def spd_cmd(c: Cmd) -> list[str]:
    need(
        len(c.args) >= 2,
        "usage: spd <i2cbus> <i2caddr> [channel] [maxread]\n"
        "  i2caddr is the 8-bit address (7-bit address << 1)",
    )
    bus, addr8 = parse_num(c.arg(0), "bus"), parse_num(c.arg(1), "address")
    addr = addr8 >> 1
    try:
        raw = bytes(i2cmap.read(c.view, bus, addr, r) for r in range(256))
    except i2cmap.I2cError:
        return [f"Unable to perform I2C Master Write-Read: NAK on Write (addr {addr8:#04x})"]
    if raw[2] != 0x12:
        return ["Unknown memory type, or not an SPD device"]
    part = raw[0x80:0x94].decode("ascii", "replace").strip()
    serial = raw[0xA0:0xA8].decode("ascii", "replace").strip("\x00 ")
    mfg = int.from_bytes(raw[0x40:0x42], "little")
    return [
        f" Memory Size           : {raw[4] * 8} GB",
        " Memory Type           : DDR5 SDRAM",
        f" Memory Speed          : {raw[5] * 100} MT/s",
        f" Module Type           : {'RDIMM' if raw[3] == 0x01 else 'Unknown'}",
        " Error Detect/Cor      : ECC",
        f" Manufacturer          : Sandbox Memory (code {mfg:#06x})",
        f" Part Number           : {part}",
        f" Serial Number         : {serial}",
    ]
