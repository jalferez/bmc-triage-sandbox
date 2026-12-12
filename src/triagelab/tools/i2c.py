"""Mock i2cdetect / i2cget (i2c-tools style)."""

from __future__ import annotations

from triagelab.core.derive import View
from triagelab.core.models import I2cBus, SensorKind
from triagelab.tools.common import Env, Usage, confirm, int_arg


def _visible_buses(env: Env, view: View) -> list[I2cBus]:
    return [b for b in view.node.i2c.buses if b.owner.value == env.ctx]


def _bus(env: Env, view: View, bus_id: int) -> I2cBus:
    for b in _visible_buses(env, view):
        if b.id == bus_id:
            return b
    raise Usage(
        f"Error: Could not open file `/dev/i2c-{bus_id}' or `/dev/i2c/{bus_id}': "
        "No such file or directory"
    )


def _claimed(env: Env) -> bool:
    # on the BMC every chip is bound to a kernel driver, so i2cdetect shows UU
    return env.ctx == "bmc"


def live_register(view: View, bus: int, addr: int, reg: int) -> int:
    """Byte a chip returns for a register, using the live sensor reading when there is one."""
    for sensor in view.node.chassis.sensors:
        src = sensor.source
        if not src or (src.bus, src.addr, src.reg) != (bus, addr, reg):
            continue
        r = view.reading(sensor.id)
        if r.value is None:
            break
        v = r.value
        if sensor.kind is SensorKind.TEMPERATURE:
            return int(round(v)) & 0xFF
        if sensor.kind is SensorKind.FAN:
            return min(0xFF, int(round(v / 60)))
        if sensor.kind is SensorKind.POWER:
            return min(0xFF, int(round(v / 4)))
        if sensor.kind is SensorKind.VOLTAGE:
            return min(0xFF, int(round(v * 20 if v < 20 else v)))
    for dev in view.node.i2c_bus(bus).devices:
        if dev.addr == addr:
            return dev.registers.get(reg, 0x00)
    return 0x00


def i2cdetect(env: Env, args: list[str]) -> int:
    yes = "-y" in args
    rest = [a for a in args if a not in ("-y", "-r", "-q", "-a")]
    if "-l" in rest:
        with env.session() as s:
            for b in _visible_buses(env, s.view):
                kind = "smbus" if b.owner.value == "host" else "i2c"
                adapter = "SMBus adapter" if kind == "smbus" else "I2C adapter"
                print(f"i2c-{b.id}\t{kind:<10}\t{b.name:<32}\t{adapter}")
        return 0
    if len(rest) != 1:
        raise Usage(
            "Usage: i2cdetect [-y] [-a] [-q|-r] I2CBUS [FIRST LAST]\n"
            "       i2cdetect -l\n  I2CBUS is an integer"
        )
    bus_id = int_arg(rest[0], "I2C bus")

    with env.session() as s:
        _bus(env, s.view, bus_id)
    if not yes:
        print("WARNING! This program can confuse your I2C bus, cause data loss and worse!")
        print(f"I will probe file /dev/i2c-{bus_id}.")
        print("I will probe address range 0x08-0x77.")
        if not confirm("Continue?"):
            print("Aborting on user request.")
            return 0

    with env.session() as s:
        bus = _bus(env, s.view, bus_id)
        alive = {d.addr for d in bus.devices if (bus.id, d.addr) not in s.view.dead_i2c}
    print("     0  1  2  3  4  5  6  7  8  9  a  b  c  d  e  f")
    for row in range(0, 0x80, 0x10):
        cells = []
        for addr in range(row, row + 0x10):
            if addr < 0x08 or addr > 0x77:
                cells.append("  ")
            elif addr in alive:
                cells.append("UU" if _claimed(env) else f"{addr:02x}")
            else:
                cells.append("--")
        print(f"{row:02x}: " + " ".join(cells))
    return 0


def i2cget(env: Env, args: list[str]) -> int:
    flags = {a for a in args if a.startswith("-")}
    pos = [a for a in args if not a.startswith("-")]
    usage = (
        "Usage: i2cget [-f] [-y] [-a] I2CBUS CHIP-ADDRESS [DATA-ADDRESS [MODE]]\n"
        "  I2CBUS is an integer\n  ADDRESS is an integer (0x08 - 0x77)\n"
        "  MODE is one of:\n    b (read byte data, default)\n    w (read word data)"
    )
    if len(pos) < 2:
        raise Usage(usage)
    bus_id = int_arg(pos[0], "I2C bus")
    addr = int_arg(pos[1], "chip address")
    reg = int_arg(pos[2], "data address") if len(pos) > 2 else None
    mode = pos[3] if len(pos) > 3 else "b"
    if not 0x08 <= addr <= 0x77:
        raise Usage("Error: Chip address out of range (0x08-0x77)!")
    if mode not in ("b", "w"):
        raise Usage(usage)

    with env.session() as s:
        bus = _bus(env, s.view, bus_id)
    if "-y" not in flags:
        reg_txt = f"data address\n{reg:#04x}" if reg is not None else "current data address"
        print("WARNING! This program can confuse your I2C bus, cause data loss and worse!")
        print(
            f"I will read from device file /dev/i2c-{bus_id}, chip address {addr:#04x}, "
            f"{reg_txt}, using read {'word' if mode == 'w' else 'byte'} data."
        )
        if not confirm("Continue?"):
            print("Aborting on user request.")
            return 0

    with env.session() as s:
        bus = _bus(env, s.view, bus_id)
        present = any(d.addr == addr for d in bus.devices)
        if present and _claimed(env) and "-f" not in flags:
            print(f"Error: Could not set address to {addr:#04x}: Device or resource busy")
            return 1
        if not present or (bus.id, addr) in s.view.dead_i2c:
            print("Error: Read failed")
            return 2
        lo = live_register(s.view, bus.id, addr, reg or 0)
        if mode == "w":
            hi = live_register(s.view, bus.id, addr, (reg or 0) + 1)
            print(f"0x{(hi << 8) | lo:04x}")
        else:
            print(f"0x{lo:02x}")
    return 0
