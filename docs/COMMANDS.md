# Command reference

Everything you can do in the lab, grouped by where you run it.

- [1. The `lab` command (your own terminal)](#1-the-lab-command)
- [2. Inside the BMC (`lab console bmc`)](#2-inside-the-bmc)
- [3. Inside the host (`lab console host`)](#3-inside-the-host)
- [4. ipmitool](#4-ipmitool)
- [5. I2C tools](#5-i2c-tools)
- [6. Hardware map (buses, chips, sensors, FRUs)](#6-hardware-map)
- [7. Faults you can inject](#7-faults-you-can-inject)
- [8. Host firmware: Setup, Boot Manager, UEFI shell](#8-host-firmware)
- [9. What is not simulated](#9-what-is-not-simulated)

Default logins:

| Where | User | Password |
|---|---|---|
| BMC console and `ipmitool -I lanplus` | `admin` | `admin` |
| BMC (disabled until you enable it) | `operator` | `operator1` |
| Host console | `host` | `host` |

The BMC login uses the BMC's own user table, so if you change a password with
`ipmitool user set password`, the console login changes too.

---

## 1. The `lab` command

Run these from your normal terminal (with the venv active).

| Command | What it does |
|---|---|
| `lab init [--force]` | Create a healthy node (`--force` overwrites) |
| `lab reset [-y]` | Put the node back to healthy, clear logs and faults |
| `lab status` | Power, boot progress, POST code, BMC state, log counts |
| `lab console bmc` | BMC serial console: boot output (once per boot), login, BMC shell |
| `lab console host` | Host serial console: BIOS/POST, kernel boot, login, host shell |
| `lab power status` | Host power state |
| `lab power on\|off\|force-off\|restart\|cycle` | Front-panel style power control (`off` = graceful) |
| `lab power ac-cycle` | Pull both power cords, wait a minute, plug them back in. Everything goes dark, BMC included, and the board retrains memory on the next boot |
| `lab bmc reset` | Reboot the BMC (host keeps running) |
| `lab hw parts` | Every part, what's on it (card, chips and their I2C addresses), and whether it hot-swaps |
| `lab hw reseat <part>` | Pull a part and push it back in |
| `lab hw replace <part>` | Swap a part for a known good one |
| `lab map` | The node drawn out: BMC and host, I2C buses, PCIe slots, and the links between them |
| `lab map <part>` | One part (`BMC`, `HOST`, `PSU1`, `SLOT2`, `CPU0_MEM2`, ...): what it is, who can see it, how to check it, reseat or replace |
| `lab guide [N]` | Symptoms and where to start (BMC or host); `lab guide 3` shows the steps for one. See [HOW_IT_WORKS.md](HOW_IT_WORKS.md) |
| `lab --db PATH ...` | Use a different node database (or set `TRIAGELAB_DB`). Default: `~/.local/share/triagelab/node.db` |
| `lab --version` | Show version |

Scenarios (practice tickets with a grade at the end, see [SCENARIOS.md](SCENARIOS.md).
First time? Start with `lab scenario start first-ticket` and [TUTORIAL.md](TUTORIAL.md)):

| Command | What it does |
|---|---|
| `lab scenario list` | All scenarios, difficulty and your best score |
| `lab scenario start <name> [-y]` | Rebuild the node, break it, show the ticket. `<name>` can also be a path to your own `.yaml` |
| `lab scenario status` | Show the ticket again, time spent, hints used |
| `lab scenario commands` | Cheat sheet of every command you can use on a ticket |
| `lab scenario hint` | Next hint (5 points each) |
| `lab scenario submit [--cause N] [--force]` | Close the ticket: pick the root cause and get graded |
| `lab scenario abandon [-y]` | Give up and see the answer. The node stays broken so you can look around. In a skills test: ends the whole test |

Progress and skills tests (see [SCENARIOS.md](SCENARIOS.md#skills-tests-and-progress)):

| Command | What it does |
|---|---|
| `lab progress` | Every ticket you've tried, skills covered, what keeps costing you points, past skills tests |
| `lab progress --clear` | Forget all of that |
| `lab test start [--tier hard\|medium\|all] [--count N] [--seed N] [-y]` | Timed run of tickets back to back. No hints, every minute over par costs 2 points |
| `lab test status` | Which ticket you're on, time against par |
| `lab test skip [-y]` | Skip this ticket (0 points) and go to the next one |
| `lab test abandon [-y]` | End the whole test now, tickets not done score 0 (`lab test stop` works too) |

Dev commands (these show the answers, use them to build your own practice.
During a scenario they ask first and cost 25 points):

| Command | What it does |
|---|---|
| `lab fault types` | List fault types and their default parameters |
| `lab fault inject <type> <target> [-p key=value ...]` | Break something |
| `lab fault list` | Show active and resolved faults, and what fixes each |
| `lab debug sensors` | Every sensor reading and status |
| `lab debug log sel\|dmesg\|event\|journal [-n N]` | Print a log |
| `lab debug state [subsystem]` | Raw node state as JSON |

Parts for `lab hw`: `SLOT1`-`SLOT3`, `CPU0_MODULE` / `CPU1_MODULE` (a CPU
and its soldered memory, replaced as one part), `PSU1`-`PSU2` (hot-swap),
`FRONT_IO_BOARD`, `RISER1`, and the liquid cooling parts:
`CPU0_PLATE`, `CPU1_PLATE`, `VR_PLATE`, `MANIFOLD`, `REAR_QD`, `LEAK_HARNESS`,
and `CMOS_BATTERY` (the coin cell that keeps BIOS settings and the clock).
Anything that isn't hot-swap is refused while the host is on, and the attempt
is recorded.

Console notes:

- Boot output plays at real speed. A BMC boot takes about 30 seconds, a host
  boot about 30 seconds. Ctrl+C skips out while boot output is playing or at
  the login prompt. Once you are logged in, type `exit` (or Ctrl+D) to leave.
- During host POST press **F2** (or Del/Esc/`s`) for Setup, **F11** (or `b`)
  for the Boot Manager, **F12** (or `n`) to try network boot first. The letters
  are there because F11 is fullscreen in Windows Terminal and Show Desktop on
  a Mac. See [section 8](#8-host-firmware).
- If the BMC reboots (or the host goes down) while you're logged in, the
  session closes with `Connection to ... closed by remote host.`
- `exit` logs out.

---

## 2. Inside the BMC

| Command | Notes |
|---|---|
| `ipmitool ...` | Full list in [section 4](#4-ipmitool) |
| `ipmitool sol activate` | Jump to the host's serial console. `exit` once logged in (Ctrl+C before that) to come back |
| `i2cdetect`, `i2cget`, `i2cset`, `i2cdump` | BMC buses 1-7, see [section 5](#5-i2c-tools) |
| `dmesg [-T] [-l err,warn] [-C\|-c]` | The BMC's own kernel log (this BMC boot): drivers binding to each I2C chip, chips that stop answering, PMBus alerts from the PSUs, leak interrupts, GPU status alerts, the network port. Not the host's dmesg |
| `journalctl [-b] [-k] [-n N] [-u UNIT] [-p err\|warning] [--no-pager]` | BMC system journal. `-k` is the kernel part, same as `dmesg` |
| `curl -k -u admin:admin https://localhost/redfish/v1/...` | Redfish. GET to read, POST for actions, PATCH to change settings. See [REDFISH.md](REDFISH.md) |
| `reboot` | Reboot the BMC. Your session drops |
| `exit` | Log out |

Journal units you'll see: `systemd`, `sbx-statemgr`, `sbx-sensord` (sensor
polling, logs read errors), `sbx-coold` (cooling manager: low flow, failsafe
power cap), `sbx-leakd` (leak detection and the leak power-off),
`sbx-seld`, `sbx-ipmid`, `sbx-redfishd`, `sbx-powerctl` (host power requests,
leaving the firmware), and `kernel` (the same lines `dmesg` shows).

What the BMC kernel tells you that the daemons don't:

| Line | Means |
|---|---|
| `sbx-tmp 3-0048: probe failed: no ACK from device (-6)` | The chip didn't answer when the BMC booted |
| `sbx-tmp 3-0048: i2c read of reg 0x00 failed: no ACK from device (-6)` | It answered before and stopped. Same chip, same address as in `i2cdetect` |
| `sbx-pmbus 1-0059: PMBus alert: STATUS_WORD 0x2848 ...` | The PSU raised its alert line. The status word is decoded in [section 5](#5-i2c-tools) |
| `sbx-leak 5-002c: alert on channel N: wet` | The leak controller's interrupt, before `sbx-leakd` acts on it |
| `sbx-gpumon 7-0046: SMBALERT: GPU2 status 0x10: PCIe link down` | The GPU told the BMC itself, over I2C. Status bits are register `0x10` |
| `sbx-gpumon 7-0044: no response, GPU powered off with the host` | Normal: the GPU bus has no power while the host is off |
| `sbx-eth eth0.42: VLAN 42 on eth0, tagged traffic only` | The BMC's port is on a VLAN |

Normal commands (`ls`, `cat`, `grep`, `less`, `hexdump`, ...) also work.
They are the real tools from your own machine (Linux, macOS or WSL). Hardware
tools the BMC doesn't have (`lspci`, `dmidecode`, `sbxgpu`, ...) say
`command not found` instead of showing your real machine.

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
| `i2cdetect -y 0` | Host SMBus. Empty on this node: soldered memory has no SPD EEPROMs |
| `curl -k -u admin:admin https://192.0.2.10/redfish/v1/...` | Redfish on the BMC, over the network from the host. See [REDFISH.md](REDFISH.md) |
| `efibootmgr [-v]` | UEFI boot entries, BootOrder, BootNext, BootCurrent |
| `efibootmgr -n 0004` | Set BootNext (boot that entry once, here the UEFI shell) |
| `efibootmgr -N` | Clear BootNext |
| `efibootmgr -o 0000,0001` | Set BootOrder |
| `efibootmgr -t 5` | Boot menu timeout |
| `efibootmgr -b 0003 -A` / `-a` / `-B` | Make an entry inactive / active / delete it |
| `efibootmgr -c -d /dev/nvme0n1 -p 1 -L Name -l '\EFI\sandbox\grubx64.efi'` | Create an entry |
| `lsblk` | Disks: the NVMe (ESP + root) and the USB tools stick |
| `nvme list` | NVMe drives the kernel can see: serial, model, size, firmware |
| `nvme smart-log /dev/nvme0` | Drive health: temperature, spare, wear, media errors, unsafe shutdowns |
| `nvme error-log /dev/nvme0` | Controller error log |
| `edac-util` | Memory: corrected/uncorrected ECC error counts per location (`CPU0_MEM0` ...), since this boot. Prints only the ones with errors |
| `edac-util -v` | Every location, including the ones at zero |
| `edac-util -s` | Are the EDAC drivers loaded |
| `sbxgpu` | The four GPUs, one line each: bus, temps, power, clocks, HBM errors, row remapping, state. Ends with the training job's status |
| `sbxgpu -q [-i N]` | Everything about one GPU (or all): firmware, PCIe link now vs max, ECC since reset and lifetime, row remapping (pending, failure) |
| `sbxgpu topo` | How the GPUs link to each other (the GPU fabric) and which CPU each one hangs off |
| `sbxgpu reset -i N` | Reset one GPU with the host up. Applies a pending row remap. Fails on a GPU that's off the bus |
| `systemctl reboot --firmware-setup` | Reboot and stop in Setup |
| `reboot` / `shutdown -r now` | Restart (session drops) |
| `poweroff` / `shutdown -h now` | Power off (session drops) |

---

## 4. ipmitool

Works on the BMC shell and on the host shell (in-band). Global options are
accepted, so you can practice the real syntax:

```
ipmitool -I lanplus -H 192.0.2.10 -U admin -P admin <command>
ipmitool -I lanplus -H 192.0.2.10 -U admin -E <command>    # password from $IPMI_PASSWORD
```

With `-H`, the user name and password are checked against the BMC user table,
and the address has to match the BMC's current IP.

### chassis / power

| Command | Notes |
|---|---|
| `chassis status` | Power, restore policy, intrusion, cooling fault (low flow or a leak) |
| `chassis power status\|on\|off\|soft\|cycle\|reset\|diag` | `soft` only works if the OS is running. `diag` sends an NMI |
| `power status\|on\|off\|soft\|cycle\|reset\|diag` | Shortcut for `chassis power` |
| `chassis identify [seconds\|force]` | Blink the identify LED (`0` turns it off) |
| `chassis policy list\|always-on\|always-off\|previous` | Power restore policy |
| `chassis restart_cause` | Why the host last started |
| `chassis poh` | Power-on hours |
| `chassis selftest` | Chassis self test |
| `chassis bootdev none\|pxe\|disk\|safe\|diag\|cdrom\|bios [options=persistent]` | Next boot device. `pxe` tries network boot first, `disk` the OS first, `bios` stops in Setup |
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
| `sdr elist [all\|full\|compact\|event\|mcloc\|fru]` | Adds sensor number and entity ID. `full` = analog sensors, `compact` = discrete (PSU status and redundancy, Cooling Status, leak sensors, CPU status, memory, POST, intrusion, watchdog) |
| `sdr type list` | Sensor types |
| `sdr type <Temperature\|Voltage\|Cooling Device\|Power Supply\|Processor\|Memory\|...>` | Filter by type (name or hex code) |
| `sdr entity <id>[.<instance>]` | Filter by entity: `3.1` CPU0, `10` PSUs, `11` add-in cards, `30` coolant loop, `32` memory |
| `sdr get <name> ...` | Same as `sensor get` |
| `sdr info` | Repository info |
| `sensor` / `sensor list` | Reading, units, status and all six thresholds |
| `sensor get "<name>" ...` | Full detail for one sensor |
| `sensor thresh "<name>" <unr\|ucr\|unc\|lnc\|lcr\|lnr> <value>` | Change one threshold |
| `sensor thresh "<name>" upper <unc> <ucr> <unr>` | Change all upper thresholds |
| `sensor thresh "<name>" lower <lnr> <lcr> <lnc>` | Change all lower thresholds |

Status column: `ok`, `nc` (non-critical), `cr` (critical), `nr`
(non-recoverable), `na`/`ns` (no reading). Host-powered sensors (CPU, memory,
cards, board voltages) read `ns` while the host is off. Standby sensors
(inlet, outlet, PSU, the coolant loop, VBAT, P3V3 STBY) keep reading.

The node is liquid cooled, so there are no fans. Look at the coolant loop
instead: `ipmitool sdr type "Cooling Device"` or `ipmitool sdr entity 30`
shows flow, pressures, the six leak sensors and the overall Cooling Status.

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

### fru

| Command | Notes |
|---|---|
| `fru` / `fru print [id]` / `fru list` | Decoded from the EEPROM bytes (IDs 0-4) |
| `fru read <id> <file>` | Save the raw 256-byte EEPROM image |
| `fru edit <id> field <c\|b\|p> <index> <text>` | Change a field. Sections: `c` chassis (0 part, 1 serial), `b` board (0 mfg, 1 product, 2 serial, 3 part), `p` product (0 mfg, 1 name, 2 part, 3 version, 4 serial, 5 asset tag) |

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
| `raw 0x04 0x2d <sensor number>` | Get sensor reading (e.g. `0x01` = inlet, `0x30` = coolant flow x10) |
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
| `SBX-VMON12` (voltage monitor) | `0x02` P12V, `0x03` P5V, `0x04` P3V3, `0x05` P3V3 STBY, `0x06` P1V8, `0x07` P1V05, `0x08`/`0x09` CPU0/1 VDDQ, `0x0a` VBAT, each volts × 20 |
| `SBX-CLM` (coolant loop monitor) | `0x10` flow in L/min × 10, `0x11` pressure in (kPa), `0x12` pressure out (kPa), `0x13` coolant in temp, `0x14` coolant out temp |
| `SBX-LEAK6` (leak detection) | `0x00` wet mask (bit per channel), `0x01` open-cable mask, `0x02` channel count, `0x03` enabled mask, `0x04` response (1 = power off), `0x10`-`0x15` sense level per channel: `0xf0` dry, `0x12` wet, `0xff` open |
| `SBX-PS3200-PMBUS` (PSU) | PMBus: `0x20` VOUT_MODE, `0x79` STATUS_WORD, `0x7a` STATUS_VOUT, `0x88` READ_VIN, `0x89` READ_IIN, `0x8b` READ_VOUT (PSU Vout), `0x8c` READ_IOUT (the PSU Iout sensor), `0x8d` READ_TEMPERATURE_1 (PSU Temp), `0x96` READ_POUT, `0x97` READ_PIN, `0x98` PMBUS_REVISION. LINEAR11 words except VOUT (LINEAR16, exponent from VOUT_MODE) |
| `SBX-VR12-PMBUS` (CPU regulator) | PMBus: `0x20` VOUT_MODE (`0x17` = 2^-9), `0x8b` READ_VOUT, `0x8c` READ_IOUT (the PSU Iout sensor), `0x8d` READ_TEMPERATURE_1 (PSU Temp), `0x96` READ_POUT |
| `SBX-GPU-SMB` (GPU management) | `0x00` GPU temp, `0x01` HBM temp (°C), `0x02`/`0x03` power in W (low, high byte), `0x04`/`0x05` power cap, `0x10` status bits: `0x01` thermal slowdown, `0x04` row remap pending, `0x08` remapping failed, `0x10` PCIe link down, `0x20` needs a reset. `0x11` rows remapped (correctable), `0x12` rows remapped (uncorrectable), `0x14`/`0x15` lifetime CE, `0x16` lifetime UE, `0x20` GPU index, `0x21` HBM size in GB |
| `SBX-RTC` | BCD: `0x00` sec, `0x01` min, `0x02` hour, `0x03` weekday, `0x04` day, `0x05` month, `0x06` year |
| `SBX-EE256` (FRU EEPROM) | IPMI FRU format: common header, chassis/board/product areas. Read only |

Decoding a PMBus LINEAR11 word: the top 5 bits are a signed exponent, the low 11
bits a signed mantissa, value = mantissa × 2^exponent. Example: `0xf398` →
exponent `-2`, mantissa `920` → 230 V.

---

## 6. Hardware map

### BMC I2C buses

| Bus | Name | Address | Chip | What it is |
|---|---|---|---|---|
| 1 | bmc-i2c-1-power | 0x40 | SBX-VMON12 | Board voltage monitor (12V, 5V, 3.3V, standby, 1.8V, 1.05V, VDDQ, VBAT) |
| | | 0x50 | SBX-EE256 | PSU1 FRU EEPROM (FRU 2) |
| | | 0x51 | SBX-EE256 | PSU2 FRU EEPROM (FRU 3) |
| | | 0x58 | SBX-PS3200-PMBUS | PSU1 PMBus |
| | | 0x59 | SBX-PS3200-PMBUS | PSU2 PMBus |
| 2 | bmc-i2c-2-riser | 0x4a | SBX-TMP-A | Riser1 temperature |
| | | 0x51 | SBX-EE256 | Riser1 FRU EEPROM (FRU 4) |
| 3 | bmc-i2c-3-sensors | 0x48 | SBX-TMP-A | Inlet temperature (front IO board) |
| | | 0x49 | SBX-TMP-A | Outlet temperature |
| | | 0x50 | SBX-EE256 | Front IO board FRU EEPROM (FRU 1) |
| 4 | bmc-i2c-4-cpu-vr | 0x60 | SBX-VR12-PMBUS | CPU0 voltage regulator |
| | | 0x61 | SBX-VR12-PMBUS | CPU1 voltage regulator |
| 5 | bmc-i2c-5-cooling | 0x2c | SBX-LEAK6 | Leak detection controller, 6 rope sensors |
| | | 0x3a | SBX-CLM | Coolant loop monitor on the manifold (flow, pressure, temps) |
| 6 | bmc-i2c-6-mainboard | 0x50 | SBX-EE256 | Mainboard FRU EEPROM (FRU 0) |
| | | 0x68 | SBX-RTC | Real-time clock |
| 7 | bmc-i2c-7-gpu | 0x44-0x47 | SBX-GPU-SMB | GPU0-GPU3 management controllers (temps, power, HBM error flags). Powered with the host |

### Host SMBus

| Bus | Address | What it is |
|---|---|---|
| 0 | none | Nothing: the LPDDR5X is soldered, so there are no SPD EEPROMs |

### Sensors

54 analog sensors. Normal readings below are for a healthy node with the host on.

| Name | Number | Source | Normal |
|---|---|---|---|
| Inlet Temp / Outlet Temp | 0x01 / 0x02 | i2c-3 0x48 / 0x49 | 24 / 30 °C (air) |
| CPU0 Temp / CPU1 Temp | 0x03 / 0x04 | CPU | 48 / 46 °C |
| Riser1 Temp | 0x05 | i2c-2 0x4a | 38 °C |
| CPU0 VR Temp / CPU1 VR Temp | 0x06 / 0x07 | i2c-4 0x60 / 0x61 | 44 / 43 °C |
| CPU0 Mem Temp / CPU1 Mem Temp | 0x08 / 0x09 | memory thermal sensors | 38 / 37 °C |
| Chipset Temp | 0x0a | board | 44 °C |
| NVMe0 Temp / NIC Temp / RAID Temp | 0x0b-0x0d | the cards in SLOT1-3 | 39 / 52 / 55 °C |
| Coolant In Temp / Coolant Out Temp | 0x0e / 0x0f | i2c-5 0x3a | 32 / 41 °C |
| P12V / P5V / P3V3 | 0x10-0x12 | i2c-1 0x40 | 12.05 / 5.02 / 3.31 V |
| CPU0 Vcore / CPU1 Vcore | 0x13 / 0x14 | i2c-4 0x60 / 0x61 | 0.85 V |
| P3V3 STBY / P1V8 / P1V05 | 0x15-0x17 | i2c-1 0x40 | 3.30 / 1.80 / 1.05 V |
| CPU0 VDDQ / CPU1 VDDQ | 0x18 / 0x19 | i2c-1 0x40 | 1.10 V (memory) |
| VBAT | 0x1a | i2c-1 0x40 | 3.02 V (CMOS battery) |
| Coolant Flow | 0x30 | i2c-5 0x3a | 1.6 L/min |
| Coolant Press In / Out | 0x31 / 0x32 | i2c-5 0x3a | 180 / 150 kPa |
| PSU1 Vin / PSU1 Pin | 0x50 / 0x51 | i2c-1 0x58 | 230 V / ~1330 W |
| PSU2 Vin / PSU2 Pin | 0x52 / 0x53 | i2c-1 0x59 | 231 V / ~1320 W |
| PSU1 Iout / PSU2 Iout | 0x54 / 0x55 | PMBus | ~103 A |
| PSU1 Temp / PSU2 Temp | 0x56 / 0x57 | PMBus | 39 / 40 °C |
| PSU1 Vout / PSU2 Vout | 0x5b / 0x5c | PMBus READ_VOUT | 12.05 V |
| CPU0 Power / CPU1 Power | 0x58 / 0x59 | CPU | 145 / 138 W |
| Total Power | 0x5a | PSU1 Pin + PSU2 Pin | ~2650 W |
| GPU0-GPU3 Temp | 0x60-0x63 | i2c-7 0x44-0x47 reg 0x00 | 53-56 °C, slowdown at 88, critical 90 |
| GPU0-GPU3 HBM Temp | 0x64-0x67 | i2c-7 0x44-0x47 reg 0x01 | 60-63 °C, critical 95 |
| GPU0-GPU3 Power | 0x68-0x6b | i2c-7 0x44-0x47 reg 0x02 | ~520 W each (88 W idle), cap 700 W |

Discrete sensors (in `sdr elist compact`): PSU1/PSU2 Status, PSU Redundancy,
Cooling Status, Leak CPU0 Plate, Leak CPU1 Plate, Leak VR Plate, Leak
Manifold, Leak Rear QD, Leak Chassis Tray, CPU0/CPU1 Status, Memory Status,
POST Status, Intrusion, Watchdog2.

### Liquid cooling

No fans. Both CPUs, all four GPUs and the VR/memory area sit under cold plates
fed by a manifold, which connects to the rack's coolant loop through the rear quick
disconnects. A coolant loop monitor on the manifold reports flow, pressure and
temperature. Six rope leak sensors run under the plates, the manifold, the
quick disconnects and along the drip tray.

If a leak sensor stays wet for 20 seconds with the host on, the BMC powers the
host off and won't power it back on until the sensor is dry. You can switch
that to log only in Setup (Server Mgmt).

| Part | What it is | Hot-swap |
|---|---|---|
| `CPU0_PLATE`, `CPU1_PLATE` | CPU cold plates | no |
| `VR_PLATE` | Cold plate over the VRs and memory | no |
| `GPU0_PLATE`-`GPU3_PLATE` | GPU cold plates (GPU and its HBM) | no |
| `MANIFOLD` | Coolant manifold (the loop monitor sits on it) | no |
| `REAR_QD` | Rear quick disconnects to the rack loop | no |
| `LEAK_HARNESS` | Cable harness for the leak sensors | no |

### PCIe

| BDF | Slot | Device | Link |
|---|---|---|---|
| 00:00.0 | | Root complex | |
| 00:14.0 | onboard | USB 3.2 xHCI controller (front USB port, the SBX-TOOLS stick) | |
| 02:00.0 | onboard | BMC display controller | Gen1 x1 |
| 18:00.0 | SLOT3 | SR-8 RAID controller | Gen4 x8 |
| 3b:00.0 / 3b:00.1 | SLOT2 | NX-100 2-port 100GbE | Gen4 x16 |
| 5e:00.0 | SLOT1 | NV-4 NVMe SSD | Gen4 x4 |
| 1a:00.0 (port 19:00.0) | GPU0 | SX-40 Accelerator, on CPU0 | Gen5 x16 |
| 3d:00.0 (port 3c:00.0) | GPU1 | SX-40 Accelerator, on CPU0 | Gen5 x16 |
| 9b:00.0 (port 9a:00.0) | GPU2 | SX-40 Accelerator, on CPU1 | Gen5 x16 |
| bc:00.0 (port bb:00.0) | GPU3 | SX-40 Accelerator, on CPU1 | Gen5 x16 |

The GPUs also link to each other over the GPU fabric on the baseboard (`sbxgpu
topo`). That isn't PCIe and doesn't show in lspci.

### POST codes

See [post-codes.md](post-codes.md).

---

## 7. Faults you can inject

| Type | Target | What you'll see |
|---|---|---|
| `pcie_link_degrade` | `SLOT1`-`SLOT3` | Link trains at lower width/speed, correctable AER errors in dmesg. POST, Setup, the UEFI shell (`pci -i`) and the kernel all show the reduced link. Fix: reseat (host off) |
| `i2c_device_dead` | `BUS:ADDR`, e.g. `3:0x48` | Chip stops answering: probe failure in the BMC boot log, `--` in i2cdetect, read errors, sensor `na`. A missing temperature or coolant input puts the BMC in failsafe (CPU power capped). Fix: replace the part it sits on (host off) |
| `coolant_flow_low` | `REAR_QD`, `CPU0_PLATE`, `CPU1_PLATE`, `VR_PLATE`, `GPU0_PLATE`-`GPU3_PLATE` | `REAR_QD`: flow goes critical, inlet pressure drops, coolant out temp climbs, both CPUs heat up and throttle, failsafe power cap. A clogged plate: small flow drop (Flow Low), pressure in up and out down, only the parts under that plate heat up. Fix: reseat `REAR_QD`, replace a plate (host off) |
| `coolant_leak` | `CPU0_PLATE`, `CPU1_PLATE`, `VR_PLATE`, `MANIFOLD`, `REAR_QD` | The leak sensor under that part goes wet, the SEL and `sbx-leakd` log it, the BMC cuts host power after 20 s, then the drip tray sensor trips too. Power on is blocked while it's wet. Fix: replace the leaking part |
| `leak_sensor_fault` | where a leak sensor sits: `CPU0_PLATE` ... `TRAY` | `-p mode=short` (default): false leak alarm while flow, pressure and the drip tray all look fine. `-p mode=open`: "Sensor Failure (cable open)". Fix: reseat or replace `LEAK_HARNESS` |
| `psu_ac_lost` | `PSU1`, `PSU2` | PSU input gone (cord or feed): SEL "Power Supply AC lost" and "Redundancy Lost", Vin 0 V, PMBus STATUS_WORD 0x2848, the other PSU carries the whole load. Host stays up. Fix: reseat the PSU (hot-swap) |
| `mem_ecc_errors` | `CPU0_MEM0`-`CPU1_MEM3` | Correctable ECC errors: EDAC lines in dmesg, `edac-util` counts, SEL "Correctable ECC" until "logging limit reached". `-p rate_per_min=N`. With `-p escalate_after_s=N` an uncorrectable error later crashes the host (MCE panic, SEL Uncorrectable ECC, OS Critical Stop, watchdog hard reset, BERT record on the next boot). Fix: replace that CPU's module (host off). An AC cycle doesn't help |
| `nvme_drop` | `SLOT1` | `-p drop_after_s=N` (default 1800) after every boot the drive stops answering: nvme timeouts, CSTS=0xffffffff, disk gone, ext4 remounts read-only, `lspci` shows rev ff, root port link down. A reboot brings it back until next time. Fix: reseat or replace (host off) |
| `mem_training_failure` | `CPU0_MEM0`-`CPU1_MEM3` | Next boot halts at memory training (POST 0x2E), SEL memory event, host tools unavailable. Fix: `lab power ac-cycle` (retrains from scratch), or replace that CPU's module |
| `sensor_stuck` | an I2C sensor id, e.g. `riser1_temp` (`lab debug state chassis` lists them) | The reading freezes at `-p value=N` (default: whatever it reads now), no jitter at all. With `-p chip_ok=true` the chip itself is fine and `i2cget` shows the real value, which points at the BMC, not the hardware. Fix: replace the part the chip is on (a firmware bug that causes this goes away with the update that fixes it) |
| `pcie_fatal` | `SLOT1`-`SLOT3` | `-p crash_after_s=N` (default 1200) after every boot: AER fatal error in dmesg, SEL "Bus Fatal Error", OS stop, watchdog reset, BERT record on the next boot. `-p part=RISER1` puts the real fault on the riser, so swapping the card doesn't help. Fix: replace the slot's card, or `RISER1` (host off) |
| `cmos_battery` | `CMOS_BATTERY` | VBAT reads low (`-p volts=2.31`). Nothing else until the box loses AC: then the BIOS loads defaults ("CMOS checksum error" in POST), the clock resets to 2025-01-01 and the boot order is lost. Fix: replace the battery, then put the settings back |
| `gpu_off_bus` | `GPU0`-`GPU3` | `-p drop_after_s=N` (default 900) after every boot the GPU stops answering on PCIe: dmesg "fallen off the bus", root port Link Down, `lspci` rev ff, `sbxgpu` shows LOST and the job dies. The BMC still reads its temps over i2c-7. A reboot brings it back for a while. Fix: reseat (host off), or replace |
| `hbm_row_remap` | `GPU0`-`GPU3` | Correctable HBM errors (`ce_per_min`), then one uncorrectable error at `ue_after_s`: job killed, row remap pending, GPU needs a reset. SEL Uncorrectable ECC for that GPU's HBM. Fix: `sbxgpu reset -i N` (no downtime), a host reboot, or replace |
| `hbm_remap_failure` | `GPU0`-`GPU3` | Like a row remap, but the stack has no spare rows: remapping fails, and the error comes back `ue_every_s` after every reset or reboot. Fix: replace the GPU (host off) |
| `gpu_pcie_gen` | `ALL` | Every GPU link trains at `speed_gts` (default 16, Gen4) instead of 32. No errors anywhere. Comes from GPU firmware 1.9.0. Fix: GPU firmware 1.9.1 and a reboot |
| `psu_output_fail` | `PSU1`, `PSU2` | The PSU's 12 V output sags (`sag_v`, `tau_s`): Predictive Failure under `warn_v`, then the PSU shuts itself off at `trip_v` (PMBus STATUS_VOUT undervoltage). Vin stays normal, so it isn't the cord. The other PSU carries the load. Fix: replace the PSU (hot-swap) |

Examples:

```
lab fault inject pcie_link_degrade SLOT2 -p width=8 -p speed_gts=16
lab fault inject coolant_flow_low REAR_QD
lab fault inject coolant_leak MANIFOLD
lab fault inject leak_sensor_fault TRAY -p mode=short
lab fault inject hbm_row_remap GPU3 -p ue_after_s=60
lab fault inject coolant_flow_low GPU1_PLATE
```

---

## 8. Host firmware

The host has UEFI firmware you can get into the same way you would on a real
server. Full walkthrough with exercises: [UEFI.md](UEFI.md).

Ways in:

| How | Where you land |
|---|---|
| F2 / Del / Esc / `s` during POST on `lab console host` | Setup |
| F11 / `b` during POST | Boot Manager |
| F12 / `n` during POST | Network boot first (fails, no DHCP), then the normal order |
| `ipmitool chassis bootdev bios`, then a power cycle | Setup |
| `systemctl reboot --firmware-setup` on the host | Setup |
| `efibootmgr -n 0004`, then reboot | UEFI shell, once |
| Nothing bootable in the boot order (e.g. you deleted the loader) | "No bootable option", then Setup |

The POST code reads `0x7A` while the host sits in Setup, the Boot Manager or
the shell, and `0x7B` when nothing could boot. `lab status` shows it.

### Setup

Numbered menus. Changes stay pending until you save.

| Page | What's there |
|---|---|
| Main | BIOS version, CPUs, usable memory, BMC IP, date/time |
| Advanced | Hyper-Threading, virtualization, power profile, SR-IOV, network boot (PXE), memory table, PCIe slots (capable vs current link) |
| Server Mgmt | BMC firmware and IP, coolant loop readings, leak sensors, leak response (power off / log only) |
| Boot | Timeout, BootNext, boot order (move up/down, enable/disable) |
| Security | Secure Boot on/off |
| Save & Exit | Save and reset, save and continue, discard, defaults, boot override, launch the UEFI shell |

Settings take effect where you'd expect. Hyper-Threading changes the CPU
count in dmesg, turning PXE off takes the PXE entries out of the boot order,
and Secure Boot decides what the shell is allowed to run.

### UEFI shell commands

| Command | What it does |
|---|---|
| `help [cmd]` | List commands, or detailed help with examples |
| `map [-r] [-v]` | Mapping table: `fs0:` (NVMe ESP), `fs1:` (USB stick), `blk0`-`blk4`, with device paths |
| `fs0:` / `fs1:` | Switch file system |
| `ls`, `cd`, `type`/`cat`, `vol` | Look around |
| `edit <file>`, `echo text > file`, `>>`, `cp`, `mv`, `rm`, `mkdir` | Change files (saved, survive reboots) |
| `devtree` | Device tree: root bridges, PCI devices, disks, partitions, file systems |
| `dh [handle] [-p protocol]` | Handles and protocols (`dh -p BlockIo`, `dh 4A`) |
| `drivers`, `devices`, `connect -r` | Loaded drivers and what they manage |
| `pci [bus dev func] [-i]` | PCI list, or one device with its link status |
| `smbiosview [-t type]` | SMBIOS: 0 BIOS, 1 system, 2 board, 3 chassis, 4 CPU, 9 slots, 17 memory, 38 IPMI |
| `memmap` | UEFI memory map |
| `acpiview -l` | ACPI tables |
| `dmpstore [name]` | UEFI variables in hex (`dmpstore BootOrder`) |
| `bcfg boot dump [-v]` / `add` / `mv` / `rm` | Boot options |
| `ifconfig -l`, `ifconfig -s eth0 dhcp`, `ping` | Network (there's no DHCP server, so it times out) |
| `ver`, `date`, `time`, `getmtc`, `stall`, `set`, `alias`, `cls`, `mode` | The usual |
| `reset [-w\|-c\|-s\|-fwui]` | Reboot, shut down, or reboot into Setup |
| `exit` | Back to the Boot Manager |
| `name.nsh` / `name.efi` | Run a script or a program. `startup.nsh` on fs0/fs1 runs when the shell starts |

Programs on the disks:

| File | What it does |
|---|---|
| `fs0:\EFI\sandbox\shimx64.efi` (or `grubx64.efi`, `\EFI\BOOT\BOOTX64.EFI`) | Boots Linux |
| `fs0:\EFI\sandbox\mmx64.efi` | Key manager, nothing to do |
| `fs1:\diag\sbxdiag.efi` | Hardware check: memory, PCIe links, coolant loop and leak sensors (asks the BMC), BMC. Not signed, so it needs Secure Boot off. Saves `fs1:\diag\results.txt` |
| `fs1:\scripts\*.nsh` | Example scripts |

---

## 9. What is not simulated

- Multipart firmware push (updates come from `fwrepo.lab` by URL)
- More than one node: it's a single box, not a rack
- The rack side of the coolant loop (CDU, pumps): the node only sees what
  arrives at its quick disconnects
- A full-screen UEFI editor: `edit` is line based
- I2C muxes, IPMB to other controllers
- Vendor specific ipmitool command sets (see section 4)
