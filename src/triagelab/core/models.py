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
    SETUP_ENTERED = "SetupEntered"  # sitting in Setup, Boot Manager or the UEFI shell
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
    POWER = "power"
    CURRENT = "current"
    FLOW = "flow"
    PRESSURE = "pressure"


class BusOwner(StrEnum):
    BMC = "bmc"
    HOST = "host"


class LogName(StrEnum):
    SEL = "sel"
    DMESG = "dmesg"
    EVENT = "event"
    JOURNAL = "journal"  # BMC's own system journal
    FWHISTORY = "fwhistory"  # firmware version changes, oldest first


class Severity(StrEnum):
    OK = "OK"
    WARNING = "Warning"
    CRITICAL = "Critical"


# UEFI firmware


class BootOption(_Model):
    num: int  # Boot####
    desc: str
    kind: str  # os | pxe | shell | usb
    device: str  # nvme0 | nic0 | nic1 | usb0 | builtin
    file: str = ""  # loader path on that device's ESP
    active: bool = True


def _default_boot_options() -> list[BootOption]:
    return [
        BootOption(
            num=0,
            desc="Sandbox Linux",
            kind="os",
            device="nvme0",
            file="\\EFI\\sandbox\\shimx64.efi",
        ),
        BootOption(num=1, desc="UEFI PXEv4 (NX-100 Port 0)", kind="pxe", device="nic0"),
        BootOption(num=2, desc="UEFI PXEv6 (NX-100 Port 0)", kind="pxe", device="nic0"),
        BootOption(num=3, desc="UEFI USB: SBX-TOOLS", kind="usb", device="usb0", file=""),
        BootOption(num=4, desc="UEFI Internal Shell", kind="shell", device="builtin"),
    ]


class Firmware(_Model):
    boot_options: list[BootOption] = Field(default_factory=_default_boot_options)
    boot_order: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4])
    boot_next: int | None = None
    timeout_s: int = 3
    secure_boot: bool = True
    hyperthreading: bool = True
    virtualization: bool = True
    sriov: bool = False
    pxe_enabled: bool = True
    power_profile: str = "performance"  # performance | balanced | efficiency
    setup_on_next_boot: bool = False  # OsIndications from the OS (systemctl --firmware-setup)
    esp_files: dict[str, str] = Field(default_factory=dict)  # files written from the shell

    def option(self, num: int) -> BootOption | None:
        return next((o for o in self.boot_options if o.num == num), None)


# system


class Cpu(_Model):
    id: str
    model: str
    cores: int
    temp_sensor: str
    status: Health = Health.OK


class MemoryChip(_Model):
    loc: str  # CPU0_MEM2: soldered package 2 on CPU0's module
    size_gb: int
    speed_mts: int
    present: bool = True
    status: Health = Health.OK
    temp_sensor: str | None = None


class Gpu(_Model):
    """One accelerator module on the GPU baseboard. HBM sits on the package with it."""

    id: str  # GPU0
    model: str
    serial: str
    slot: str  # its PcieDevice.slot, also the part you reseat/replace
    hbm_gb: int = 96
    hbm_stacks: int = 4
    power_cap_w: int = 700
    temp_sensor: str
    hbm_sensor: str
    power_sensor: str
    cpu: str = "CPU0"  # the CPU its PCIe link hangs off
    # row remapping history lives on the GPU itself, so it survives resets and reboots
    remapped_ce: int = 0  # rows retired for repeated correctable errors
    remapped_ue: int = 0  # rows retired after an uncorrectable error
    ce_total: int = 0  # aggregate (lifetime) error counts
    ue_total: int = 0
    reset_at: datetime | None = None  # last GPU-only reset, volatile counters restart here


class System(_Model):
    id: str = "node01"
    model: str = "Sandbox Compute Node SCN-1"
    serial: str = "SBX0000001"
    bios_version: str = "SBX-BIOS 2.3.1"
    power_state: PowerState = PowerState.ON
    boot_progress: BootProgress = BootProgress.OS_RUNNING
    post_code: int = 0x00
    power_on_at: datetime | None = None  # when POST started
    host_boot_at: datetime | None = None  # dmesg t=0
    os_name: str = "Sandbox Linux 6.8.0-sbx"
    restore_policy: str = "previous"  # always-on | always-off | previous
    last_restart_cause: str = "power-up via power push button"
    boot_override: str = "none"  # none | pxe | disk | safe | diag | cdrom | bios
    boot_override_persistent: bool = False
    current_boot_device: str = "disk"  # what the current/last boot used
    poh_base_h: int = 10950  # power-on hours before this sandbox started
    identify_until: datetime | None = None
    identify_forced: bool = False
    power_limit_w: int = 0
    power_limit_active: bool = False
    # firmware: where POST stopped (setup | bootmgr | shell | noboot), None = booting on
    fw_stop: str | None = None
    os_delay_s: float = 0.0  # time spent in firmware before the OS loader started
    boot_entry: int | None = None  # Boot#### the current boot is using
    boot_attempts: list[int] = Field(default_factory=list)  # options tried this boot, in order
    # one-off message POST prints on the next boot ("CMOS checksum error...")
    post_notice: str | None = None
    rtc_lost: bool = False  # the clock went back to its reset value (dead CMOS battery)
    firmware: Firmware = Field(default_factory=Firmware)
    cpus: list[Cpu]
    memory: list[MemoryChip]
    gpus: list[Gpu] = Field(default_factory=list)

    def gpu(self, gpu_id: str) -> Gpu:
        for g in self.gpus:
            if g.id == gpu_id:
                return g
        raise KeyError(gpu_id)


# manager


class IpmiUser(_Model):
    id: int
    name: str = ""
    password: str = ""
    enabled: bool = False
    privilege: str = "NO ACCESS"  # CALLBACK | USER | OPERATOR | ADMINISTRATOR | NO ACCESS
    link_auth: bool = False
    ipmi_msg: bool = False


def _default_users() -> list[IpmiUser]:
    users = [
        IpmiUser(id=1),
        IpmiUser(
            id=2,
            name="admin",
            password="admin",
            enabled=True,
            privilege="ADMINISTRATOR",
            link_auth=True,
            ipmi_msg=True,
        ),
        IpmiUser(
            id=3,
            name="operator",
            password="operator1",
            enabled=False,
            privilege="OPERATOR",
            link_auth=True,
            ipmi_msg=True,
        ),
    ]
    return users + [IpmiUser(id=i) for i in range(4, 11)]


class Manager(_Model):
    id: str = "bmc"
    model: str = "Sandbox BMC"
    firmware_version: str = "1.4.2-sandbox"
    state: ManagerState = ManagerState.ENABLED
    booted_at: datetime | None = None
    ip_address: str = "192.0.2.10"
    mac_address: str = "02:00:5e:10:00:01"
    ip_source: str = "static"  # static | dhcp
    netmask: str = "255.255.255.0"
    gateway: str = "192.0.2.1"
    gateway_mac: str = "02:00:5e:10:00:fe"
    vlan_id: int | None = None
    lan_access: bool = True
    guid: str = "5b0a1c2e-7f3d-4e21-9a6b-0c1d2e3f4a5b"
    sel_time_offset_s: float = 0.0
    sol_enabled: bool = True
    sol_baud: str = "115.2"
    pef_enabled: bool = True
    asset_tag: str = "SBX-ASSET-0001"
    users: list[IpmiUser] = Field(default_factory=_default_users)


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
    entity: str | None = None  # CPU0, PSU1, CPU0_MEM, SLOT2, COOLING...
    source: I2cSource | None = None
    standby: bool = False  # still reads with the host off


class CoolingPart(_Model):
    id: str  # what you'd reseat/replace, e.g. CPU0_PLATE
    name: str
    hotswap: bool = False


class LeakSensor(_Model):
    channel: int  # input on the leak detection controller
    name: str  # "Leak CPU0 Plate"
    number: int  # ipmi sensor number
    watches: str  # cooling part it sits under, or TRAY for the drip tray


class Cooling(_Model):
    type: str = "Direct liquid cooling"
    parts: list[CoolingPart]
    leak_sensors: list[LeakSensor]
    leak_response: str = "power-off"  # power-off | log-only
    leak_delay_s: float = 20.0  # how long a leak has to stay wet before the BMC acts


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
    cooling: Cooling
    psus: list[Psu]
    sensors: list[Sensor]


# i2c


class I2cDevice(_Model):
    addr: int
    model: str
    role: str
    fru: str | None = None  # replaceable part this chip sits on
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
    fell_off: bool = False  # stopped answering config reads: lspci shows rev ff


class Pcie(_Model):
    devices: list[PcieDevice]


# fru


class FruChassis(_Model):
    type: int = 0x17  # rack mount chassis
    part: str = ""
    serial: str = ""


class FruBoard(_Model):
    mfg_date: datetime
    mfg: str = ""
    product: str = ""
    serial: str = ""
    part: str = ""


class FruProduct(_Model):
    mfg: str = ""
    name: str = ""
    part: str = ""
    version: str = ""
    serial: str = ""
    asset_tag: str = ""


class Fru(_Model):
    id: int
    name: str
    bus: int  # EEPROM location
    addr: int
    chassis: FruChassis | None = None
    board: FruBoard | None = None
    product: FruProduct | None = None


# faults


class Fault(_Model):
    id: str
    type: str
    target: str
    params: dict[str, Any] = Field(default_factory=dict)
    injected_at: datetime
    fixed_by: list[str] = Field(default_factory=list)  # e.g. "reseat:SLOT2"
    resolved: bool = False
    resolved_at: datetime | None = None


# firmware updates


class FwTask(_Model):
    # one SimpleUpdate, shown as a Redfish task
    id: int
    component: str  # FirmwareInventory id: BMC, BIOS, PSU1, PSU2, NIC, NVME
    version: str
    image: str  # the ImageURI it was given
    created: datetime
    state: str = "Running"  # Running | Completed | Exception
    phase: str = "download"  # download | flash | reboot | staged | done
    ended: datetime | None = None
    messages: list[str] = Field(default_factory=list)


class Updates(_Model):
    # versions not kept elsewhere (BMC and BIOS live on manager / system)
    installed: dict[str, str] = Field(
        default_factory=lambda: {
            "PSU1": "2.01",
            "PSU2": "2.01",
            "NIC": "22.31.6",
            "NVME": "1.2.0",
            "GPU": "1.8.2",
        }
    )
    staged: dict[str, str] = Field(default_factory=dict)  # applied at the next host reset
    tasks: list[FwTask] = Field(default_factory=list)


class SimState(_Model):
    # what the sim has already logged, so events only fire on changes
    sensor_status: dict[str, str] = Field(default_factory=dict)
    aer_logged: dict[str, int] = Field(default_factory=dict)
    throttle_events: dict[str, int] = Field(default_factory=dict)
    last_throttle_log: datetime | None = None
    stall_logged: bool = False
    sensor_err_logged: dict[str, datetime] = Field(default_factory=dict)
    failsafe_logged: bool = False
    leak_state: dict[str, str] = Field(default_factory=dict)  # sensor name -> dry/wet/open
    leak_since: datetime | None = None  # first wet reading with the host on
    # which boot was last shown on each console ("bmc"/"host" -> boot start time)
    console_seen: dict[str, datetime] = Field(default_factory=dict)
    psu_ac: dict[str, bool] = Field(default_factory=dict)  # PSU id -> AC present, last logged
    # memory errors: counts already logged this boot, per fault id
    ecc_boot: datetime | None = None
    ecc_logged: dict[str, int] = Field(default_factory=dict)
    ecc_sel: dict[str, int] = Field(default_factory=dict)
    ecc_mce_at: datetime | None = None
    ue_done: list[str] = Field(default_factory=list)  # fault ids that escalated to a crash
    bert_pending: list[str] = Field(default_factory=list)  # memory locations to report next boot
    nvme_dropped_boot: datetime | None = None  # boot in which the drop was logged
    psu_fail: dict[str, str] = Field(default_factory=dict)  # PSU id -> ok/warn/failed, logged
    fatal_boot: dict[str, datetime] = Field(default_factory=dict)  # fault id -> boot it crashed
    fatal_count: dict[str, int] = Field(default_factory=dict)  # fault id -> crashes so far
    pcie_bert: list[str] = Field(default_factory=list)  # fault ids to report next boot
    ac_was_on: bool = False  # host state when facility power went away
    # GPUs: what's been logged, so the sim only writes changes
    gpu_logged: dict[str, str] = Field(default_factory=dict)  # fault id -> stage logged
    gpu_ce_logged: dict[str, int] = Field(default_factory=dict)  # fault id -> CE count logged
    gpu_throttle: dict[str, bool] = Field(default_factory=dict)  # GPU id -> slowdown logged
    gpu_lost_boot: dict[str, datetime] = Field(default_factory=dict)  # GPU id -> boot it fell off
    # the BMC's kernel: what it has already said
    bmc_host_on: bool | None = None  # host power as the GPU management bus last saw it
    gpu_smb_status: dict[str, int] = Field(default_factory=dict)  # GPU id -> status reg 0x10
    bmc_dmesg_cleared: datetime | None = None  # dmesg -C on the BMC


# node


class NodeState(_Model):
    schema_version: int = 1
    node_id: str = "node01"
    system: System
    manager: Manager
    chassis: Chassis
    i2c: I2c
    pcie: Pcie
    frus: list[Fru] = Field(default_factory=list)
    faults: list[Fault] = Field(default_factory=list)
    sim: SimState = Field(default_factory=SimState)
    updates: Updates = Field(default_factory=Updates)
    sim_last_tick: datetime | None = None

    # each of these is saved as its own JSON doc
    SUBSYSTEMS: ClassVar[tuple[str, ...]] = (
        "system",
        "manager",
        "chassis",
        "i2c",
        "pcie",
        "frus",
        "faults",
        "sim",
        "updates",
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

    def active_faults(self, fault_type: str | None = None) -> list[Fault]:
        return [
            f
            for f in self.faults
            if not f.resolved and (fault_type is None or f.type == fault_type)
        ]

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
    sensor: str | None = None  # display name, e.g. "CPU0 Temp"
    sensor_type: str | None = None  # e.g. "Cooling Device", "Temperature", "Memory"
    direction: str | None = None  # "Asserted" | "Deasserted"
    data: dict[str, Any] = Field(default_factory=dict)
