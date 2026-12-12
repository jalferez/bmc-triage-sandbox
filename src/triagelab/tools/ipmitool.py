"""Mock ipmitool. Output follows the usual ipmitool layouts; the data is the sandbox's."""

from __future__ import annotations

from triagelab.core import actions
from triagelab.core.actions import ActionError, ResetType
from triagelab.core.derive import View
from triagelab.core.models import LogEntry, LogName, NodeState, Sensor, SensorKind
from triagelab.core.runtime import Session
from triagelab.tools.common import DISCONNECT, Disconnected, Env, Usage

USAGE = """\
usage: ipmitool [-I interface -H host -U user -P password] <command> [args]

Commands supported in the sandbox:
  mc info | mc reset cold|warm
  sensor [list]
  sdr [list|elist] | sdr type <Temperature|Fan|Voltage|Power Supply>
  sel info | sel list | sel elist | sel clear
  chassis status | chassis power status|on|off|soft|cycle|reset
  fru [print]
  sol activate            (from the BMC only)
"""

_UNITS = {"C": "degrees C", "V": "Volts", "RPM": "RPM", "W": "Watts", "A": "Amps"}
_STATUS = {
    "ok": "ok",
    "nc_low": "nc",
    "nc_high": "nc",
    "c_low": "cr",
    "c_high": "cr",
    "nr_low": "nr",
    "nr_high": "nr",
    "fail": "na",
    "ns": "ns",
}
_TYPE = {
    SensorKind.TEMPERATURE: "Temperature",
    SensorKind.FAN: "Fan",
    SensorKind.VOLTAGE: "Voltage",
    SensorKind.POWER: "Power Supply",
    SensorKind.CURRENT: "Current",
}
_VIRTUAL_SENSORS = {
    "BMC FW": 0xA0,
    "Host Power": 0xA1,
    "Boot Status": 0xA2,
    "OS Boot": 0xA3,
    "SEL": 0xA4,
    "POST Status": 0xA5,
}
_OPTS_WITH_VALUE = {"-I", "-H", "-U", "-P", "-p", "-C", "-L", "-N", "-R", "-y", "-k", "-t", "-b"}


def _strip_global_opts(args: list[str]) -> list[str]:
    out, i = [], 0
    while i < len(args):
        a = args[i]
        if a in _OPTS_WITH_VALUE:
            i += 2
            continue
        if a in ("-E", "-v", "-vv", "-c"):
            i += 1
            continue
        out.append(a)
        i += 1
    return out


def _entity(sensor: Sensor) -> str:
    e = sensor.entity or ""
    if e.startswith("CPU"):
        return f"3.{int(e[3:]) + 1}"
    if e.startswith("FAN"):
        return f"29.{e[3:]}"
    if e.startswith("PSU"):
        return f"10.{e[3:]}"
    return "7.1"


def _num(v: float, sensor: Sensor) -> str:
    if sensor.kind in (SensorKind.FAN, SensorKind.TEMPERATURE, SensorKind.POWER):
        return f"{v:.0f}"
    return f"{v:.2f}"


def _reading_text(view: View, sensor: Sensor) -> tuple[str, str]:
    r = view.reading(sensor.id)
    st = _STATUS[r.status]
    if r.value is None:
        return "no reading", "ns"
    return f"{_num(r.value, sensor)} {_UNITS[sensor.unit]}", st


# sensor / sdr


def sensor_list(view: View) -> list[str]:
    out = []
    for sensor in view.node.chassis.sensors:
        r = view.reading(sensor.id)
        val = "na" if r.value is None else f"{r.value:.3f}"
        st = _STATUS[r.status]
        t = sensor.thresholds
        thr = [t.lower_nr, t.lower_c, t.lower_nc, t.upper_nc, t.upper_c, t.upper_nr]
        cols = " | ".join(f"{'na' if x is None else f'{x:.3f}':<10}" for x in thr)
        out.append(f"{sensor.name:<17}| {val:<11}| {_UNITS[sensor.unit]:<11}| {st:<6}| {cols}")
    return out


def sdr_list(view: View, extended: bool, kind: str | None = None) -> list[str]:
    out = []
    for sensor in view.node.chassis.sensors:
        if kind and _TYPE[sensor.kind].lower() != kind.lower():
            continue
        text, st = _reading_text(view, sensor)
        if extended:
            out.append(
                f"{sensor.name:<17}| {sensor.number:02X}h | {st:<3} | {_entity(sensor):>5} | {text}"
            )
        else:
            out.append(f"{sensor.name:<17}| {text:<17}| {st}")
    return out


# sel


def _sel_sensor_number(node: NodeState, e: LogEntry) -> int:
    for s in node.chassis.sensors:
        if s.name == e.sensor:
            return s.number
    if e.sensor in _VIRTUAL_SENSORS:
        return _VIRTUAL_SENSORS[e.sensor]
    if e.sensor and e.sensor.startswith("DIMM_"):
        slots = [d.slot for d in node.system.dimms]
        return 0xB0 + (slots.index(e.sensor) if e.sensor in slots else 0)
    if e.sensor and e.sensor.startswith("PSU"):
        return 0xC0 + int(e.sensor[3:] or 0)
    return 0xFF


def _sel_desc(e: LogEntry, extended: bool) -> str:
    msg = e.message
    if e.sensor and msg.startswith(f"{e.sensor}: "):
        msg = msg[len(e.sensor) + 2 :]
    elif e.sensor_type and msg.startswith(f"{e.sensor_type}: "):
        msg = msg[len(e.sensor_type) + 2 :]
    if not extended and " (reading" in msg:
        msg = msg[: msg.index(" (reading")]
    return msg


def sel_lines(node: NodeState, entries: list[LogEntry], extended: bool) -> list[str]:
    out = []
    for i, e in enumerate(entries, start=1):
        stype = e.sensor_type or "System Event"
        if extended and e.sensor:
            who = f"{stype} {e.sensor}"
        else:
            who = f"{stype} #{_sel_sensor_number(node, e):#04x}"
        out.append(
            f"{i:>4x} | {e.ts:%m/%d/%Y} | {e.ts:%H:%M:%S} | {who} | "
            f"{_sel_desc(e, extended)} | {e.direction or 'Asserted'}"
        )
    return out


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
        "Supported Cmds   : 'Reserve' 'Get Alloc Info'",
    ]


# chassis / mc / fru


def chassis_status(view: View) -> list[str]:
    s = view.node.system
    fan_fault = any(
        view.reading(f.sensor).status not in ("ok", "ns") for f in view.node.chassis.fans
    )
    on = s.power_state.value == "On"
    intrusion = "inactive" if view.node.chassis.intrusion == "Normal" else "active"
    return [
        f"System Power         : {'on' if on else 'off'}",
        "Power Overload       : false",
        "Power Interlock      : inactive",
        "Main Power Fault     : false",
        "Power Control Fault  : false",
        "Power Restore Policy : previous",
        "Last Power Event     : command",
        f"Chassis Intrusion    : {intrusion}",
        "Front-Panel Lockout  : inactive",
        "Drive Fault          : false",
        f"Cooling/Fan Fault    : {'true' if fan_fault else 'false'}",
    ]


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
    ]


def fru_print(view: View) -> list[str]:
    s = view.node.system
    out = [
        "FRU Device Description : Builtin FRU Device (ID 0)",
        " Chassis Type          : Rack Mount Chassis",
        " Chassis Part Number   : SBX-CH1U-01",
        " Chassis Serial        : SBXC0000001",
        " Board Mfg Date        : Mon Mar  3 09:00:00 2025 UTC",
        " Board Mfg             : Sandbox Systems",
        " Board Product         : SCN-1 Mainboard",
        " Board Serial          : SBXB0000001",
        " Board Part Number     : SBX-MB-0001",
        " Product Manufacturer  : Sandbox Systems",
        f" Product Name          : {s.model}",
        f" Product Serial        : {s.serial}",
        "",
        "FRU Device Description : Front IO Board (ID 1)",
    ]
    if (3, 0x50) in view.dead_i2c:
        out.append(" Device not present (Requested sensor, data, or record not found)")
    else:
        out += [
            " Board Mfg             : Sandbox Systems",
            " Board Product         : Front IO Board",
            " Board Serial          : SBXF0000001",
            " Board Part Number     : SBX-FIO-0002",
        ]
    for psu in view.node.chassis.psus:
        out += [
            "",
            f"FRU Device Description : {psu.name} (ID {2 + int(psu.id[3:]) - 1})",
            " Board Mfg             : Sandbox Systems",
            f" Board Product         : {psu.model}",
            f" Board Serial          : SBXP000000{psu.id[3:]}",
        ]
    return out


# entry point


_POWER = {
    "on": (ResetType.ON, "Up/On"),
    "off": (ResetType.FORCE_OFF, "Down/Off"),
    "soft": (ResetType.GRACEFUL_SHUTDOWN, "Soft"),
    "cycle": (ResetType.POWER_CYCLE, "Cycle"),
    "reset": (ResetType.FORCE_RESTART, "Reset"),
}


def _power(env: Env, s: Session, sub: str) -> int:
    if sub == "status":
        print(f"Chassis Power is {'on' if s.node.system.power_state.value == 'On' else 'off'}")
        return 0
    if sub not in _POWER:
        raise Usage("chassis power Commands: status, on, off, cycle, reset, diag, soft")
    rt, label = _POWER[sub]
    went_down = False
    try:
        was_up = s.view.host_up
        actions.reset_system(s.tx, s.node, s.now, rt)
        went_down = was_up and rt is not ResetType.ON
    except ActionError:
        pass  # real ipmitool doesn't complain, the BMC just ignores it
    print(f"Chassis Power Control: {label}")
    if env.ctx == "host" and went_down:
        raise Disconnected(env.hostname)
    return 0


def main(env: Env, args: list[str]) -> int:
    args = _strip_global_opts(args)
    if not args or args[0] in ("help", "-h", "--help"):
        print(USAGE, end="")
        return 0 if args else 1
    cmd, rest = args[0], args[1:]
    sub = rest[0] if rest else ""

    if cmd == "sol":
        if sub != "activate":
            raise Usage("SOL Commands: activate")
        if env.ctx != "bmc":
            raise Usage("Error: SOL is not available over the in-band interface")
        from triagelab.console.console import open_console

        print("[SOL Session operational.  Use ~. to quit]")
        try:
            open_console(env.store, "host", via_sol=True)
        finally:
            print("\n[terminated ipmitool]")
        return 0

    with env.session() as s:
        view = s.view
        if cmd == "sensor" and sub in ("", "list"):
            lines = sensor_list(view)
        elif cmd == "sdr" and sub in ("", "list", "elist"):
            lines = sdr_list(view, extended=sub == "elist")
        elif cmd == "sdr" and sub == "type":
            if len(rest) < 2:
                raise Usage("usage: sdr type <Temperature|Fan|Voltage|Power Supply>")
            lines = sdr_list(view, extended=True, kind=" ".join(rest[1:]))
        elif cmd == "sel" and sub in ("", "info"):
            lines = sel_info(s.tx.list_log(LogName.SEL))
        elif cmd == "sel" and sub in ("list", "elist"):
            entries = s.tx.list_log(LogName.SEL)
            lines = sel_lines(s.node, entries, sub == "elist") or ["SEL has no entries"]
        elif cmd == "sel" and sub == "clear":
            actions.clear_sel(s.tx, s.node, s.now)
            lines = ["Clearing SEL.  Please allow a few seconds to erase."]
        elif cmd == "chassis" and sub == "status":
            lines = chassis_status(view)
        elif cmd == "chassis" and sub == "power":
            return _power(env, s, rest[1] if len(rest) > 1 else "")
        elif cmd == "mc" and sub == "info":
            lines = mc_info(s.node)
        elif cmd == "mc" and sub == "reset":
            kind = rest[1] if len(rest) > 1 else ""
            if kind not in ("cold", "warm"):
                raise Usage("MC reset command: mc reset <warm|cold>")
            actions.reset_bmc(s.tx, s.node, s.now)
            print(f"Sent {kind} reset command to MC")
            if env.ctx == "bmc":
                raise Disconnected(env.hostname)
            return 0
        elif cmd == "fru" and sub in ("", "print", "list"):
            lines = fru_print(view)
        else:
            raise Usage(f"Invalid command: {' '.join(args)}\n\n{USAGE}")
    print("\n".join(lines))
    return 0


__all__ = ["main", "DISCONNECT"]
