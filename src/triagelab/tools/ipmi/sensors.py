"""ipmitool sdr / sensor."""

from __future__ import annotations

from dataclasses import dataclass

from triagelab.core.derive import View
from triagelab.core.models import Sensor, SensorKind
from triagelab.tools.common import Usage
from triagelab.tools.ipmi.common import Cmd, need

UNITS = {"C": "degrees C", "V": "Volts", "W": "Watts", "A": "Amps", "L/min": "L/min", "kPa": "kPa"}
STATUS = {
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
TYPE_NAME = {
    SensorKind.TEMPERATURE: "Temperature",
    SensorKind.VOLTAGE: "Voltage",
    SensorKind.POWER: "Power Supply",
    SensorKind.CURRENT: "Current",
    SensorKind.FLOW: "Cooling Device",
    SensorKind.PRESSURE: "Cooling Device",
}
SENSOR_TYPES = {
    "Temperature": 0x01,
    "Voltage": 0x02,
    "Current": 0x03,
    "Cooling Device": 0x0A,
    "Physical Security": 0x05,
    "Processor": 0x07,
    "Power Supply": 0x08,
    "Memory": 0x0C,
    "System Firmware Progress": 0x0F,
    "Watchdog 2": 0x23,
    "Management Subsystem Health": 0x28,
}
THRESH_NAMES = [
    ("lower_nr", "lnr", "Lower Non-Recoverable"),
    ("lower_c", "lcr", "Lower Critical"),
    ("lower_nc", "lnc", "Lower Non-Critical"),
    ("upper_nc", "unc", "Upper Non-Critical"),
    ("upper_c", "ucr", "Upper Critical"),
    ("upper_nr", "unr", "Upper Non-Recoverable"),
]


def entity_id(entity: str | None) -> str:
    e = entity or ""
    if e.endswith("_MEM"):  # CPU0_MEM: the memory on CPU0's module
        return f"32.{int(e[3]) + 1}"
    if e.startswith("GPU"):  # add-in card entity, instances after the slots
        return f"11.{int(e[3:]) + 11}"
    if e.startswith("CPU"):
        return f"3.{int(e[3:]) + 1}"
    if e.startswith("PSU"):
        return f"10.{e[3:]}"
    if e.startswith("SLOT"):
        return f"11.{e[4:]}"
    if e.startswith("RISER"):
        return f"16.{e[5:]}"
    if e == "COOLING":
        return "30.1"
    return "7.1"


def fmt_value(v: float, sensor: Sensor) -> str:
    if sensor.kind in (SensorKind.TEMPERATURE, SensorKind.POWER, SensorKind.PRESSURE):
        return f"{v:.0f}"
    return f"{v:.2f}"


@dataclass
class Discrete:
    name: str
    number: int
    entity: str
    type: str
    state: str  # e.g. "Presence detected"
    status: str  # ok | cr | nc | ns


def discrete_sensors(view: View) -> list[Discrete]:
    n = view.node
    out = []
    psus_ok = 0
    for i, psu in enumerate(n.chassis.psus, start=1):
        if not psu.present:
            state, st = "Device Absent", "cr"
        elif not psu.ac_present:
            state, st = "Presence detected, Power Supply AC lost", "cr"
        elif psu.id in view.psu_failed:
            state, st = "Presence detected, Failure detected", "cr"
        elif psu.id in view.psu_updating:
            state, st = "Presence detected", "nc"  # output off while it flashes
        elif psu.id in view.psu_warn:
            state, st = "Presence detected, Predictive failure", "nc"
            psus_ok += 1
        else:
            state, st = "Presence detected", "ok"
            psus_ok += 1
        out.append(Discrete(f"{psu.id} Status", 0xC0 + i, f"10.{i}", "Power Supply", state, st))
    full = psus_ok == len(n.chassis.psus)
    out.append(
        Discrete(
            "PSU Redundancy",
            0xC5,
            "10.1",
            "Power Supply",
            "Fully Redundant" if full else "Redundancy Lost",
            "ok" if full else "cr",
        )
    )
    out += cooling_sensors(view)
    host_on = n.system.power_state.value == "On"
    for i, cpu in enumerate(n.system.cpus):
        if not host_on:
            out.append(Discrete(f"{cpu.id} Status", 0x90 + i, f"3.{i + 1}", "Processor", "", "ns"))
            continue
        state = "Presence detected"
        if cpu.id in view.throttling:
            state += ", Throttled"
        out.append(Discrete(f"{cpu.id} Status", 0x90 + i, f"3.{i + 1}", "Processor", state, "ok"))
    bad = [d.loc for d in n.system.memory if d.status.value != "OK"]
    out.append(
        Discrete(
            "Memory Status",
            0x92,
            "32.1",
            "Memory",
            f"Configuration Error ({', '.join(bad)})" if bad else "Presence detected",
            "cr" if bad else "ok",
        )
    )
    out.append(
        Discrete(
            "POST Status",
            0xA5,
            "7.1",
            "System Firmware Progress",
            "System Firmware Error" if view.post_stalled else "",
            "cr" if view.post_stalled else "ok",
        )
    )
    intr = n.chassis.intrusion != "Normal"
    out.append(
        Discrete(
            "Intrusion",
            0x73,
            "23.1",
            "Physical Security",
            "General Chassis intrusion" if intr else "",
            "cr" if intr else "ok",
        )
    )
    out.append(Discrete("Watchdog2", 0xA6, "7.1", "Watchdog 2", "", "ok"))
    return out


_LEAK_STATE = {
    "dry": ("", "ok"),
    "wet": ("Leak Detected", "cr"),
    "open": ("Sensor Failure", "nc"),
    "fail": ("", "ns"),
    "ns": ("", "ns"),
}


def cooling_sensors(view: View) -> list[Discrete]:
    flow = view.reading("coolant_flow")
    if view.leak_wet:
        state, st = "Leak Detected", "cr"
    elif flow.status == "fail":
        state, st = "Monitor Lost", "cr"
    elif flow.status in ("c_low", "nr_low"):
        state, st = "Flow Critical", "cr"
    elif flow.status == "nc_low":
        state, st = "Flow Low", "nc"
    elif flow.status == "ns":
        state, st = "", "ns"
    else:
        state, st = "Normal", "ok"
    out = [Discrete("Cooling Status", 0xA7, "30.1", "Cooling Device", state, st)]
    for ls in view.node.chassis.cooling.leak_sensors:
        state, st = _LEAK_STATE[view.leaks.get(ls.name, "ns")]
        out.append(Discrete(ls.name, ls.number, "30.1", "Cooling Device", state, st))
    return out


def _reading_text(view: View, sensor: Sensor) -> tuple[str, str]:
    r = view.reading(sensor.id)
    if r.value is None:
        return "no reading", "ns"
    return f"{fmt_value(r.value, sensor)} {UNITS[sensor.unit]}", STATUS[r.status]


def find_sensor(view: View, name: str) -> Sensor:
    for s in view.node.chassis.sensors:
        if s.name.lower() == name.lower() or s.id == name:
            return s
    raise Usage(f'Sensor data record "{name}" not found!')


# sensor


def sensor_list(view: View) -> list[str]:
    out = []
    for sensor in view.node.chassis.sensors:
        r = view.reading(sensor.id)
        val = "na" if r.value is None else f"{r.value:.3f}"
        t = sensor.thresholds
        thr = [getattr(t, k) for k, _, _ in THRESH_NAMES]
        cols = " | ".join(f"{'na' if x is None else f'{x:.3f}':<10}" for x in thr)
        out.append(
            f"{sensor.name:<17}| {val:<11}| {UNITS[sensor.unit]:<11}| {STATUS[r.status]:<6}| {cols}"
        )
    na = " | ".join(f"{'na':<10}" for _ in range(6))
    for d in discrete_sensors(view):
        val = "na" if d.status == "ns" else "0x0"
        out.append(f"{d.name:<17}| {val:<11}| {'discrete':<11}| {'0x0080':<6}| {na}")
    return out


def sensor_get(view: View, names: list[str]) -> list[str]:
    out = []
    for name in names:
        out.append("Locating sensor record...")
        disc = next((d for d in discrete_sensors(view) if d.name.lower() == name.lower()), None)
        if disc:
            out += [
                f"Sensor ID              : {disc.name} ({disc.number:#x})",
                f" Entity ID             : {disc.entity}",
                f" Sensor Type (Discrete): {disc.type}",
                f" States Asserted       : {disc.type}",
                f"                         [{disc.state or 'none'}]",
                "",
            ]
            continue
        sensor = find_sensor(view, name)
        r = view.reading(sensor.id)
        reading = (
            "No Reading"
            if r.value is None
            else f"{fmt_value(r.value, sensor)} (+/- 0) {UNITS[sensor.unit]}"
        )
        out += [
            f"Sensor ID              : {sensor.name} ({sensor.number:#x})",
            f" Entity ID             : {entity_id(sensor.entity)}",
            f" Sensor Type (Threshold)  : {TYPE_NAME[sensor.kind]}",
            f" Sensor Reading        : {reading}",
            f" Status                : {STATUS[r.status]}",
        ]
        for key, _, label in THRESH_NAMES:
            v = getattr(sensor.thresholds, key)
            out.append(f" {label:<22}: {'na' if v is None else f'{v:.3f}'}")
        enabled = " ".join(
            f"{short}{'-' if 'l' in short[:1] else '+'}"
            for key, short, _ in THRESH_NAMES
            if getattr(sensor.thresholds, key) is not None
        )
        out += [f" Assertions Enabled    : {enabled}", ""]
    return out


def sensor_thresh(c: Cmd) -> list[str]:
    need(
        len(c.args) >= 4,
        "sensor thresh <id> <threshold> <setting>\n"
        "   id        : name of the sensor for which threshold is to be set\n"
        "   threshold : which threshold to set (unr, ucr, unc, lnc, lcr, lnr)\n"
        "   setting   : the value to set the threshold to\n\n"
        "sensor thresh <id> lower <lnr> <lcr> <lnc>\n"
        "sensor thresh <id> upper <unc> <ucr> <unr>",
    )
    name, which = c.args[1], c.args[2]
    sensor = next((s for s in c.node.chassis.sensors if s.name.lower() == name.lower()), None)
    if sensor is None:
        raise Usage(f'Sensor data record "{name}" not found!')
    by_short = {short: (key, label) for key, short, label in THRESH_NAMES}
    if which in ("lower", "upper"):
        need(len(c.args) >= 6, f"sensor thresh <id> {which} <3 values>")
        shorts = ["lnr", "lcr", "lnc"] if which == "lower" else ["unc", "ucr", "unr"]
        pairs = list(zip(shorts, c.args[3:6], strict=True))
    else:
        need(which in by_short, f"Invalid threshold '{which}'")
        pairs = [(which, c.args[3])]
    out = [f"Locating sensor record '{sensor.name}'..."]
    for short, raw in pairs:
        try:
            val = float(raw)
        except ValueError:
            raise Usage(f"Invalid threshold value: {raw}") from None
        key, label = by_short[short]
        setattr(sensor.thresholds, key, val)
        out.append(f'Setting sensor "{sensor.name}" {label} threshold to {val:.3f}')
    return out


# sdr


def _sdr_line(name: str, num: int, st: str, ent: str, text: str, extended: bool) -> str:
    if extended:
        return f"{name:<17}| {num:02X}h | {st:<3} | {ent:>5} | {text}"
    return f"{name:<17}| {text:<17}| {st}"


def sdr_list(
    view: View,
    extended: bool,
    record: str = "all",
    kind: str | None = None,
    entity: str | None = None,
) -> list[str]:
    out = []
    if record in ("all", "full"):
        for sensor in view.node.chassis.sensors:
            if kind and TYPE_NAME[sensor.kind].lower() != kind.lower():
                continue
            ent = entity_id(sensor.entity)
            if entity and not (ent == entity or ent.split(".")[0] == entity):
                continue
            text, st = _reading_text(view, sensor)
            out.append(_sdr_line(sensor.name, sensor.number, st, ent, text, extended))
    if record in ("all", "compact", "event"):
        for d in discrete_sensors(view):
            if kind and d.type.lower() != kind.lower():
                continue
            if entity and not (d.entity == entity or d.entity.split(".")[0] == entity):
                continue
            text = d.state if extended else ("0x00" if d.status != "ns" else "no reading")
            out.append(_sdr_line(d.name, d.number, d.status, d.entity, text, extended))
    if not extended or kind or entity:
        return out
    if record in ("all", "mcloc"):
        out.append(_sdr_line("Sandbox BMC", 0x00, "ok", "6.1", "Dynamic MC @ 20h", True))
    if record in ("all", "fru"):
        for f in view.node.frus:
            ok = "ns" if (f.bus, f.addr) in view.dead_i2c else "ok"
            out.append(_sdr_line(f.name[:16], 0x00, ok, "7.1", f"Logical FRU @{f.id:02X}h", True))
    return out


def sdr_info(view: View) -> list[str]:
    count = len(view.node.chassis.sensors) + len(discrete_sensors(view)) + 1 + len(view.node.frus)
    return [
        "SDR Version                         : 0x51",
        f"Record Count                        : {count}",
        f"Free Space                          : {16384 - count * 64} bytes",
        "Most recent Addition                : 03/03/2025 09:00:00",
        "Most recent Erase                   : Not Available",
        "SDR overflow                        : no",
        "SDR Repository Update Support       : non-modal",
        "Delete SDR supported                : no",
        "Partial Add SDR supported           : no",
        "Reserve SDR repository supported    : yes",
        "SDR Repository Alloc info supported : yes",
    ]


def sdr_cmd(c: Cmd) -> list[str]:
    sub = c.arg(0, "list")
    if sub in ("list", "elist"):
        record = c.arg(1, "all")
        need(
            record in ("all", "full", "compact", "event", "mcloc", "fru", "generic"),
            "usage: sdr list|elist [all|full|compact|event|mcloc|fru|generic]",
        )
        return sdr_list(c.view, sub == "elist", record)
    if sub == "type":
        what = " ".join(c.args[1:])
        if not what or what == "list":
            lines = ["Sensor Types:"]
            for name, code in SENSOR_TYPES.items():
                lines.append(f"\t{name:<28} ({code:#04x})")
            return lines
        if what.lower().startswith("0x"):
            code = int(what, 16)
            what = next((k for k, v in SENSOR_TYPES.items() if v == code), what)
        return sdr_list(c.view, True, kind=what) or [f"Sensor type '{what}' not found"]
    if sub == "entity":
        need(len(c.args) > 1, "usage: sdr entity <id>[.<instance>]")
        return sdr_list(c.view, True, entity=c.args[1])
    if sub == "get":
        need(len(c.args) > 1, "usage: sdr get <sensor_id> ...")
        return sensor_get(c.view, c.args[1:])
    if sub == "info":
        return sdr_info(c.view)
    raise Usage(
        "usage: sdr <command> [options]\n"
        "   list | elist [all|full|compact|event|mcloc|fru|generic]\n"
        "   type [list|<sensor type>]\n"
        "   entity <id>[.<instance>]\n"
        "   get <sensor_id> ...\n"
        "   info"
    )


def sensor_cmd(c: Cmd) -> list[str]:
    sub = c.arg(0, "list")
    if sub == "list":
        return sensor_list(c.view)
    if sub == "get":
        need(len(c.args) > 1, "usage: sensor get <id> ...")
        return sensor_get(c.view, c.args[1:])
    if sub == "thresh":
        return sensor_thresh(c)
    raise Usage(
        "Sensor Commands:  list thresh get reading\n"
        "   list\n   get <id> ...\n   thresh <id> <threshold> <setting>"
    )
