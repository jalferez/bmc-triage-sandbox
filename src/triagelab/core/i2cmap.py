"""Register maps: what each I2C chip returns when you read it.

Used by i2cget/i2cdump/i2cset and by ipmitool i2c/spd/raw, so every path to a
chip gives the same answer. Values come from the live sensor readings where
the chip has one.

Encodings (documented in docs/COMMANDS.md):
  SBX-TMP-A      reg 0x00 = temperature in whole degrees C
  SBX-VMON12     reg 0x02-0x0a = volts * 20
  SBX-LEAK6      reg 0x00 wet mask, 0x01 open mask, 0x02 channels, 0x03 enabled mask,
                 0x04 response (1 = power off), 0x10-0x15 sense level per channel
  SBX-CLM        reg 0x10 flow (L/min * 10), 0x11/0x12 pressure in/out (kPa),
                 0x13/0x14 coolant temp in/out (C)
  PMBus devices  standard command codes, LINEAR11 / LINEAR16 words
  SBX-RTC        BCD clock registers 0x00-0x06
  SBX-EE256      FRU EEPROM in IPMI FRU format (write protected)
"""

from __future__ import annotations

from triagelab.core import fru as frufmt
from triagelab.core.derive import View
from triagelab.core.models import I2cDevice, NodeState, SensorKind

VOUT_MODE_EXP = -9  # LINEAR16 exponent reported in VOUT_MODE (0x20)

PSU_VOUT_SHUTDOWN_STATUS = 0x8840  # VOUT, POWER_GOOD#, OFF
_PMBUS_STATIC = {0x19: 0xB0, 0x98: 0x22}  # CAPABILITY, PMBUS_REVISION


class I2cError(Exception):
    pass


def linear11(value: float) -> int:
    if value == 0:
        return 0
    for exp in range(-16, 16):
        mant = round(value / (2**exp))
        if -1024 <= mant <= 1023:
            return ((exp & 0x1F) << 11) | (mant & 0x7FF)
    raise ValueError(value)


def from_linear11(word: int) -> float:
    exp = (word >> 11) & 0x1F
    mant = word & 0x7FF
    if exp > 15:
        exp -= 32
    if mant > 1023:
        mant -= 2048
    return mant * (2.0**exp)


def _bcd(n: int) -> int:
    return ((n // 10) << 4) | (n % 10)


def find_device(node: NodeState, bus: int, addr: int) -> I2cDevice | None:
    for b in node.i2c.buses:
        if b.id == bus:
            for d in b.devices:
                if d.addr == addr:
                    return d
    return None


def _sensor_at(view: View, bus: int, addr: int, reg: int) -> float | None:
    for s in view.node.chassis.sensors:
        src = s.source
        if src and (src.bus, src.addr, src.reg) == (bus, addr, reg):
            # the chip's own value, even when the BMC shows something else
            return view.raw.get(s.id, view.reading(s.id).value)
    return None


def _fru_for(view: View, bus: int, addr: int):
    return next((f for f in view.node.frus if (f.bus, f.addr) == (bus, addr)), None)


def _pmbus_words(view: View, bus: int, addr: int, dev: I2cDevice) -> dict[int, int]:
    words: dict[int, int] = dict(_PMBUS_STATIC)
    host_on = view.node.system.power_state.value == "On"
    if "VR" in dev.model:
        vout = _sensor_at(view, bus, addr, 0x8B) or 0.0
        temp = _sensor_at(view, bus, addr, 0x8D)
        iout = 38.5 if host_on else 0.0
        words[0x20] = VOUT_MODE_EXP & 0x1F
        words[0x8B] = round(vout * 2**-VOUT_MODE_EXP)
        words[0x8C] = linear11(iout)
        words[0x8D] = linear11(temp if temp is not None else 0.0)
        words[0x96] = linear11(vout * iout)
    else:
        vin = _sensor_at(view, bus, addr, 0x88) or 0.0
        pin = _sensor_at(view, bus, addr, 0x97) or 0.0
        vout = _sensor_at(view, bus, addr, 0x8B)
        vout = vout if vout is not None else (12.05 if host_on else 12.0)
        words[0x20] = VOUT_MODE_EXP & 0x1F
        words[0x88] = linear11(vin)
        iout = _sensor_at(view, bus, addr, 0x8C)
        temp = _sensor_at(view, bus, addr, 0x8D)
        words[0x89] = linear11(pin / vin if vin else 0.0)
        words[0x8B] = round(vout * 2**-VOUT_MODE_EXP)
        words[0x8C] = linear11(iout if iout is not None else 0.0)
        words[0x8D] = linear11(temp if temp is not None else 0.0)
        words[0x96] = linear11(pin * 0.94)
        words[0x97] = linear11(pin)
    words[0x79] = 0x0000  # STATUS_WORD, all clear
    if dev.fru in view.psu_failed:
        # output undervoltage fault, output off, power not good
        words[0x79] = PSU_VOUT_SHUTDOWN_STATUS
        words[0x7A] = 0x10  # STATUS_VOUT: VOUT_UV_FAULT
        words[0x78] = 0x40  # STATUS_BYTE: OFF
    elif dev.fru in view.psu_warn:
        words[0x79] = 0x8000  # VOUT
        words[0x7A] = 0x20  # STATUS_VOUT: VOUT_UV_WARNING
    elif dev.fru in view.psu_updating:
        words[0x79] = 0x0840  # POWER_GOOD# + OFF: output off while it flashes
        words[0x78] = 0x40
    if dev.fru in view.psu_lost:
        # no input: INPUT, POWER_GOOD#, OFF and VIN_UV bits; STATUS_INPUT says VIN_UV_FAULT
        words[0x79] = 0x2848
        words[0x7C] = 0x10
        words[0x78] = 0x48  # STATUS_BYTE: OFF + VIN_UV
    return words


def read(view: View, bus: int, addr: int, reg: int, word: bool = False) -> int:
    """Read a byte (or a little-endian word) from a chip. Raises I2cError on NAK."""
    dev = find_device(view.node, bus, addr)
    if dev is None or (bus, addr) in view.dead_i2c:
        raise I2cError("NAK")
    m = dev.model

    if "PMBUS" in m:
        words = _pmbus_words(view, bus, addr, dev)
        w = words.get(reg, dev.registers.get(reg, 0x00))
        return w if word else w & 0xFF

    if m == "SBX-EE256":
        f = _fru_for(view, bus, addr)
        img = frufmt.encode(f) if f else b"\xff" * 256
        return _from_image(img, reg, word)

    if m == "SBX-RTC":
        t = view.now
        rtc = [t.second, t.minute, t.hour, t.isoweekday(), t.day, t.month, t.year % 100]
        img = bytes(_bcd(x) for x in rtc) + bytes(256 - 7)
        return _from_image(img, reg, word)

    if m == "SBX-LEAK6":
        return _from_image(_leak_regs(view), reg, word)

    if m == "SBX-GPU-SMB":
        return _from_image(_gpu_regs(view, dev), reg, word)

    val = _live_byte(view, bus, addr, reg, dev)
    if word:
        hi = _live_byte(view, bus, addr, (reg + 1) & 0xFF, dev)
        return (hi << 8) | val
    return val


def _leak_regs(view: View) -> bytes:
    regs = bytearray(256)
    cooling = view.node.chassis.cooling
    for ls in cooling.leak_sensors:
        st = view.leaks.get(ls.name, "dry")
        bit = 1 << ls.channel
        if st == "wet":
            regs[0x00] |= bit
        if st == "open":
            regs[0x01] |= bit
        regs[0x10 + ls.channel] = {"wet": 0x12, "open": 0xFF}.get(st, 0xF0)
        regs[0x03] |= bit
    regs[0x02] = len(cooling.leak_sensors)
    regs[0x04] = 1 if cooling.leak_response == "power-off" else 0
    return bytes(regs)


# SBX-GPU-SMB status byte (reg 0x10)
GPU_ST_SLOWDOWN = 0x01
GPU_ST_REMAP_PENDING = 0x04
GPU_ST_REMAP_FAILED = 0x08
GPU_ST_LINK_DOWN = 0x10
GPU_ST_RESET_NEEDED = 0x20


def _gpu_regs(view: View, dev: I2cDevice) -> bytes:
    """A GPU's management controller: temps, power, status flags, error counts."""
    regs = bytearray(256)
    g = next((x for x in view.node.system.gpus if x.id == dev.fru), None)
    if g is None:
        return bytes(regs)
    gv = view.gpus[g.id]
    rd = view.readings

    def val(sid: str) -> float:
        r = rd.get(sid)
        return r.value if r is not None and r.value is not None else 0.0

    regs[0x00] = int(round(val(g.temp_sensor))) & 0xFF
    regs[0x01] = int(round(val(g.hbm_sensor))) & 0xFF
    watts = int(round(val(g.power_sensor)))
    regs[0x02], regs[0x03] = watts & 0xFF, (watts >> 8) & 0xFF  # little-endian word
    regs[0x04], regs[0x05] = g.power_cap_w & 0xFF, g.power_cap_w >> 8
    st = 0
    st |= GPU_ST_SLOWDOWN if gv.slowdown else 0
    st |= GPU_ST_REMAP_PENDING if gv.remap_pending else 0
    st |= GPU_ST_REMAP_FAILED if gv.remap_failed else 0
    st |= GPU_ST_LINK_DOWN if gv.lost else 0
    st |= GPU_ST_RESET_NEEDED if gv.needs_reset else 0
    regs[0x10] = st
    regs[0x11] = min(0xFF, g.remapped_ce)
    regs[0x12] = min(0xFF, g.remapped_ue)
    regs[0x14], regs[0x15] = min(0xFFFF, gv.ce_agg) & 0xFF, min(0xFFFF, gv.ce_agg) >> 8
    regs[0x16] = min(0xFF, gv.ue_agg)
    regs[0x20] = int(g.id[-1])  # GPU index
    regs[0x21] = g.hbm_gb
    return bytes(regs)


def _from_image(img: bytes, reg: int, word: bool) -> int:
    lo = img[reg & 0xFF]
    if not word:
        return lo
    return (img[(reg + 1) & 0xFF] << 8) | lo


def _live_byte(view: View, bus: int, addr: int, reg: int, dev: I2cDevice) -> int:
    v = _sensor_at(view, bus, addr, reg)
    if dev.model == "SBX-TMP-A":
        defaults = {0x01: 0x60, 0x02: 0x4B, 0x03: 0x50}
        if reg == 0x00 and v is not None:
            return int(round(v)) & 0xFF
        return dev.registers.get(reg, defaults.get(reg, 0x00))
    if v is not None:
        kind = next(
            s.kind
            for s in view.node.chassis.sensors
            if s.source and (s.source.bus, s.source.addr, s.source.reg) == (bus, addr, reg)
        )
        if kind is SensorKind.FLOW:
            return min(0xFF, int(round(v * 10)))
        if kind is SensorKind.VOLTAGE:
            return min(0xFF, int(round(v * 20)))
        return min(0xFF, int(round(v)))
    return dev.registers.get(reg, 0x00)


def write(node: NodeState, view: View, bus: int, addr: int, reg: int, value: int) -> None:
    dev = find_device(node, bus, addr)
    if dev is None or (bus, addr) in view.dead_i2c:
        raise I2cError("NAK")
    if dev.model == "SBX-EE256":
        raise I2cError("write protected")
    dev.registers[reg & 0xFF] = value & 0xFF


def dump(view: View, bus: int, addr: int) -> list[int | None]:
    """256 register bytes, None where the read failed."""
    out: list[int | None] = []
    for reg in range(256):
        try:
            out.append(read(view, bus, addr, reg))
        except I2cError:
            out.append(None)
    return out
