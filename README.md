# bmc-triage-sandbox

[![CI](https://github.com/jalferez/bmc-triage-sandbox/actions/workflows/ci.yml/badge.svg)](https://github.com/jalferez/bmc-triage-sandbox/actions/workflows/ci.yml)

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
- nine fault types: degraded PCIe link, dead I2C device, restricted coolant
  flow, coolant leak, faulty leak sensor cable, DIMM that fails memory
  training, PSU AC loss, DIMM ECC errors (that can escalate to a crash), NVMe
  drive dropping off the bus
- real log formats for those failures: EDAC, MCE, BERT, nvme timeouts, ext4
  going read-only, PMBus status bits, IPMI SEL event types
- a Redfish API (`lab serve`): Systems, Chassis, Managers, sensors with
  thresholds, PSUs, leak detectors, PCIe devices, memory ECC counts, the SEL,
  power and boot override actions, session tokens and roles. Same node as the
  consoles, so a fault shows up in both
- scenarios: practice tickets with a brief, hints, a root cause question and a
  grade based on what you actually did (did you read the SEL first, did you
  swap parts until it worked, did you pull something with the power on)

Coming next:

- Redfish event subscriptions and firmware update
- more scenarios (BMC firmware update gone wrong, CMOS battery, PCIe fatal errors)

Full list of everything you can run: [docs/COMMANDS.md](docs/COMMANDS.md).
First ticket, step by step: [docs/TUTORIAL.md](docs/TUTORIAL.md).
Scenarios and how grading works: [docs/SCENARIOS.md](docs/SCENARIOS.md).
Learning the firmware side: [docs/UEFI.md](docs/UEFI.md).
Redfish with curl: [docs/REDFISH.md](docs/REDFISH.md).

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

## Quick start: work a ticket

Start with the tutorial. It walks you through a whole ticket and every command
you'll use: [docs/TUTORIAL.md](docs/TUTORIAL.md).

```bash
lab scenario start first-ticket   # the guided one
lab scenario commands             # cheat sheet of everything you can run
lab scenario list                 # the rest
```

The three places you type:

| Where | Login | For |
|---|---|---|
| your WSL terminal (`lab ...`) | none | the ticket, power, reseat/replace parts |
| `lab console bmc` | `admin` / `admin` | `ipmitool`, `journalctl`, `i2cdetect` |
| `lab console host` | `host` / `host` | `lspci`, `dmesg`, `efibootmgr` |

Type `exit` (or Ctrl+D) to get out of a console and back to your terminal. After the tutorial, a ticket looks like this:

```
NIC slow after a drive swap  (nic-x8, easy)

TICKET 4471  node01  P3
Opened by: storage team

We swapped a drive on node01 yesterday afternoon. Since then the app team
says transfers top out around half of what they used to. Nothing is down,
it's just slow. Can someone take a look before the weekend?
```

Go find it (`lab console host`, `lspci -vv`, ...), fix it with `lab power` and
`lab hw`, then:

```
$ lab scenario submit
What was the root cause?
  1) the drive that was swapped is bad
  2) the NIC in SLOT2 isn't fully seated and trains at x8
  ...
Answer: 2

NIC slow after a drive swap
Fixed, with some mess: 75/100  (14 min)

 Points  Why
 -10     unsafe: Refused: SLOT2 is not hot-swappable. Power the host off first.
 -10     replace SLOT1 didn't fix anything
 -5      fixed, but reseat:SLOT2 would have done it cheaper
```

After the tutorial there are ten more: a PSU that lost its feed, a DIMM whose
ECC errors ended in a crash and reboot, an NVMe drive that keeps falling off
the bus, a leak that took the node down overnight, a
false leak alarm, the slow NIC, a dead sensor putting the BMC in failsafe, a
DIMM that won't train, a deleted boot loader, and a clogged cold plate. See
[docs/SCENARIOS.md](docs/SCENARIOS.md), including how to write your own.

## Usage

```bash
lab init                 # create a healthy node
lab status               # summary
lab console bmc          # BMC serial console (login: admin / admin)
lab console host         # host serial console (login: host / host), F2/F11 during POST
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
ipmitool sol activate    # jump to the host's console, exit (or Ctrl+C before login) to come back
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

The BMC's Redfish API (run it in its own terminal):

```bash
lab serve                                   # http://127.0.0.1:8000
curl -s -u admin:admin localhost:8000/redfish/v1/Systems/1
curl -s -u admin:admin localhost:8000/redfish/v1/Managers/1/LogServices/SEL/Entries
```

Things you can do from outside, like a tech standing at the rack:

```bash
lab power off|on|force-off|restart|cycle
lab bmc reset
lab hw parts             # every part, what's on it, hot-swap or not
lab hw reseat SLOT2
lab hw reseat REAR_QD
```

You can also break things by hand. These are dev commands and they show the
answers (during a scenario they cost you points):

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
src/triagelab/core/   models, storage, sim, faults, actions, boot logs, scenarios
src/triagelab/cli/    the lab command
src/triagelab/console/ serial consoles, boot output, login, shells, Setup, UEFI shell
src/triagelab/tools/  mock ipmitool, i2c tools, lspci, dmesg, journalctl
src/triagelab/redfish/ Redfish service (FastAPI) and the resources it serves
src/triagelab/data/   baseline node definition and scenarios (yaml)
docs/                 command reference, scenarios, Redfish, UEFI guide, POST codes
tests/
```

## Tests

```bash
pytest -q
ruff check src tests
ruff format --check src tests
```

GitHub Actions runs the same three on Python 3.11, 3.12 and 3.13 for every push.

## Note on the data

Every device name, part number, address, vendor ID and log message in here is made
up. Nothing is copied from real products or real logs. See [CLEAN_ROOM.md](CLEAN_ROOM.md).

## License

Apache 2.0
