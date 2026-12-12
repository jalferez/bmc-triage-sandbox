"""Mock i2c-tools: i2cdetect, i2cget, i2cset, i2cdump."""

from __future__ import annotations

from triagelab.core import i2cmap
from triagelab.core.derive import View
from triagelab.core.i2cmap import I2cError
from triagelab.core.models import I2cBus
from triagelab.tools.common import Env, Usage, confirm, int_arg

WARNING = "WARNING! This program can confuse your I2C bus, cause data loss and worse!"


def visible_buses(ctx: str, view: View) -> list[I2cBus]:
    return [b for b in view.node.i2c.buses if b.owner.value == ctx]


def get_bus(ctx: str, view: View, bus_id: int) -> I2cBus:
    for b in visible_buses(ctx, view):
        if b.id == bus_id:
            return b
    raise Usage(
        f"Error: Could not open file `/dev/i2c-{bus_id}' or `/dev/i2c/{bus_id}': "
        "No such file or directory"
    )


def _claimed(env: Env) -> bool:
    # on the BMC every chip is bound to a kernel driver (shows as UU)
    return env.ctx == "bmc"


def _split(args: list[str]) -> tuple[set[str], list[str]]:
    flags, pos = set(), []
    for a in args:
        if a.startswith("-") and len(a) > 1 and not a[1:].isdigit():
            flags.update(f"-{c}" for c in a[1:])
        else:
            pos.append(a)
    return flags, pos


def _check_addr(addr: int) -> None:
    if not 0x08 <= addr <= 0x77:
        raise Usage("Error: Chip address out of range (0x08-0x77)!")


def _busy(env: Env, bus: I2cBus, addr: int, flags: set[str]) -> bool:
    present = any(d.addr == addr for d in bus.devices)
    if present and _claimed(env) and "-f" not in flags:
        print(f"Error: Could not set address to {addr:#04x}: Device or resource busy")
        return True
    return False


# i2cdetect


FUNCS = [
    ("I2C", "yes"),
    ("SMBus Quick Command", "yes"),
    ("SMBus Send Byte", "yes"),
    ("SMBus Receive Byte", "yes"),
    ("SMBus Write Byte", "yes"),
    ("SMBus Read Byte", "yes"),
    ("SMBus Write Word", "yes"),
    ("SMBus Read Word", "yes"),
    ("SMBus Process Call", "no"),
    ("SMBus Block Write", "yes"),
    ("SMBus Block Read", "no"),
    ("SMBus Block Process Call", "no"),
    ("SMBus PEC", "yes"),
    ("I2C Block Write", "yes"),
    ("I2C Block Read", "yes"),
]


def i2cdetect(env: Env, args: list[str]) -> int:
    flags, pos = _split(args)
    if "-l" in flags:
        with env.session() as s:
            for b in visible_buses(env.ctx, s.view):
                kind = "smbus" if b.owner.value == "host" else "i2c"
                adapter = "SMBus adapter" if kind == "smbus" else "I2C adapter"
                print(f"i2c-{b.id}\t{kind:<10}\t{b.name:<32}\t{adapter}")
        return 0
    if not pos:
        raise Usage(
            "Usage: i2cdetect [-y] [-a] [-q|-r] I2CBUS [FIRST LAST]\n"
            "       i2cdetect -F I2CBUS\n"
            "       i2cdetect -l\n"
            "  I2CBUS is an integer"
        )
    bus_id = int_arg(pos[0], "I2C bus")
    first, last = 0x08, 0x77
    if len(pos) >= 3:
        first, last = int_arg(pos[1], "first address"), int_arg(pos[2], "last address")
        if "-a" in flags:
            first, last = max(0, first), min(0x7F, last)
        else:
            first, last = max(0x03, first), min(0x77, last)
    elif "-a" in flags:
        first, last = 0x00, 0x7F

    with env.session() as s:
        get_bus(env.ctx, s.view, bus_id)
    if "-F" in flags:
        print(f"Functionalities implemented by /dev/i2c-{bus_id}:")
        for name, ok in FUNCS:
            print(f"{name:<36}{ok}")
        return 0
    if "-y" not in flags:
        print(WARNING)
        print(f"I will probe file /dev/i2c-{bus_id}.")
        print(f"I will probe address range {first:#04x}-{last:#04x}.")
        if not confirm("Continue?"):
            print("Aborting on user request.")
            return 0

    with env.session() as s:
        bus = get_bus(env.ctx, s.view, bus_id)
        alive = {d.addr for d in bus.devices if (bus.id, d.addr) not in s.view.dead_i2c}
    print("     0  1  2  3  4  5  6  7  8  9  a  b  c  d  e  f")
    for row in range(0, 0x80, 0x10):
        cells = []
        for addr in range(row, row + 0x10):
            if addr < first or addr > last:
                cells.append("  ")
            elif addr in alive:
                cells.append("UU" if _claimed(env) else f"{addr:02x}")
            else:
                cells.append("--")
        print(f"{row:02x}: " + " ".join(cells))
    return 0


# i2cget


GET_USAGE = (
    "Usage: i2cget [-f] [-y] [-a] I2CBUS CHIP-ADDRESS [DATA-ADDRESS [MODE]]\n"
    "  I2CBUS is an integer\n"
    "  ADDRESS is an integer (0x08 - 0x77)\n"
    "  MODE is one of:\n"
    "    b (read byte data, default)\n"
    "    w (read word data)\n"
    "    c (write byte/read byte)"
)


def i2cget(env: Env, args: list[str]) -> int:
    flags, pos = _split(args)
    if len(pos) < 2:
        raise Usage(GET_USAGE)
    bus_id = int_arg(pos[0], "I2C bus")
    addr = int_arg(pos[1], "chip address")
    reg = int_arg(pos[2], "data address") if len(pos) > 2 else None
    mode = pos[3] if len(pos) > 3 else "b"
    _check_addr(addr)
    if mode not in ("b", "w", "c"):
        raise Usage(GET_USAGE)

    with env.session() as s:
        get_bus(env.ctx, s.view, bus_id)
    if "-y" not in flags:
        what = "read word data" if mode == "w" else "read byte data"
        where = f"data address\n{reg:#04x}" if reg is not None else "current data address"
        print(WARNING)
        print(
            f"I will read from device file /dev/i2c-{bus_id}, chip address {addr:#04x}, "
            f"{where}, using {what}."
        )
        if not confirm("Continue?"):
            print("Aborting on user request.")
            return 0

    with env.session() as s:
        bus = get_bus(env.ctx, s.view, bus_id)
        if _busy(env, bus, addr, flags):
            return 1
        try:
            val = i2cmap.read(s.view, bus_id, addr, reg or 0, word=mode == "w")
        except I2cError:
            print("Error: Read failed")
            return 2
    print(f"0x{val:04x}" if mode == "w" else f"0x{val:02x}")
    return 0


# i2cset


SET_USAGE = (
    "Usage: i2cset [-f] [-y] [-m MASK] [-r] [-a] I2CBUS CHIP-ADDRESS DATA-ADDRESS [VALUE] [MODE]\n"
    "  I2CBUS is an integer\n"
    "  ADDRESS is an integer (0x08 - 0x77)\n"
    "  MODE is one of:\n"
    "    b (byte data, default)\n"
    "    w (word data)"
)


def i2cset(env: Env, args: list[str]) -> int:
    flags, pos = _split(args)
    if len(pos) < 4:
        raise Usage(SET_USAGE)
    bus_id = int_arg(pos[0], "I2C bus")
    addr = int_arg(pos[1], "chip address")
    reg = int_arg(pos[2], "data address")
    value = int_arg(pos[3], "data value")
    mode = pos[4] if len(pos) > 4 else "b"
    _check_addr(addr)
    if mode not in ("b", "w") or not 0 <= reg <= 0xFF:
        raise Usage(SET_USAGE)
    if value > (0xFFFF if mode == "w" else 0xFF) or value < 0:
        raise Usage("Error: Data value out of range!")

    with env.session() as s:
        get_bus(env.ctx, s.view, bus_id)
    if "-y" not in flags:
        print(WARNING)
        if 0x50 <= addr <= 0x57:
            print("DANGEROUS! Writing to a serial EEPROM on a memory DIMM")
            print("may render your memory USELESS and make your system UNBOOTABLE!")
        print(
            f"I will write to device file /dev/i2c-{bus_id}, chip address {addr:#04x}, "
            f"data address\n{reg:#04x}, data {value:#04x}, mode {'word' if mode == 'w' else 'byte'}"
            "."
        )
        if not confirm("Continue?"):
            print("Aborting on user request.")
            return 0

    with env.session() as s:
        bus = get_bus(env.ctx, s.view, bus_id)
        if _busy(env, bus, addr, flags):
            return 1
        try:
            i2cmap.write(s.node, s.view, bus_id, addr, reg, value & 0xFF)
            if mode == "w":
                i2cmap.write(s.node, s.view, bus_id, addr, reg + 1, value >> 8)
        except I2cError:
            print("Error: Write failed")
            return 1
        if "-r" in flags:
            back = i2cmap.read(s.refresh(), bus_id, addr, reg, word=mode == "w")
            if back == value:
                print(f"Value 0x{value:02x} written, readback matched")
            else:
                print(f"Warning - data mismatch - wrote 0x{value:02x}, read back 0x{back:02x}")
    return 0


# i2cdump


DUMP_USAGE = (
    "Usage: i2cdump [-f] [-y] [-r first-last] [-a] I2CBUS ADDRESS [MODE]\n"
    "  I2CBUS is an integer\n"
    "  ADDRESS is an integer (0x08 - 0x77)\n"
    "  MODE is one of:\n"
    "    b (byte, default)\n"
    "    w (word)"
)


def _ascii(b: int | None) -> str:
    if b is None:
        return "X"
    if b in (0x00, 0xFF):
        return "."
    if 0x20 <= b < 0x7F:
        return chr(b)
    return "?"


def i2cdump(env: Env, args: list[str]) -> int:
    rng = None
    if "-r" in args:
        i = args.index("-r")
        if i + 1 >= len(args):
            raise Usage(DUMP_USAGE)
        rng = args[i + 1]
        args = args[:i] + args[i + 2 :]
    flags, pos = _split(args)
    if len(pos) < 2:
        raise Usage(DUMP_USAGE)
    bus_id = int_arg(pos[0], "I2C bus")
    addr = int_arg(pos[1], "chip address")
    mode = pos[2] if len(pos) > 2 else "b"
    _check_addr(addr)
    if mode not in ("b", "w"):
        raise Usage(DUMP_USAGE)
    first, last = 0x00, 0xFF
    if rng:
        try:
            a, b = rng.split("-")
            first, last = int(a, 0), int(b, 0)
        except ValueError:
            raise Usage("Error: Invalid range parameter!") from None

    with env.session() as s:
        get_bus(env.ctx, s.view, bus_id)
    if "-y" not in flags:
        print(WARNING)
        print(
            f"I will probe file /dev/i2c-{bus_id}, address {addr:#04x}, mode "
            f"{'word' if mode == 'w' else 'byte'}"
        )
        if not confirm("Continue?"):
            print("Aborting on user request.")
            return 0

    with env.session() as s:
        bus = get_bus(env.ctx, s.view, bus_id)
        if _busy(env, bus, addr, flags):
            return 1
        data = i2cmap.dump(s.view, bus_id, addr)

    if mode == "w":
        print("     0,8  1,9  2,a  3,b  4,c  5,d  6,e  7,f")
        for row in range(0, 0x100, 8):
            cells = []
            for reg in range(row, row + 8):
                lo, hi = data[reg], data[(reg + 1) & 0xFF]
                if not first <= reg <= last:
                    cells.append("    ")
                elif lo is None or hi is None:
                    cells.append("XXXX")
                else:
                    cells.append(f"{(hi << 8) | lo:04x}")
            print(f"{row:02x}: " + " ".join(cells))
        return 0

    print("No size specified (using byte-data access)")
    print("     0  1  2  3  4  5  6  7  8  9  a  b  c  d  e  f    0123456789abcdef")
    for row in range(0, 0x100, 0x10):
        if row + 0xF < first or row > last:
            continue
        cells, text = [], []
        for reg in range(row, row + 0x10):
            b = data[reg]
            if not first <= reg <= last:
                cells.append("  ")
                text.append(" ")
            else:
                cells.append("XX" if b is None else f"{b:02x}")
                text.append(_ascii(b))
        print(f"{row:02x}: " + " ".join(cells) + "    " + "".join(text))
    return 0
