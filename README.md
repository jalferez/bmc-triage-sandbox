# bmc-triage-sandbox

A practice lab for troubleshooting servers and BMCs without needing real hardware.

It simulates a liquid-cooled compute node (BMC, sensors, coolant loop, leak
detection, PSUs, I2C buses, PCIe devices, UEFI firmware, logs) in Python. You break something on purpose, then track it down the same way you would
on a real box: Redfish calls, `ipmitool`, `lspci`, `i2cdetect`, `dmesg`. Everything
reads from the same state, so the API and the CLI tools always agree with each other.

I'm building this to get better at hardware triage and to give other people a place
to practice it too.

## Status

Work in progress. What works right now:

- a simulated node with a BMC, 40 analog sensors plus discrete ones, PSUs,
  I2C buses, PCIe devices and logs
- direct liquid cooling instead of fans: cold plates, a manifold, rear quick
  disconnects, a coolant loop monitor (flow, pressure, temps) and six leak
  sensors. The BMC powers the host off if a leak stays wet
- host UEFI firmware: F2 Setup, F11 Boot Manager, F12 network boot, and a UEFI
  shell (map, devtree, dh, pci, smbiosview, bcfg, dmpstore, .nsh scripts, .efi
  programs). `efibootmgr` on the host edits the same boot options
- serial consoles for the BMC and the host, with boot output and a login prompt
- BMC shell: `ipmitool`, `i2cdetect`, `i2cget`, `i2cset`, `i2cdump`, `journalctl`, `reboot`
- host shell: `lspci`, `dmesg`, `ipmitool` (in-band), `i2cdetect`/`i2cdump` on the
  DIMM SPD bus, `reboot`, `poweroff`
- `ipmitool`: chassis/power, mc, sdr, sensor (with thresholds), sel, fru, spd,
  lan, user, channel, session, sol, event, pef, dcmi, raw, i2c, exec, shell.
  `-I lanplus -H ... -U ... -P ...` checks the BMC IP and user table
- six BMC I2C buses plus the host SMBus, with chips you can actually read: temp
  sensors, a voltage monitor, PMBus PSUs and CPU regulators, the coolant loop
  monitor, the leak detection controller, an RTC, FRU EEPROMs (real IPMI FRU
  format) and DIMM SPD
- simulation: sensors move over time, threshold events land in the SEL, the
  host goes through POST and boot, the BMC daemons log to their journal
- six fault types: degraded PCIe link, dead I2C device, restricted coolant
  flow, coolant leak, faulty leak sensor cable, DIMM that fails memory training

Coming next:

- Redfish style REST API (FastAPI)
- guided scenarios with a brief, hints and grading

Full list of everything you can run: [docs/COMMANDS.md](docs/COMMANDS.md).
Learning the firmware side: [docs/UEFI.md](docs/UEFI.md).

## Setup (Linux or WSL)

Needs Python 3.11 or newer.

```bash
git clone https://github.com/jalferez/bmc-triage-sandbox.git
cd bmc-triage-sandbox
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
```

On a fresh Ubuntu/WSL install you might need `sudo apt install python3-venv` first.

## Usage

```bash
lab init                 # create a healthy node
lab status               # summary
lab console bmc          # BMC serial console (login: admin / sandbox)
lab console host         # host serial console (same login), F2/F11 during POST
lab reset -y             # put everything back to healthy
```

The first time you open a console after a boot you see that boot scroll by
(bootloader, kernel, services). After that it goes straight to the login
prompt. Reboot the BMC or the host and you get the new boot output next time.

Inside the BMC:

```bash
ipmitool sdr elist
ipmitool sel elist
ipmitool chassis status
ipmitool chassis power cycle
ipmitool sol activate    # jump to the host's console, Ctrl+C to come back
i2cdetect -l
i2cdetect -y 3
i2cget -y -f 3 0x48 0x00
i2cdump -y -f 6 0x50        # mainboard FRU EEPROM
ipmitool fru print 0
ipmitool power status
ipmitool sdr type "Cooling Device"   # coolant loop and leak sensors
journalctl -p err
reboot
```

Inside the host:

```bash
lspci -tv
lspci -vv -s 3b:00.0
dmesg -T --level=err,warn
efibootmgr -v
systemctl reboot --firmware-setup    # next boot stops in Setup
ipmitool sel list
reboot
```

Things you can do from outside, like a tech standing at the rack:

```bash
lab power off|on|force-off|restart|cycle
lab bmc reset
lab hw parts             # what you can reseat/replace
lab hw reseat SLOT2
lab hw reseat REAR_QD
```

Until the scenarios are done you can break things by hand. These are dev
commands and they show the answers:

```bash
lab fault types
lab fault inject coolant_flow_low REAR_QD
lab fault inject coolant_leak CPU0_PLATE
lab fault inject pcie_link_degrade SLOT2 -p width=8
lab fault inject i2c_device_dead 3:0x48
lab fault inject dimm_training_failure DIMM_B2   # shows up on the next boot
lab debug sensors
lab debug log sel
```

The node is stored in `~/.local/share/triagelab/node.db`. Use `--db PATH` or set
`TRIAGELAB_DB` to put it somewhere else.

## How time works

Nothing runs in the background. Each command replays the time since the last
command, so if coolant flow dropped 10 minutes ago, the next command sees the CPUs at
10 minutes of heating, plus every SEL/dmesg entry that would have been logged
along the way.

## Layout

```
src/triagelab/core/   models, storage, sim, faults, actions, boot logs
src/triagelab/cli/    the lab command
src/triagelab/console/ serial consoles, boot output, login, shells, Setup, UEFI shell
src/triagelab/tools/  mock ipmitool, i2c tools, lspci, dmesg, journalctl
src/triagelab/data/   baseline node definition (yaml)
docs/                 command reference, UEFI guide, POST codes
tests/
```

## Tests

```bash
pytest -q
ruff check src tests
```

## Note on the data

Every device name, part number, address, vendor ID and log message in here is made
up. Nothing is copied from real products or real logs. See [CLEAN_ROOM.md](CLEAN_ROOM.md).

## License

Apache 2.0
