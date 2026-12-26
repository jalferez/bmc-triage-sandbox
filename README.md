# bmc-triage-sandbox

[![CI](https://github.com/jalferez/bmc-triage-sandbox/actions/workflows/ci.yml/badge.svg)](https://github.com/jalferez/bmc-triage-sandbox/actions/workflows/ci.yml)

A practice lab for troubleshooting servers and BMCs, no hardware needed.

It simulates a liquid-cooled GPU node in Python: BMC, sensors, four GPUs with HBM, coolant
loop and leak detection, PSUs, I2C buses, PCIe devices, UEFI firmware and
logs. Something breaks, and you track it down the way you would on a real
box, with `ipmitool`, Redfish over `curl`, `lspci`, `i2cdetect` and `dmesg`.
Then you fix it and get graded on how you got there.

I'm building this to get better at hardware triage and to keep my programming and scripting skills on point, while giving other people a place to practice both as well.

## Install

Works on **Linux**, **macOS** and **Windows through WSL**. You need Python 3.11+ and git.

| OS | Get Python first |
|---|---|
| Ubuntu / Debian / WSL | `sudo apt install python3 python3-venv git` |
| macOS | `brew install python@3.12` ([Homebrew](https://brew.sh)) |
| Windows | Install WSL (`wsl --install` in PowerShell), then use the Ubuntu line above inside it |

On WSL, clone into your Linux home (`~`), not `/mnt/c/...`. The database
doesn't like the Windows filesystem.

Just want to use it? One command with [pipx](https://pipx.pypa.io)
(`brew install pipx` or `sudo apt install pipx`):

```bash
pipx install git+https://github.com/jalferez/bmc-triage-sandbox.git
```

Want to change it? Clone it:

```bash
git clone https://github.com/jalferez/bmc-triage-sandbox.git
cd bmc-triage-sandbox
python3 -m venv .venv            # on macOS: python3.12 -m venv .venv
source .venv/bin/activate        # do this in every new terminal
pip install -e '.[dev]'
```

## Look around first

Build a healthy node and check every place you'll be working:

```bash
lab init                 # creates the node
lab status               # power, boot progress, BMC firmware and IP, log counts
```

**1. Your terminal: you, standing at the rack**

```bash
lab power status         # Host power is On
lab hw parts             # every part you can reseat or replace
```

**2. The BMC console** (login `admin` / `admin`)

```bash
lab console bmc
```

The first time, you watch the BMC boot, which takes about 30 seconds. Then
log in and try:

```bash
ipmitool sdr elist       # every sensor
ipmitool sel elist       # event log
curl -k -u admin:admin https://localhost/redfish/v1/Systems/1     # Redfish
ipmitool sol activate    # jump to the host OS console (login host / host), exit comes back here
exit                     # back to your terminal
```

**3. The host console** (login `host` / `host`)

```bash
lab console host
```

You'll see POST and the kernel boot. During POST, F2 or `s` opens Setup and
F11 or `b` opens the Boot Manager. Then log in and try:

```bash
lspci                    # PCIe devices
dmesg --level=err,warn   # kernel problems
efibootmgr -v            # boot entries
exit
```

If all of that works, you're set. `lab reset -y` puts the node back to healthy
at any point.

## New to servers?

A server is two computers in one box: the BMC, which runs on standby power
and watches everything, and the host, which is the server itself. Knowing
which one can see what is most of the job.

```bash
lab map                  # the node drawn out: BMC, host, and every wire between them
lab map PSU1             # one part: what it is, who sees it, how to check it
lab guide                # what you're seeing -> start at the BMC or the host
```

Then read [docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md). It's short.

## Work a ticket

```bash
lab scenario start first-ticket    # guided, walks you through every command
lab scenario commands              # cheat sheet
lab scenario list                  # twenty tickets, easy to expert
```

You read the ticket, dig through the consoles, fix it with `lab power` and
`lab hw`, then `lab scenario submit`. The grade looks at what you did: did you
read the SEL first, did you swap parts until something worked, did you pull a
part with the power on. The walkthrough is in [docs/TUTORIAL.md](docs/TUTORIAL.md).

## Test yourself

```bash
lab test start           # 3 hard/expert tickets back to back, 5-10 min par each
lab progress             # every attempt, skills covered, what keeps costing you points
```

No hints in a test, and going over par costs points. Details in
[docs/SCENARIOS.md](docs/SCENARIOS.md#skills-tests-and-progress).

## What's simulated

| Area | What you get |
|---|---|
| BMC | `ipmitool` (sdr, sel, fru, chassis, lan, user, sol, raw, ...), `journalctl`, I2C tools, Redfish over `curl` (including UpdateService and EventService) |
| Host | `lspci`, `dmesg`, `sbxgpu`, `efibootmgr`, `lsblk`, `nvme`, `edac-util`, in-band `ipmitool` |
| Firmware | POST codes, Setup, Boot Manager, a UEFI shell, network boot. Version history, a firmware repo with release notes, updates through Redfish (BMC, BIOS, PSU, NIC, NVMe, GPU) |
| Cooling | cold plates, manifold, quick disconnects, coolant flow/pressure/temps, six leak sensors, leak power-off |
| Hardware | 54 analog sensors, four GPUs with HBM3, soldered LPDDR5X memory, PMBus PSUs, FRU EEPROMs, seven I2C buses |
| Faults | GPU off the bus, HBM errors with row remapping (pending or failed), GPU thermal slowdown, degraded PCIe link, fatal PCIe errors, dead I2C chip, stuck sensor, low coolant flow, leak, bad leak cable, memory training failure, ECC errors that end in a crash, PSU AC loss, failing PSU output, dead CMOS battery, NVMe dropping off the bus, BMC network misconfig, firmware with known bugs |

Everything reads from one node, so `ipmitool`, Redfish and the host always
agree. Time only moves when you run a command: each command replays what
happened since the last one.

## Docs

| | |
|---|---|
| [HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md) | New to servers? Start here: BMC vs host, what talks to what, where to look first |
| [TUTORIAL.md](docs/TUTORIAL.md) | First ticket, step by step |
| [COMMANDS.md](docs/COMMANDS.md) | Every command, the hardware map, injecting faults by hand |
| [SCENARIOS.md](docs/SCENARIOS.md) | The tickets, grading, skills tests, writing your own |
| [GPU.md](docs/GPU.md) | The GPUs and their HBM: what each side sees, row remapping, the GPU tickets |
| [REDFISH.md](docs/REDFISH.md) | Redfish with curl from the BMC, firmware updates, event subscriptions |
| [UEFI.md](docs/UEFI.md) | Setup, Boot Manager and the UEFI shell |
| [CHANGELOG.md](CHANGELOG.md) | What changed in each version, and how to go back to one |

## Development

```bash
pytest -q && ruff check . && ruff format --check .
```

CI runs this on Linux (Python 3.11 to 3.13) and macOS.

All device names, part numbers, addresses, IDs and log messages are made up.
See [CLEAN_ROOM.md](CLEAN_ROOM.md). Licensed under Apache 2.0.
