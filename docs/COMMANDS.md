# Command reference

Everything you can do in the lab, grouped by where you run it.

- [1. The `lab` command (your Linux/WSL shell)](#1-the-lab-command)
- [2. Inside the BMC (`lab console bmc`)](#2-inside-the-bmc)
- [3. Inside the host (`lab console host`)](#3-inside-the-host)
- [4. ipmitool](#4-ipmitool)
- [5. I2C tools](#5-i2c-tools)
- [6. Hardware map (buses, chips, sensors, FRUs)](#6-hardware-map)
- [7. Faults you can inject](#7-faults-you-can-inject)
- [8. What is not simulated](#8-what-is-not-simulated)

Default logins:

| Where | User | Password |
|---|---|---|
| BMC console and `ipmitool -I lanplus` | `admin` | `sandbox` |
| BMC (disabled until you enable it) | `operator` | `operator1` |
| Host console | `admin` | `sandbox` |

The BMC login uses the BMC's own user table, so if you change a password with
`ipmitool user set password`, the console login changes too.

---

## 1. The `lab` command

Run these from your normal WSL terminal (with the venv active).

| Command | What it does |
|---|---|
| `lab init [--force]` | Create a healthy node (`--force` overwrites) |
| `lab reset [-y]` | Put the node back to healthy, clear logs and faults |
| `lab status` | Power, boot progress, POST code, BMC state, log counts |
| `lab console bmc` | BMC serial console: boot output (once per boot), login, BMC shell |
| `lab console host` | Host serial console: BIOS/POST, kernel boot, login, host shell |
| `lab power status` | Host power state |
| `lab power on\|off\|force-off\|restart\|cycle` | Front-panel style power control (`off` = graceful) |
| `lab bmc reset` | Reboot the BMC (host keeps running) |
| `lab hw parts` | List parts you can reseat/replace and whether they hot-swap |
| `lab hw reseat <part>` | Pull a part and push it back in |
| `lab hw replace <part>` | Swap a part for a known good one |
| `lab --db PATH ...` | Use a different node database (or set `TRIAGELAB_DB`) |
| `lab --version` | Show version |

Dev commands (these show the answers, use them to build your own practice):

| Command | What it does |
|---|---|
| `lab fault types` | List fault types and their default parameters |
| `lab fault inject <type> <target> [-p key=value ...]` | Break something |
| `lab fault list` | Show active and resolved faults, and what fixes each |
| `lab debug sensors` | Every sensor reading and status |
| `lab debug log sel\|dmesg\|event\|journal [-n N]` | Print a log |
| `lab debug state [subsystem]` | Raw node state as JSON |

Parts for `lab hw`: `SLOT1`-`SLOT3`, `DIMM_A1`-`DIMM_B4`, `FAN1`-`FAN6`
(hot-swap), `PSU1`-`PSU2` (hot-swap), `FRONT_IO_BOARD`, `RISER1`.
Anything that isn't hot-swap is refused while the host is on, and the attempt
is recorded.

Console notes:

- Boot output plays at real speed. A BMC boot takes about 30 seconds, a host
  boot about 30 seconds. Ctrl+C leaves a console at any time.
- If the BMC reboots (or the host goes down) while you're logged in, the
  session closes with `Connection to ... closed by remote host.`
- `exit` logs out.

---

## 2. Inside the BMC

| Command | Notes |
|---|---|
| `ipmitool ...` | Full list in [section 4](#4-ipmitool) |
| `ipmitool sol activate` | Jump to the host's serial console. Ctrl+C to come back |
| `i2cdetect`, `i2cget`, `i2cset`, `i2cdump` | BMC buses 1-6, see [section 5](#5-i2c-tools) |
| `journalctl [-b] [-n N] [-u UNIT] [-p err\|warning] [--no-pager]` | BMC system journal |
| `reboot` | Reboot the BMC. Your session drops |
| `exit` | Log out |

Journal units you'll see: `systemd`, `sbx-statemgr`, `sbx-sensord` (sensor
polling, logs read errors), `sbx-fand` (fan control, failsafe),
`sbx-seld`, `sbx-ipmid`, `sbx-redfishd`, `sbx-powerctl` (host power requests).

Normal Linux commands (`ls`, `cat`, `grep`, `less`, `hexdump`, ...) also work.
They are your real WSL tools.

---

## 3. Inside the host

| Command | Notes |
|---|---|
| `lspci` | One line per device |
| `lspci -tv` | Tree view |
| `lspci -nn` | Include class and vendor:device IDs |
| `lspci -k` | Include kernel driver |
| `lspci -s <bdf>` | Only matching devices, e.g. `-s 3b:00.0` or `-s 3b:` |
| `lspci -v` / `-vv` / `-vvv` | Detail. `-vv` shows LnkCap/LnkSta and AER status |
| `dmesg` | Kernel ring buffer (current boot only) |
| `dmesg -T` | Human readable timestamps |
| `dmesg -l err,warn` / `--level=err,warn` | Filter by level |
| `dmesg -C` / `-c` | Clear / read and clear |
| `ipmitool ...` | In-band (KCS) to the BMC. Same commands as on the BMC except `sol activate` |
| `i2cdetect -y 0`, `i2cdump -y 0 0x50` | Host SMBus with the DIMM SPD EEPROMs (0x50-0x57) |
| `reboot` / `shutdown -r now` | Restart (session drops) |
| `poweroff` / `shutdown -h now` | Power off (session drops) |

---

## 4. ipmitool

Works on the BMC shell and on the host shell (in-band). Global options are
accepted, so you can practice the real syntax:

```
ipmitool -I lanplus -H 192.0.2.10 -U admin -P sandbox <command>
ipmitool -I lanplus -H 192.0.2.10 -U admin -E <command>    # password from $IPMI_PASSWORD
```

With `-H`, the user name and password are checked against the BMC user table,
and the address has to match the BMC's current IP.

### chassis / power

| Command | Notes |
|---|---|
| `chassis status` | Power, restore policy, intrusion, fan fault |
| `chassis power status\|on\|off\|soft\|cycle\|reset\|diag` | `soft` only works if the OS is running. `diag` sends an NMI |
| `power status\|on\|off\|soft\|cycle\|reset\|diag` | Shortcut for `chassis power` |
| `chassis identify [seconds\|force]` | Blink the identify LED (`0` turns it off) |
| `chassis policy list\|always-on\|always-off\|previous` | Power restore policy |
| `chassis restart_cause` | Why the host last started |
| `chassis poh` | Power-on hours |
| `chassis selftest` | Chassis self test |
| `chassis bootdev none\|pxe\|disk\|safe\|diag\|cdrom\|bios [options=persistent]` | Next boot device. Shows up on the host console at the next boot |
| `chassis bootparam get 5` | Show boot flags |

### mc (the BMC itself)

| Command | Notes |
|---|---|
| `mc info` | Firmware revision, IPMI version, capabilities |
| `mc reset cold\|warm` | Reboot the BMC |
| `mc guid` | System GUID |
| `mc selftest` | Reports a FRU device error if the mainboard FRU EEPROM is dead |
| `mc watchdog get\|reset\|off` | Watchdog timer |
| `mc getenables` | Global enables |
| `mc getsysinfo system_fw_version\|primary_os_name\|os_name\|system_name\|present_os_version` | System info |

### sdr / sensor

| Command | Notes |
|---|---|
| `sdr` / `sdr list` | Name, reading, status |
| `sdr elist [all\|full\|compact\|event\|mcloc\|fru]` | Adds sensor number and entity ID. `full` = analog sensors, `compact` = discrete (PSU status, redundancy, CPU status, memory, POST, intrusion, watchdog) |
| `sdr type list` | Sensor types |
| `sdr type <Temperature\|Voltage\|Fan\|Power Supply\|Processor\|Memory\|...>` | Filter by type (name or hex code) |
| `sdr entity <id>[.<instance>]` | Filter by entity, e.g. `sdr entity 29` = fans, `3.1` = CPU0 |
| `sdr get <name> ...` | Same as `sensor get` |
| `sdr info` | Repository info |
| `sensor` / `sensor list` | Reading, units, status and all six thresholds |
| `sensor get "<name>" ...` | Full detail for one sensor |
| `sensor thresh "<name>" <unr\|ucr\|unc\|lnc\|lcr\|lnr> <value>` | Change one threshold |
| `sensor thresh "<name>" upper <unc> <ucr> <unr>` | Change all upper thresholds |
| `sensor thresh "<name>" lower <lnr> <lcr> <lnc>` | Change all lower thresholds |

Status column: `ok`, `nc` (non-critical), `cr` (critical), `nr`
(non-recoverable), `na`/`ns` (no reading). Host-powered sensors (CPU, fans,
board voltages) read `ns` while the host is off. Standby sensors (inlet,
outlet, PSU) keep reading.

### sel (System Event Log)

| Command | Notes |
|---|---|
| `sel` / `sel info` | Entry count, free space, last add time |
| `sel list [first N\|last N]` | Short form (sensor shown as number) |
| `sel elist [first N\|last N]` | Extended form (sensor names, readings) |
| `sel get <id>` | One record in detail |
| `sel delete <id> ...` | Delete records |
| `sel clear` | Clear the log (leaves a "Log area reset/cleared" entry) |
| `sel time get` | BMC clock |
| `sel time set "MM/DD/YYYY HH:MM:SS"` | Set the BMC clock |
| `sel save <file>` | Write the extended list to a file |

Clearing the SEL before you've read it destroys evidence. Graded scenarios
will notice.

### fru / spd

| Command | Notes |
|---|---|
| `fru` / `fru print [id]` / `fru list` | Decoded from the EEPROM bytes (IDs 0-4) |
| `fru read <id> <file>` | Save the raw 256-byte EEPROM image |
| `fru edit <id> field <c\|b\|p> <index> <text>` | Change a field. Sections: `c` chassis (0 part, 1 serial), `b` board (0 mfg, 1 product, 2 serial, 3 part), `p` product (0 mfg, 1 name, 2 part, 3 version, 4 serial, 5 asset tag) |
| `spd <bus> <8-bit addr>` | Decode a DIMM's SPD, e.g. `spd 0 0xa0` (DIMM_A1) |

### lan / user / channel / session

| Command | Notes |
|---|---|
| `lan print [1]` | IP, mask, MAC, gateway, VLAN, cipher suites |
| `lan set 1 ipaddr <ip>` | Change the BMC IP (remote `-H` logins must use the new one) |
| `lan set 1 netmask <ip>` | |
| `lan set 1 defgw ipaddr <ip>` | |
| `lan set 1 ipsrc static\|dhcp` | There's no DHCP server in the sandbox, so `dhcp` leaves you at 0.0.0.0 |
| `lan set 1 vlan id <1-4094\|off>` | |
| `lan set 1 access on\|off` | Turn LAN access off and remote logins fail |
| `lan stats get [1]` | Packet counters |
| `user summary [1]` | |
| `user list [1]` | ID, name, privilege |
| `user set name <id> <name>` | |
| `user set password <id> [<password>]` | Prompts if you leave the password off |
| `user enable\|disable <id>` | |
| `user priv <id> <1\|2\|3\|4\|15> [1]` | 1 callback, 2 user, 3 operator, 4 administrator, 15 no access |
| `user test <id> <16\|20> [password]` | Check a password |
| `channel info [0\|1\|15]` | 0 = IPMB, 1 = LAN, 15 = system interface |
| `channel getaccess 1 [user id]` | Per-user access |
| `session info active\|all` | Active session |

### sol (Serial over LAN)

| Command | Notes |
|---|---|
| `sol activate` | Host serial console (BMC shell only) |
| `sol deactivate` | |
| `sol info [1]` | Settings |
| `sol set enabled true\|false` | Turn SOL off and `sol activate` fails |
| `sol set volatile-bit-rate <9.6\|19.2\|38.4\|57.6\|115.2>` | |
| `sol payload status` | |

### event / pef

| Command | Notes |
|---|---|
| `event 1` | Adds a sample temperature upper-critical event to the SEL |
| `event 2` | Sample voltage lower-critical event |
| `event 3` | Sample memory correctable ECC event |
| `pef info` / `pef status` | Platform Event Filtering |
| `pef enable\|disable` | |

### dcmi

| Command | Notes |
|---|---|
| `dcmi discover` | Capabilities |
| `dcmi power reading` | Total input power from both PSUs |
| `dcmi power get_limit` | |
| `dcmi power set_limit limit <watts>` | |
| `dcmi power activate\|deactivate` | |
| `dcmi sensors` | Inlet, CPU and baseboard temperatures |
| `dcmi get_temp_reading` | |
| `dcmi asset_tag` / `dcmi set_asset_tag <text>` | Same field as FRU 0 product asset tag |
| `dcmi get_mc_id_string` | |

### raw / i2c

| Command | Reply |
|---|---|
| `raw 0x06 0x01` | Get Device ID |
| `raw 0x06 0x04` | Self test (`55 00` = passed) |
| `raw 0x06 0x37` | System GUID |
| `raw 0x06 0x52 <bus> <addr8> <count> [reg]` | Master write-read. Bus byte is `(bus << 1) \| 1`, so `raw 0x06 0x52 0x07 0x90 1 0` reads the inlet sensor on bus 3 |
| `raw 0x00 0x01` | Chassis status (byte 1 bit 0 = power on) |
| `raw 0x00 0x02 <0\|1\|2\|3\|5>` | Chassis control: off, on, cycle, reset, soft |
| `raw 0x04 0x2d <sensor number>` | Get sensor reading (e.g. `0x01` = inlet) |
| `raw 0x0a 0x40` | Get SEL info |
| `raw 0x0a 0x48` | Get SEL time (little-endian seconds) |
| `raw 0x0a 0x10 <fru id>` | FRU inventory area info |
| anything else | `rsp=0xc1: Invalid command` |
| `i2c bus=<n> <addr8> <count> [reg]` | Read through the BMC. Address is **8-bit**: inlet sensor 0x48 is `0x90`. Using `0x48` gets you a NAK |

### exec / shell / help

| Command | Notes |
|---|---|
| `help` (or no command) | List commands |
| `exec <file>` | Run ipmitool commands from a file, one per line (`#` comments, `quit` stops) |
| `shell` | Interactive `ipmitool>` prompt (`exit` or `quit` to leave) |

Vendor specific command sets (`delloem`, `sunoem`, `kontronoem`, `picmg`,
`fwum`, `hpm`, `ime`, `nm`, `vita`, `firewall`, `gendev`, `tsol`, `isol`,
`ekanalyzer`, `lan6`) are left out on purpose. They belong to specific
manufacturers and this project only models open, generic interfaces.

---

## 5. I2C tools

| Command | Notes |
|---|---|
| `i2cdetect -l` | List buses you can see from where you are |
| `i2cdetect -F <bus>` | Bus functionality |
| `i2cdetect [-y] [-a] <bus> [first last]` | Scan. On the BMC, chips bound to a driver show `UU` |
| `i2cget [-y] [-f] <bus> <addr> [reg [b\|w\|c]]` | Read a byte or word. `-f` is needed for `UU` chips |
| `i2cset [-y] [-f] [-r] <bus> <addr> <reg> <value> [b\|w]` | Write. `-r` reads back. EEPROMs are write protected |
| `i2cdump [-y] [-f] [-r first-last] <bus> <addr> [b\|w]` | Dump all 256 registers with an ASCII column |

Without `-y` each tool shows the usual warning and asks to continue.
A chip that doesn't answer gives `Error: Read failed` (or `XX` in i2cdump).

### Register maps

| Chip | Registers |
|---|---|
| `SBX-TMP-A` (temp sensor) | `0x00` temperature in whole °C, `0x01` config, `0x02` low limit, `0x03` high limit |
| `SBX-VMON8` (voltage monitor) | `0x02` P12V, `0x03` P5V, `0x04` P3V3, each volts × 20 |
| `SBX-FANCTL6` (fan controller) | `0x10`-`0x15` FAN1-6 tach as RPM / 60, `0x30`-`0x35` PWM duty % |
| `SBX-PS1200-PMBUS` (PSU) | PMBus: `0x20` VOUT_MODE, `0x79` STATUS_WORD, `0x88` READ_VIN, `0x89` READ_IIN, `0x8b` READ_VOUT, `0x8c` READ_IOUT, `0x8d` READ_TEMPERATURE_1, `0x96` READ_POUT, `0x97` READ_PIN, `0x98` PMBUS_REVISION. LINEAR11 words except VOUT (LINEAR16, exponent from VOUT_MODE) |
| `SBX-VR12-PMBUS` (CPU regulator) | PMBus: `0x20` VOUT_MODE (`0x17` = 2^-9), `0x8b` READ_VOUT, `0x8c` READ_IOUT, `0x8d` READ_TEMPERATURE_1, `0x96` READ_POUT |
| `SBX-RTC` | BCD: `0x00` sec, `0x01` min, `0x02` hour, `0x03` weekday, `0x04` day, `0x05` month, `0x06` year |
| `SBX-EE256` (FRU EEPROM) | IPMI FRU format: common header, chassis/board/product areas. Read only |
| `SBX-SPD5` (DIMM SPD) | Simplified: `0x02` type (0x12 = DDR5), `0x03` module type, `0x04` size/8 GB, `0x05` speed/100, `0x40` mfg code, `0x80` part number, `0xa0` serial |

Decoding a PMBus LINEAR11 word: the top 5 bits are a signed exponent, the low 11
bits a signed mantissa, value = mantissa × 2^exponent. Example: `0xf398` →
exponent `-2`, mantissa `920` → 230 V.

---

## 6. Hardware map

### BMC I2C buses

| Bus | Name | Address | Chip | What it is |
|---|---|---|---|---|
| 1 | bmc-i2c-1-power | 0x40 | SBX-VMON8 | Board voltage monitor (P12V, P5V, P3V3) |
| | | 0x50 | SBX-EE256 | PSU1 FRU EEPROM (FRU 2) |
| | | 0x51 | SBX-EE256 | PSU2 FRU EEPROM (FRU 3) |
| | | 0x58 | SBX-PS1200-PMBUS | PSU1 PMBus |
| | | 0x59 | SBX-PS1200-PMBUS | PSU2 PMBus |
| 2 | bmc-i2c-2-riser | 0x4a | SBX-TMP-A | Riser1 temperature |
| | | 0x51 | SBX-EE256 | Riser1 FRU EEPROM (FRU 4) |
| 3 | bmc-i2c-3-sensors | 0x48 | SBX-TMP-A | Inlet temperature (front IO board) |
| | | 0x49 | SBX-TMP-A | Outlet temperature |
| | | 0x50 | SBX-EE256 | Front IO board FRU EEPROM (FRU 1) |
| 4 | bmc-i2c-4-cpu-vr | 0x60 | SBX-VR12-PMBUS | CPU0 voltage regulator |
| | | 0x61 | SBX-VR12-PMBUS | CPU1 voltage regulator |
| 5 | bmc-i2c-5-fans | 0x2c | SBX-FANCTL6 | Fan controller, 6 fans |
| 6 | bmc-i2c-6-mainboard | 0x50 | SBX-EE256 | Mainboard FRU EEPROM (FRU 0) |
| | | 0x68 | SBX-RTC | Real-time clock |

### Host SMBus

| Bus | Address | What it is |
|---|---|---|
| 0 | 0x50-0x57 | SPD EEPROMs for DIMM_A1 ... DIMM_B4 |

### Sensors

| Name | Number | Source | Normal |
|---|---|---|---|
| Inlet Temp | 0x01 | i2c-3 0x48 | 24 °C |
| Outlet Temp | 0x02 | i2c-3 0x49 | 36 °C |
| CPU0 Temp / CPU1 Temp | 0x03 / 0x04 | CPU (PECI) | 52 / 50 °C |
| Riser1 Temp | 0x05 | i2c-2 0x4a | 41 °C |
| CPU0 VR Temp / CPU1 VR Temp | 0x06 / 0x07 | i2c-4 0x60 / 0x61 | 48 / 46 °C |
| P12V / P5V / P3V3 | 0x10-0x12 | i2c-1 0x40 | 12.05 / 5.02 / 3.31 V |
| CPU0 Vcore / CPU1 Vcore | 0x13 / 0x14 | i2c-4 0x60 / 0x61 | 0.85 V |
| FAN1-FAN6 | 0x30-0x35 | i2c-5 0x2c | ~8400 RPM |
| PSU1 Vin / PSU1 Pin | 0x50 / 0x51 | i2c-1 0x58 | 230 V / ~212 W |
| PSU2 Vin / PSU2 Pin | 0x52 / 0x53 | i2c-1 0x59 | 231 V / ~208 W |

Discrete sensors (in `sdr elist compact`): PSU1/PSU2 Status, PSU Redundancy,
Fan Redundancy, CPU0/CPU1 Status, Memory Status, POST Status, Intrusion,
Watchdog2.

### PCIe

| BDF | Slot | Device | Link |
|---|---|---|---|
| 00:00.0 | | Root complex | |
| 02:00.0 | onboard | BMC display controller | Gen1 x1 |
| 18:00.0 | SLOT3 | SR-8 RAID controller | Gen4 x8 |
| 3b:00.0 / 3b:00.1 | SLOT2 | NX-100 2-port 100GbE | Gen4 x16 |
| 5e:00.0 | SLOT1 | NV-4 NVMe SSD | Gen4 x4 |

### POST codes

See [post-codes.md](post-codes.md).

---

## 7. Faults you can inject

| Type | Target | What you'll see |
|---|---|---|
| `pcie_link_degrade` | `SLOT1`-`SLOT3` | Link trains at lower width/speed, correctable AER errors in dmesg, BIOS and kernel report the reduced link. Fix: reseat (host off) |
| `i2c_device_dead` | `BUS:ADDR`, e.g. `3:0x48` | Chip stops answering: probe failure in BMC boot log, `--` in i2cdetect, read errors, sensor `na`, fans failsafe for temp sensors. Fix: replace the part it sits on (host off) |
| `fan_failure` | `FAN1`-`FAN6` | 0 RPM, other fans max out, CPUs heat up over minutes, SEL threshold events, CPU throttling in dmesg. Fix: replace the fan (hot-swap) |
| `dimm_training_failure` | `DIMM_A1`-`DIMM_B4` | Next boot halts at memory training (POST 0x2E), SEL memory event, host tools unavailable. Fix: reseat or replace (host off) |

Example: `lab fault inject pcie_link_degrade SLOT2 -p width=8 -p speed_gts=16`

---

## 8. What is not simulated

- Redfish API (coming next)
- AC power loss (restore policy is stored but nothing pulls the plug yet)
- Manual fan control: PWM writes stick in the register but the fan daemon
  stays in charge of the actual fan speed
- I2C muxes, IPMB to other controllers, firmware updates
- Vendor specific ipmitool command sets (see section 4)
