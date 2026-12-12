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
- a healthy baseline node with some boot history in the logs
- `lab init`, `lab status`, `lab reset`

Coming next:

- simulation (sensors change over time, threshold events hit the SEL)
- Redfish style REST API (FastAPI)
- fake `lspci`, `i2cdetect`, `i2cget`, `ipmitool` and `dmesg` inside `lab shell`
- fault scenarios: degraded PCIe link, dead I2C sensor, fan failure / thermal
  throttling, POST hang during memory init
- grading: did you find the root cause, fix it, and look at the right evidence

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
lab init       # create a healthy node
lab status     # summary
lab reset -y   # put it back to healthy
```

The node is stored in `~/.local/share/triagelab/node.db`. Use `--db PATH` or set
`TRIAGELAB_DB` to put it somewhere else.

## Layout

```
src/triagelab/core/   models, storage, baseline, boot logs
src/triagelab/cli/    the lab command
src/triagelab/data/   baseline node definition (yaml)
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
