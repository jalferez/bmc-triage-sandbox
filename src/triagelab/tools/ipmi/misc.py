"""ipmitool sol / event / pef / dcmi / raw / i2c."""

from __future__ import annotations

from triagelab.core import actions, i2cmap
from triagelab.core.actions import ActionError, ResetType
from triagelab.core.models import LogEntry, LogName, SensorKind, Severity
from triagelab.tools.common import Disconnected, Usage
from triagelab.tools.ipmi.common import Cmd, bool_text, need, parse_num

# sol (activate is handled in __init__ because it leaves the session)


def sol_cmd(c: Cmd) -> list[str]:
    sub = c.arg(0)
    m = c.node.manager
    if sub == "info":
        return [
            "Set in progress                 : set-complete",
            f"Enabled                         : {bool_text(m.sol_enabled)}",
            "Force Encryption                : false",
            "Force Authentication            : false",
            "Privilege Level                 : ADMINISTRATOR",
            "Character Accumulate Level (ms) : 50",
            "Character Send Threshold        : 220",
            "Retry Count                     : 7",
            "Retry Interval (ms)             : 1000",
            f"Volatile Bit Rate (kbps)        : {m.sol_baud}",
            f"Non-Volatile Bit Rate (kbps)    : {m.sol_baud}",
            "Payload Channel                 : 1 (0x01)",
            "Payload Port                    : 623",
        ]
    if sub == "set":
        key, val = c.arg(1), c.arg(2)
        if key == "enabled":
            need(val in ("true", "false"), "Invalid value for enabled: use true or false")
            m.sol_enabled = val == "true"
            return []
        if key in ("volatile-bit-rate", "non-volatile-bit-rate"):
            need(
                val in ("9.6", "19.2", "38.4", "57.6", "115.2"),
                "Invalid bit rate: 9.6, 19.2, 38.4, 57.6 or 115.2",
            )
            m.sol_baud = val
            return []
        raise Usage("SOL set parameters: enabled <true|false>, volatile-bit-rate <rate>")
    if sub == "deactivate":
        return ["Info: SOL payload already de-activated"]
    if sub == "payload":
        return [f"Payload 1 on channel 1 is {'enabled' if m.sol_enabled else 'disabled'}"]
    raise Usage(
        "SOL Commands: info [<channel number>]\n"
        "              set <parameter> <value> [channel]\n"
        "              payload status [<channel number>]\n"
        "              activate [<usesolkeepalive> | <usecolor>]\n"
        "              deactivate"
    )


# event

_SAMPLE_EVENTS = {
    "1": (
        "Temperature",
        0x30,
        "Upper Critical going high",
        Severity.CRITICAL,
        "Temperature - Upper Critical - Going High",
    ),
    "2": (
        "Voltage",
        0x60,
        "Lower Critical going low",
        Severity.CRITICAL,
        "Voltage Threshold - Lower Critical - Going Low",
    ),
    "3": ("Memory", 0x53, "Correctable ECC", Severity.WARNING, "Memory - Correctable ECC"),
}


def event_cmd(c: Cmd) -> list[str]:
    which = c.arg(0)
    if which not in _SAMPLE_EVENTS:
        raise Usage(
            "usage: event <num>\n"
            "   Send generic test events\n"
            "   1 : Temperature - Upper Critical - Going High\n"
            "   2 : Voltage Threshold - Lower Critical - Going Low\n"
            "   3 : Memory - Correctable ECC"
        )
    stype, num, desc, sev, label = _SAMPLE_EVENTS[which]
    c.s.tx.append_log(
        LogEntry(
            log=LogName.SEL,
            ts=c.s.now,
            message=desc,
            severity=sev,
            sensor_type=stype,
            direction="Asserted",
            data={"sensor_number": num, "test_event": True},
        )
    )
    return [f"Sending SAMPLE event: {label}"]


# pef


def pef_cmd(c: Cmd) -> list[str]:
    sub = c.arg(0, "info")
    m = c.node.manager
    if sub == "info":
        return [
            "Version                   : 1.5",
            "PEF table size            : 16",
            "Alert policy table size   : 4",
            "System GUID               : " + m.guid,
            "                          | PEF action ",
            "                          | Alert",
            "                          | Power-off",
            "                          | Reset",
            "                          | Power-cycle",
            "                          | Diagnostic-interrupt",
        ]
    if sub == "status":
        entries = c.s.tx.list_log(LogName.SEL)
        last = entries[-1].ts if entries else None
        return [
            f"Last SEL addition         : {last:%m/%d/%Y %H:%M:%S}"
            if last
            else "Last SEL addition         : Not Available",
            f"Last SEL record ID        : 0x{len(entries):04x}",
            f"PEF control               : {'enabled' if m.pef_enabled else 'disabled'}",
            "PEF event messages        : enabled",
            "PEF startup delay         : disabled",
            "Alert startup delay       : disabled",
        ]
    if sub in ("policy", "list"):
        return ["No PEF policy entries configured"]
    if sub in ("enable", "disable"):
        m.pef_enabled = sub == "enable"
        return [f"PEF control {sub}d"]
    raise Usage("PEF commands: info, status, policy, enable, disable")


# dcmi


def _total_power(c: Cmd) -> float:
    return sum(
        c.view.reading(s.id).value or 0.0
        for s in c.node.chassis.sensors
        if s.kind is SensorKind.POWER
    )


def dcmi_cmd(c: Cmd) -> list[str]:
    sub = c.arg(0)
    sysm = c.node.system
    if sub == "discover":
        return [
            "    DCMI Discovery",
            "    -----------------------------------",
            "    DCMI specification version: 1.5",
            "",
            "    Mandatory platform capabilities",
            "        Identification support available",
            "        SEL logging available",
            "        Chassis power available",
            "        Temperature monitoring available",
            "",
            "    Optional platform capabilities",
            "        Power management available",
            "",
            "    Manageability access capabilities",
            "        In-band KCS channel available",
            "        Out-of-band LAN channel available",
        ]
    if sub == "power":
        what = c.arg(1)
        if what == "reading":
            w = _total_power(c)
            return [
                "",
                f"    Instantaneous power reading:              {w:6.0f} Watts",
                f"    Minimum during sampling period:           {w * 0.95:6.0f} Watts",
                f"    Maximum during sampling period:           {w * 1.06:6.0f} Watts",
                f"    Average power reading over sample period: {w:6.0f} Watts",
                f"    IPMI timestamp:                           {c.s.now:%a %b %d %H:%M:%S %Y}",
                "    Sampling period:                          00000005 Seconds.",
                "    Power reading state is:                   activated",
                "",
            ]
        if what == "get_limit":
            state = "Power Limit Active" if sysm.power_limit_active else "No Active Power Limit"
            return [
                "",
                f"    Current Limit State: {state}",
                "    Exception actions:   Log Event to SEL",
                f"    Power Limit:         {sysm.power_limit_w} Watts",
                "    Correction time:     1000 milliseconds",
                "    Sampling period:     5 seconds",
                "",
            ]
        if what == "set_limit":
            need(c.arg(2) == "limit" and c.arg(3), "usage: dcmi power set_limit limit <watts>")
            sysm.power_limit_w = parse_num(c.arg(3), "watts")
            return dcmi_cmd(Cmd(c.env, c.s, ["power", "get_limit"]))
        if what in ("activate", "deactivate"):
            sysm.power_limit_active = what == "activate"
            return [f"    Power limit successfully {what}d"]
        raise Usage("usage: dcmi power <reading|get_limit|set_limit|activate|deactivate>")
    if sub == "sensors":
        groups = {
            "Inlet": ["inlet_temp"],
            "CPU": ["cpu0_temp", "cpu1_temp"],
            "Baseboard": ["outlet_temp", "riser1_temp"],
        }
        out = [""]
        for label, ids in groups.items():
            out.append(f"        {label} temperature sensors:")
            for sid in ids:
                s = c.node.sensor(sid)
                r = c.view.reading(sid)
                val = "no reading" if r.value is None else f"{r.value:.0f} degrees C"
                out.append(f"            {s.name:<16} | {val}")
        return out
    if sub == "get_temp_reading":
        rows = [
            ("Inlet air temp", 0x40, "inlet_temp"),
            ("CPU temp", 0x41, "cpu0_temp"),
            ("CPU temp", 0x41, "cpu1_temp"),
            ("Baseboard temp", 0x42, "outlet_temp"),
        ]
        out = ["", "\tEntity ID\t\t\tEntity Instance\t   Temp. Readings"]
        inst: dict[int, int] = {}
        for label, eid, sid in rows:
            inst[eid] = inst.get(eid, 0) + 1
            r = c.view.reading(sid)
            val = "   na" if r.value is None else f"{r.value:+5.0f} C"
            out.append(f"{label}({eid:02x}h)\t\t\t\t{inst[eid]}\t\t\t   {val}")
        return out
    if sub == "asset_tag":
        return ["", f"Asset tag: {c.node.manager.asset_tag}"]
    if sub == "set_asset_tag":
        need(bool(c.arg(1)), "usage: dcmi set_asset_tag <string>")
        c.node.manager.asset_tag = " ".join(c.args[1:])[:63]
        for f in c.node.frus:
            if f.id == 0 and f.product:
                f.product.asset_tag = c.node.manager.asset_tag
        return ["", f"Asset tag: {c.node.manager.asset_tag}"]
    if sub == "get_mc_id_string":
        return ["", "Get Management Controller Identifier String: node01-bmc"]
    raise Usage(
        "DCMI Commands:\n"
        "    discover\n"
        "    power <reading|get_limit|set_limit|activate|deactivate>\n"
        "    sensors\n"
        "    asset_tag | set_asset_tag <string>\n"
        "    get_mc_id_string\n"
        "    get_temp_reading"
    )


# raw / i2c


def _hex(data: list[int]) -> str:
    return " " + " ".join(f"{b:02x}" for b in data) if data else ""


def _i2c_read(c: Cmd, bus: int, addr8: int, count: int, write: list[int]) -> list[int] | str:
    addr = addr8 >> 1
    reg = write[0] if write else 0
    try:
        return [i2cmap.read(c.view, bus, addr, (reg + i) & 0xFF) for i in range(count)]
    except i2cmap.I2cError:
        return "NAK on Write"


def raw_cmd(c: Cmd) -> list[str]:
    need(len(c.args) >= 2, "RAW Commands:  raw <netfn> <cmd> [data]")
    vals = [parse_num(a, "byte") for a in c.args]
    netfn, cmd, data = vals[0], vals[1], vals[2:]

    def fail(code: int, text: str) -> list[str]:
        raise Usage(
            f"Unable to send RAW command (channel=0x0 netfn=0x{netfn:x} lun=0x0 "
            f"cmd=0x{cmd:x} rsp=0x{code:x}): {text}"
        )

    major, minor = c.node.manager.firmware_version.split(".")[:2]
    if (netfn, cmd) == (0x06, 0x01):  # get device id
        resp = [0x20, 0x01, int(major), int(minor), 0x02, 0xBF, 0, 0, 0, 0x00, 0x10, 0, 0, 0, 0]
    elif (netfn, cmd) == (0x06, 0x04):  # self test
        resp = [0x55, 0x00]
    elif (netfn, cmd) == (0x06, 0x37):  # system guid
        resp = list(bytes.fromhex(c.node.manager.guid.replace("-", "")))[::-1]
    elif (netfn, cmd) == (0x06, 0x52):  # master write-read
        if len(data) < 3:
            return fail(0xC7, "Request data length invalid")
        got = _i2c_read(c, data[0] >> 1, data[1], data[2], data[3:])
        if isinstance(got, str):
            return fail(0x83, got)
        resp = got
    elif (netfn, cmd) == (0x00, 0x01):  # chassis status
        on = c.node.system.power_state.value == "On"
        resp = [0x21 if on else 0x20, 0x10, 0x40, 0x00]
    elif (netfn, cmd) == (0x00, 0x02):  # chassis control
        if not data:
            return fail(0xC7, "Request data length invalid")
        types = {
            0: ResetType.FORCE_OFF,
            1: ResetType.ON,
            2: ResetType.POWER_CYCLE,
            3: ResetType.FORCE_RESTART,
            5: ResetType.GRACEFUL_SHUTDOWN,
        }
        if data[0] not in types:
            return fail(0xCC, "Invalid data field in request")
        was_up = c.view.host_up
        try:
            actions.reset_system(c.s.tx, c.node, c.s.now, types[data[0]])
        except ActionError:
            pass
        if c.env.ctx == "host" and was_up and data[0] != 1:
            raise Disconnected(c.env.hostname)
        resp = []
    elif (netfn, cmd) == (0x04, 0x2D):  # get sensor reading
        if not data:
            return fail(0xC7, "Request data length invalid")
        sensor = next((s for s in c.node.chassis.sensors if s.number == data[0]), None)
        if sensor is None:
            return fail(0xCB, "Requested sensor, data, or record not found")
        r = c.view.reading(sensor.id)
        if r.value is None:
            resp = [0x00, 0x20, 0x00]  # reading unavailable bit
        else:
            scale = 1 / 60 if sensor.kind is SensorKind.FAN else 20 if r.value < 20 else 1
            raw = min(0xFF, int(round(r.value * scale)))
            resp = [raw, 0xC0, 0x00 if r.status == "ok" else 0x01]
    elif (netfn, cmd) == (0x0A, 0x40):  # get sel info
        n = c.s.tx.count_log(LogName.SEL)
        resp = [0x51, n & 0xFF, n >> 8, 0x00, 0x10, 0, 0, 0, 0, 0, 0, 0, 0, 0x02]
    elif (netfn, cmd) == (0x0A, 0x48):  # get sel time
        t = int(c.s.now.timestamp() + c.node.manager.sel_time_offset_s)
        resp = list(t.to_bytes(4, "little"))
    elif (netfn, cmd) == (0x0A, 0x10):  # fru inventory area info
        resp = [0x00, 0x01, 0x00]
    else:
        return fail(0xC1, "Invalid command")
    return [_hex(resp)] if resp else []


def i2c_cmd(c: Cmd) -> list[str]:
    usage = (
        "usage: i2c [bus=public|# ] <i2caddr> <read count> [write data]\n"
        "   i2caddr is the 8-bit address (7-bit address << 1)"
    )
    args = list(c.args)
    bus = 0
    if args and args[0].startswith("bus="):
        val = args.pop(0)[4:]
        bus = 0 if val == "public" else parse_num(val, "bus")
    need(len(args) >= 2, usage)
    addr8, count = parse_num(args[0], "address"), parse_num(args[1], "read count")
    write = [parse_num(a, "byte") for a in args[2:]]
    got = _i2c_read(c, bus, addr8, count, write)
    if isinstance(got, str):
        return [f"Unable to perform I2C Master Write-Read: {got}"]
    out = [f"Read {count} bytes from I2C device {addr8:02x}h"]
    for i in range(0, len(got), 16):
        out.append(" " + " ".join(f"{b:02x}" for b in got[i : i + 16]))
    return out
