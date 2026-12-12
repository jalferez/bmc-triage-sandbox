"""Node state models.

Stores the persistent hardware state plus any active faults. What the tools
actually show gets computed from this, so faults never overwrite baseline data.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


# enums


class PowerState(StrEnum):
    ON = "On"
    OFF = "Off"
    POWERING_ON = "PoweringOn"
    POWERING_OFF = "PoweringOff"


class BootProgress(StrEnum):
    # subset of Redfish BootProgress values
    NONE = "None"
    PRIMARY_PROCESSOR_INIT = "PrimaryProcessorInitializationStarted"
    MEMORY_INIT = "MemoryInitializationStarted"
    PCI_RESOURCE_CONFIG = "PCIResourceConfigStarted"
    OS_BOOT_STARTED = "OSBootStarted"
    OS_RUNNING = "OSRunning"


class Health(StrEnum):
    OK = "OK"
    WARNING = "Warning"
    CRITICAL = "Critical"


class ManagerState(StrEnum):
    ENABLED = "Enabled"
    REBOOTING = "Rebooting"
    UNAVAILABLE = "Unavailable"


class SensorKind(StrEnum):
    TEMPERATURE = "temperature"
    VOLTAGE = "voltage"
    FAN = "fan"
    POWER = "power"
    CURRENT = "current"


class BusOwner(StrEnum):
    BMC = "bmc"
    HOST = "host"


class LogName(StrEnum):
    SEL = "sel"
    DMESG = "dmesg"
    EVENT = "event"


class Severity(StrEnum):
    OK = "OK"
    WARNING = "Warning"
    CRITICAL = "Critical"


# system


class Cpu(_Model):
    id: str
    model: str
    cores: int
    temp_sensor: str
    status: Health = Health.OK


class Dimm(_Model):
    slot: str
    size_gb: int
    speed_mts: int
    present: bool = True
    status: Health = Health.OK
    temp_sensor: str | None = None


class System(_Model):
    id: str = "node01"
    model: str = "Sandbox Compute Node SCN-1"
    serial: str = "SBX0000001"
    bios_version: str = "SBX-BIOS 2.3.1"
    power_state: PowerState = PowerState.ON
    boot_progress: BootProgress = BootProgress.OS_RUNNING
    post_code: int = 0x00
    host_boot_at: datetime | None = None  # dmesg t=0
    os_name: str = "Sandbox Linux 6.8.0-sbx"
    cpus: list[Cpu]
    dimms: list[Dimm]


# manager


class Manager(_Model):
    id: str = "bmc"
    model: str = "Sandbox BMC"
    firmware_version: str = "1.4.2-sandbox"
    state: ManagerState = ManagerState.ENABLED
    booted_at: datetime | None = None
    ip_address: str = "192.0.2.10"
    mac_address: str = "02:00:5e:10:00:01"


# chassis


class Thresholds(_Model):
    lower_nr: float | None = None
    lower_c: float | None = None
    lower_nc: float | None = None
    upper_nc: float | None = None
    upper_c: float | None = None
    upper_nr: float | None = None


class I2cSource(_Model):
    bus: int
    addr: int
    reg: int = 0x00


class Sensor(_Model):
    id: str
    name: str
    number: int  # ipmi sensor number
    kind: SensorKind
    unit: str
    base: float  # normal reading
    thresholds: Thresholds = Field(default_factory=Thresholds)
    entity: str | None = None  # FAN1, CPU0, PSU1...
    source: I2cSource | None = None


class Fan(_Model):
    id: str
    name: str
    sensor: str
    present: bool = True
    hotswap: bool = True


class Psu(_Model):
    id: str
    name: str
    model: str
    capacity_w: int
    present: bool = True
    ac_present: bool = True
    hotswap: bool = True
    sensors: list[str] = Field(default_factory=list)


class Chassis(_Model):
    id: str = "chassis1"
    model: str = "Sandbox 1U Chassis"
    intrusion: str = "Normal"
    fans: list[Fan]
    psus: list[Psu]
    sensors: list[Sensor]


# i2c


class I2cDevice(_Model):
    addr: int
    model: str
    role: str
    registers: dict[int, int] = Field(default_factory=dict)

    @field_validator("addr")
    @classmethod
    def _seven_bit(cls, v: int) -> int:
        if not 0x03 <= v <= 0x77:
            raise ValueError(f"I2C 7-bit address out of range: {v:#x}")
        return v


class I2cBus(_Model):
    id: int
    name: str
    owner: BusOwner
    speed_khz: int = 100
    devices: list[I2cDevice] = Field(default_factory=list)


class I2c(_Model):
    buses: list[I2cBus]


# pcie


class PcieLink(_Model):
    cap_speed_gts: float  # LnkCap
    cap_width: int
    sta_speed_gts: float  # LnkSta (negotiated)
    sta_width: int


class Aer(_Model):
    correctable: int = 0
    nonfatal: int = 0
    fatal: int = 0


class PcieDevice(_Model):
    bdf: str
    name: str
    kind: str  # "host_bridge" | "root_port" | "endpoint"
    vendor_id: int
    device_id: int
    class_code: int  # 24-bit PCI class code
    parent: str | None = None
    slot: str | None = None
    driver: str | None = None
    link: PcieLink | None = None
    aer: Aer = Field(default_factory=Aer)
    status: Health = Health.OK


class Pcie(_Model):
    devices: list[PcieDevice]


# faults


class Fault(_Model):
    id: str
    type: str
    target: str
    params: dict[str, Any] = Field(default_factory=dict)
    injected_at: datetime
    resolved: bool = False


# node


class NodeState(_Model):
    schema_version: int = 1
    node_id: str = "node01"
    system: System
    manager: Manager
    chassis: Chassis
    i2c: I2c
    pcie: Pcie
    faults: list[Fault] = Field(default_factory=list)
    sim_last_tick: datetime | None = None

    # each of these is saved as its own JSON doc
    SUBSYSTEMS: ClassVar[tuple[str, ...]] = (
        "system",
        "manager",
        "chassis",
        "i2c",
        "pcie",
        "faults",
    )

    def sensor(self, sensor_id: str) -> Sensor:
        for s in self.chassis.sensors:
            if s.id == sensor_id:
                return s
        raise KeyError(sensor_id)

    def pcie_device(self, key: str) -> PcieDevice:
        # accepts full BDF, short BDF ("3b:00.0") or slot name
        for d in self.pcie.devices:
            if key in (d.bdf, d.bdf.removeprefix("0000:"), d.slot):
                return d
        raise KeyError(key)

    def i2c_bus(self, bus_id: int) -> I2cBus:
        for b in self.i2c.buses:
            if b.id == bus_id:
                return b
        raise KeyError(bus_id)


# logs


class LogEntry(_Model):
    # shared by SEL, dmesg and the event log; SEL-only fields are optional
    id: int | None = None
    log: LogName
    ts: datetime
    severity: Severity = Severity.OK
    message: str
    sensor: str | None = None  # display name, e.g. "FAN2"
    sensor_type: str | None = None  # e.g. "Fan", "Temperature", "Memory"
    direction: str | None = None  # "Asserted" | "Deasserted"
    data: dict[str, Any] = Field(default_factory=dict)
