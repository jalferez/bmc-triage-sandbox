# bmc-triage-sandbox

A practice lab for troubleshooting servers and BMCs without needing real hardware.

It simulates a compute node (BMC, sensors, fans, PSUs, I2C buses, PCIe devices, logs)
in Python. You break something on purpose, then track it down the same way you would
on a real box: Redfish calls, `ipmitool`, `lspci`, `i2cdetect`, `dmesg`. Everything
reads from the same state, so the API and the CLI tools always agree with each other.

I'm building this to get better at hardware triage and to give other people a place
to practice it too.

## Status

Work in progress. What works right now:

- node state model (system, BMC, chassis, sensors, I2C, PCIe, faults, logs)
- SQLite storage
- simulation: sensors move over time, threshold crossings land in the SEL,
  the host goes through POST/boot stages, dmesg is rebuilt on every boot
- four fault types: degraded PCIe link, dead I2C device, failed fan, DIMM that
  fails memory training
- power on/off/restart, BMC reset, SEL clear, reseat/replace parts (with rules,
  like no pulling PCIe cards with the host on)

Coming next:

- Redfish style REST API (FastAPI)
- fake `lspci`, `i2cdetect`, `i2cget`, `ipmitool` and `dmesg` inside `lab shell`
- guided scenarios with a brief, hints and grading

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
lab power off|on|force-off|restart|cycle
lab bmc reset
lab hw parts             # what you can reseat/replace
lab hw reseat SLOT2
lab hw replace FAN2
lab reset -y             # put everything back to healthy
```

Until the scenarios are done you can break things by hand. These are dev
commands and they show the answers:

```bash
lab fault types
lab fault inject fan_failure FAN2
lab fault inject pcie_link_degrade SLOT2 -p width=8
lab fault inject i2c_device_dead 3:0x48
lab fault inject dimm_training_failure DIMM_B2   # shows up on the next boot
lab debug sensors
lab debug log sel
lab debug log dmesg -n 20
```

The node is stored in `~/.local/share/triagelab/node.db`. Use `--db PATH` or set
`TRIAGELAB_DB` to put it somewhere else.

## How time works

Nothing runs in the background. Each command replays the time since the last
command, so if a fan died 10 minutes ago, the next command sees the CPUs at
10 minutes of heating, plus every SEL/dmesg entry that would have been logged
along the way.

## Layout

```
src/triagelab/core/   models, storage, sim, faults, actions, boot logs
src/triagelab/cli/    the lab command
src/triagelab/data/   baseline node definition (yaml)
docs/                 POST codes and other reference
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
