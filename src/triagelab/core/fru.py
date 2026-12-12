"""IPMI FRU format: build the bytes stored in a FRU EEPROM and read them back.

Follows the public IPMI Platform Management FRU Information Storage spec
(common header, chassis/board/product areas, 8-bit ASCII type/length fields,
zero-sum checksums). ipmitool fru reads through decode(), so whatever i2cdump
shows in the EEPROM is exactly what fru print reports.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from triagelab.core.models import Fru

EEPROM_SIZE = 256
_EPOCH = datetime(1996, 1, 1, tzinfo=UTC)

CHASSIS_TYPES = {
    0x01: "Other",
    0x03: "Desktop",
    0x11: "Main Server Chassis",
    0x17: "Rack Mount Chassis",
    0x1C: "Blade Enclosure",
}


class FruError(ValueError):
    pass


def _tl(text: str) -> bytes:
    raw = text.encode("ascii", "replace")[:63]
    return bytes([0xC0 | len(raw)]) + raw


def _area(body: bytearray) -> bytes:
    body += b"\xc1"  # end of fields
    while (len(body) + 1) % 8:
        body += b"\x00"
    body[1] = (len(body) + 1) // 8
    body += bytes([(-sum(body)) & 0xFF])
    return bytes(body)


def encode(fru: Fru) -> bytes:
    areas: list[tuple[int, bytes]] = []  # (header slot, data)
    if fru.chassis:
        c = fru.chassis
        areas.append((2, _area(bytearray([1, 0, c.type]) + _tl(c.part) + _tl(c.serial))))
    if fru.board:
        b = fru.board
        minutes = int((b.mfg_date - _EPOCH).total_seconds() // 60)
        body = bytearray([1, 0, 0]) + minutes.to_bytes(3, "little")
        for v in (b.mfg, b.product, b.serial, b.part, ""):
            body += _tl(v)
        areas.append((3, _area(body)))
    if fru.product:
        p = fru.product
        body = bytearray([1, 0, 0])
        for v in (p.mfg, p.name, p.part, p.version, p.serial, p.asset_tag, ""):
            body += _tl(v)
        areas.append((4, _area(body)))

    header = bytearray([1, 0, 0, 0, 0, 0, 0])
    offset = 8
    data = b""
    for slot, area in areas:
        header[slot] = offset // 8
        data += area
        offset += len(area)
    header += bytes([(-sum(header)) & 0xFF])
    image = bytes(header) + data
    if len(image) > EEPROM_SIZE:
        raise FruError(f"FRU {fru.id} does not fit in {EEPROM_SIZE} bytes")
    return image + b"\xff" * (EEPROM_SIZE - len(image))


@dataclass
class Decoded:
    chassis: dict[str, str] = field(default_factory=dict)
    board: dict[str, str] = field(default_factory=dict)
    product: dict[str, str] = field(default_factory=dict)


def _fields(data: bytes, pos: int, count: int) -> list[str]:
    out = []
    for _ in range(count):
        tl = data[pos]
        if tl == 0xC1:
            break
        n = tl & 0x3F
        out.append(data[pos + 1 : pos + 1 + n].decode("ascii", "replace"))
        pos += 1 + n
    return out + [""] * (count - len(out))


def _checked(data: bytes, start: int) -> bytes:
    length = data[start + 1] * 8
    area = data[start : start + length]
    if len(area) != length or sum(area) & 0xFF:
        raise FruError("FRU area checksum error")
    return area


def decode(data: bytes) -> Decoded:
    if len(data) < 8 or data[0] != 0x01 or sum(data[:8]) & 0xFF:
        raise FruError("Invalid FRU header")
    out = Decoded()
    if data[2]:
        a = _checked(data, data[2] * 8)
        part, serial = _fields(a, 3, 2)
        out.chassis = {
            "type": CHASSIS_TYPES.get(a[2], f"Unknown ({a[2]:#x})"),
            "part": part,
            "serial": serial,
        }
    if data[3]:
        a = _checked(data, data[3] * 8)
        minutes = int.from_bytes(a[3:6], "little")
        mfg, product, serial, part = _fields(a, 6, 4)
        when = _EPOCH + timedelta(minutes=minutes)
        out.board = {
            "date": f"{when:%a %b} {when.day:>2} {when:%H:%M:%S %Y} UTC",
            "mfg": mfg,
            "product": product,
            "serial": serial,
            "part": part,
        }
    if data[4]:
        a = _checked(data, data[4] * 8)
        keys = ["mfg", "name", "part", "version", "serial", "asset_tag"]
        out.product = dict(zip(keys, _fields(a, 3, 6), strict=True))
    return out
