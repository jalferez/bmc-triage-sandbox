# Scenarios

A scenario is a practice ticket. Something on the node is broken, you get the
ticket the way it would come in (vague, from someone who isn't a hardware
person), and you have to find what's wrong and fix it with the same tools you
would use on a real box. When you're done you submit and get graded.

**New here? Do [TUTORIAL.md](TUTORIAL.md) first** (`lab scenario start
first-ticket`). It walks you through one ticket using every command below.

- [Playing](#playing)
- [Your toolbox: every command you can use](#your-toolbox)
- [The scenarios](#the-scenarios)
- [How grading works](#how-grading-works)
- [Skills tests and progress](#skills-tests-and-progress)
- [Writing your own](#writing-your-own)

## Playing

```bash
lab scenario list                 # what's there and your best scores
lab scenario start leak-overnight # rebuilds the node and shows the ticket
```

Starting a scenario wipes the node and its logs, then replays what happened
before you got there. If the ticket says the node went down at 5am, the SEL,
the BMC journal and the sensor history already have everything from 5am
until now. You're walking up to the box after the fact, same as real life.

Then work it like a real ticket:

```bash
lab console bmc        # ipmitool sel elist, ipmitool sdr, journalctl ...
lab console host       # lspci, dmesg, efibootmgr, F2/F11 (or s/b) during POST ...
lab power off
lab hw reseat SLOT2
lab power on
```

Other commands while it's running:

```bash
lab scenario status    # show the ticket again
lab scenario hint      # next hint, 5 points each
lab scenario submit    # done, grade me
lab scenario abandon   # give up and show the answer
```

`submit` asks you what the root cause was (multiple choice) and then shows the
score with every point you lost and why, then a short write-up of what actually
happened. If the host is still booting when you submit, it tells you to wait.

`abandon` shows the answer but leaves the node broken, so you can go back and
see what the clues looked like now that you know.

Your scores, every attempt and your skills tests are kept, even across
`lab reset`. `lab progress` shows them.

## Your toolbox

Everything you can use to work a ticket. `lab scenario commands` prints a
short version of this in your terminal. The full reference with every option
is [COMMANDS.md](COMMANDS.md).

### In your terminal: the ticket

| Command | What it does |
|---|---|
| `lab scenario list` | All scenarios and your best scores |
| `lab scenario start NAME` | Start one (wipes the node, shows the ticket) |
| `lab scenario status` | Show the ticket again |
| `lab scenario commands` | Cheat sheet of everything on this page |
| `lab scenario hint` | Next hint (5 points, free in the tutorial) |
| `lab scenario submit` | Done: answer the root cause question and get graded |
| `lab scenario abandon` | Give up and see the answer |
| `lab map [PART]` | How the node fits together, or one part: who sees it, how to check it. Free |
| `lab guide [N]` | Where to look first for a symptom: BMC or host. Free |
| `lab status` | Host power, boot progress, POST code, BMC state |
| `lab progress` | Your history: tickets, skills, what keeps costing you points |
| `lab test start` | Timed skills test, harder tickets back to back |

### In your terminal: your hands at the rack

| Command | What it does | Real life |
|---|---|---|
| `lab power status` | On or off? | Looking at the power LED |
| `lab power on` | Power on | Press the power button |
| `lab power off` | Clean shutdown | Press the power button once |
| `lab power force-off` | Hard off | Hold the power button |
| `lab power restart` | Hard reset | Reset button |
| `lab power cycle` | Off, then on | |
| `lab power ac-cycle` | Both cords out for a minute, then back in. BMC goes down too | Full drain. Makes the board retrain memory |
| `lab bmc reset` | Reboot the BMC, host keeps running | |
| `lab hw parts` | Every part, what's on it (cards, chips with their I2C address), and whether it's hot-swap | Looking inside the chassis |
| `lab hw reseat PART` | Pull it out, push it back in | Fixes a bad contact: bumped card, loose connector |
| `lab hw replace PART` | Put in a new one | Fixes a dead part. Costs a part, so reseat first when it could be a contact problem |

Only PSUs are hot-swap. For anything else, `lab power off` and check
`lab power status` says Off before you reseat or replace it.

The parts: `SLOT1` (NVMe), `SLOT2` (network card), `SLOT3` (RAID card),
`CPU0_MODULE` / `CPU1_MODULE`, `PSU1`, `PSU2`, `FRONT_IO_BOARD`, `RISER1`, and the
cooling parts `CPU0_PLATE`, `CPU1_PLATE`, `VR_PLATE`, `MANIFOLD`, `REAR_QD`,
`LEAK_HARNESS`, and `CMOS_BATTERY`.

The memory is LPDDR5X soldered next to each CPU, like most GPU compute
boards, so there's no DIMM to reseat. A memory problem is either a training
glitch (`lab power ac-cycle` retrains it from scratch) or bad memory, and
then the part is the whole `CPU0_MODULE` / `CPU1_MODULE`.

### Inside the BMC (`lab console bmc`, login `admin` / `admin`)

| Command | Use it to |
|---|---|
| `ipmitool sel elist` | Read the event log. What happened and when. Start here |
| `ipmitool sdr elist` | See every sensor and its reading (`ns` = no reading) |
| `ipmitool sdr type "Cooling Device"` | Coolant flow, pressure, leak sensors |
| `ipmitool sensor` | Sensors with their thresholds |
| `ipmitool chassis status` | Power state and fault flags |
| `ipmitool power status` | Host on or off |
| `journalctl` / `journalctl -p warning` | BMC daemon logs: failsafe, sensor read errors, leak handling |
| `dmesg` / `dmesg -l err,warn` | The BMC's own kernel: chips that don't answer, PSU and GPU alerts. Not the host's dmesg |
| `i2cdetect -y BUS` | Which chips answer on an I2C bus (`--` means nothing answered) |
| `i2cget -y BUS ADDR REG` / `i2cdump -y BUS ADDR` | Read a chip's registers |
| `ipmitool fru print` | Part numbers and serials |
| `ipmitool mc info` | BMC firmware version |
| `ipmitool lan print 1` | BMC IP, gateway, VLAN |
| `curl http://fwrepo.lab/` | The firmware repo: images and release notes |
| `reboot` | Reboot the BMC |

Type `exit` (or Ctrl+D) to leave.

### Inside the host (`lab console host`, login `host` / `host`)

| Command | Use it to |
|---|---|
| `lspci` | List PCIe devices |
| `lspci -vv -s 3b:00.0` | One device in detail. `LnkCap` = what it can do, `LnkSta` = what it got |
| `lspci -tv` | PCIe tree |
| `dmesg` / `dmesg --level=err,warn` | Kernel log: PCIe errors, driver problems |
| `efibootmgr -v` | Boot entries and boot order |
| `nvme list` / `nvme smart-log /dev/nvme0` | NVMe drives the kernel sees, and their health |
| `edac-util` / `edac-util -v` | Memory error counts per location (`CPU0_MEM2` ...) since this boot |
| `sbxgpu` | The four GPUs on one screen: temps, power, clocks, HBM errors, row remapping, the job |
| `sbxgpu -q -i N` | One GPU in detail: PCIe link, ECC since reset and lifetime, pending/failed remaps |
| `sbxgpu reset -i N` | Reset one GPU, host stays up |
| `lsblk` | Disks and partitions |
| `ipmitool sel elist` | The BMC event log, from the host side |
| `reboot`, `poweroff` | |

Type `exit` (or Ctrl+D) to leave.

### Redfish (also inside the BMC)

Same BMC, same login, the API way. Every call is
`curl -k -u admin:admin https://localhost/redfish/v1/<path>`, reads count as
evidence the same way the tools do (see the table under grading):

| Path | Same idea as |
|---|---|
| `Managers/1/LogServices/SEL/Entries` | `ipmitool sel elist` |
| `Chassis/1/Sensors/<id>` | `ipmitool sensor` (thresholds included) |
| `Chassis/1/PowerSubsystem/PowerSupplies/PSU1` | PSU status in `sdr` |
| `Chassis/1/ThermalSubsystem/LeakDetection/LeakDetectors` | leak sensors in `sdr` |
| `Systems/1/PCIeDevices/<slot>` | `lspci -vv` link width |
| `Systems/1/Memory/<slot>/MemoryMetrics` | `edac-util -v` |
| `Systems/1/Processors/GPU0` | `sbxgpu -q -i 0` |
| `Systems/1/Memory/GPU0_HBM/MemoryMetrics` | HBM errors and row remapping in `sbxgpu -q` |
| `Systems/1/Actions/ComputerSystem.Reset` (POST) | `ipmitool chassis power ...` |
| `UpdateService/FirmwareInventory` | every firmware version on the box |
| `Managers/1/LogServices/UpdateHistory/Entries` | who flashed what, and when |
| `UpdateService/Actions/UpdateService.SimpleUpdate` (POST) | flashing a new image |

Full walkthrough: [REDFISH.md](REDFISH.md).

### During host boot (on `lab console host`)

| Key | Goes to |
|---|---|
| F2 or `s` | Setup (BIOS settings, boot order) |
| F11 or `b` | Boot Manager (pick a boot entry, or the UEFI shell) |
| F12 or `n` | Network boot |

In the UEFI shell: `map`, `fs0:`, `ls`, `cp`, `bcfg boot dump -v`, `pci`,
`reset`. See [UEFI.md](UEFI.md).

## The scenarios

| Name | Tier | Par | Ticket |
|---|---|---|---|
| `first-ticket` | tutorial | 15m | Walkthrough, follow [TUTORIAL.md](TUTORIAL.md) |
| `nic-x8` | easy | 5m | NIC slow after a drive swap |
| `leak-overnight` | easy | 5m | Node powered off overnight |
| `psu-redundancy` | easy | 5m | Yellow light, nothing's down |
| `false-leak` | medium | 8m | Leak alarm, but the tray is dry |
| `inlet-sensor` | medium | 8m | CPUs capped, nothing is hot |
| `mem-train` | medium | 8m | Stuck in POST after patching |
| `ecc-reboot` | medium | 8m | Rebooted itself overnight |
| `nvme-readonly` | medium | 8m | Read-only file system, again |
| `cmos-battery` | medium | 8m | Didn't come back after the power work |
| `bios-update-defaults` | medium | 8m | BIOS update, then a shell prompt |
| `psu-output` | medium | 8m | Redundancy lost, cord looks fine |
| `bmc-vlan` | medium | 6m | BMC fell off the network |
| `stuck-sensor` | medium | 8m | A temperature that never moves |
| `gpu-slow` | medium | 8m | Training got slower, nothing is down |
| `gpu-missing` | medium | 8m | Three GPUs out of four |
| `no-boot` | hard | 10m | Host keeps landing in the UEFI shell |
| `warm-cpu1` | hard | 10m | CPU1 runs hot, CPU0 is fine |
| `bmc-fw-regression` | hard | 10m | Slow since the BMC update |
| `pcie-fatal-riser` | hard | 10m | Rebooting every twenty minutes, again |
| `nvme-fw` | hard | 10m | Read-only again, new drive and all |
| `hbm-remap` | hard | 10m | Uncorrectable error on GPU3, no reboots allowed |
| `weekend-alerts` | expert | 10m | A weekend's worth of alerts |
| `row-power-work` | expert | 10m | After the row power work |
| `hbm-remap-fail` | expert | 10m | GPU0 keeps crashing jobs, resets don't help |
| `gpu-fw-gen4` | expert | 10m | Half speed since the maintenance window |

Par is how long the ticket should take someone who knows what they're doing.
In practice it's just shown next to your time. In a skills test, going over
costs points.

Expert tickets have more than one thing going on, and some of what's in the
logs has nothing to do with the problem. Part of the job is telling those
apart.

Most of them follow failures that show up in data centers all the time. The
logs use the same messages and formats the Linux kernel, nvme-cli, edac-util,
PMBus and IPMI really produce (same error codes, same sequence of events), so
what you learn reading them carries over to a real box. All serials,
addresses and timestamps are made up.

Don't read the yaml files in `src/triagelab/data/scenarios/` before playing,
they have the answers.

## How grading works

Everything you do is recorded: every `lab` command, every command you run in
the BMC and host shells, every UEFI shell command, opening Setup or the Boot
Manager, and every part you reseat or replace. The grade comes from that
record plus the state of the node when you submit.

You start at 100.

| What | Points |
|---|---|
| Ticket not fixed (problem still there, host not running the OS, or for boot issues: a normal reboot still doesn't reach the OS) | -50 |
| Each reseat/replace that didn't fix anything (parts swapping until it works). A GPU reset (`sbxgpu reset`) never counts here: no part, no downtime | -10 (up to 3) |
| Fixed it, but with a more expensive fix than needed (replaced what a reseat would have fixed) | -5 |
| Took the host down when the fix didn't need it (only on tickets that say to keep it up) | -10 |
| Each unsafe action, like pulling a non-hot-swap part with the host on | -10 (up to 3) |
| Cleared the SEL before reading it | -15 |
| Each piece of evidence you didn't look at before touching hardware | -5 |
| Used `lab fault` or `lab debug` during the scenario | -25 |
| Each hint | -5 (0 in the tutorial) |
| Wrong root cause | -15 |
| Skills test only: each minute over par | -2 (up to 20) |

"Evidence" depends on the scenario. A leak ticket wants you to read the SEL
and look at the sensors before you start pulling parts, a slow NIC wants you
to look at the PCIe link. What counts for each kind:

| Evidence | Commands that count |
|---|---|
| `sel` | `ipmitool sel list`, `elist`, `get`, `save` (in band or out of band) |
| `sensors` | `ipmitool sdr ...`, `ipmitool sensor ...` |
| `journal` | `journalctl` or `dmesg` on the BMC |
| `dmesg` | `dmesg` on the host |
| `pcie` | `lspci`, or `pci` in the UEFI shell |
| `i2c` | `i2cdetect`, `i2cget`, `i2cdump` |
| `firmware` | `efibootmgr`, `lsblk`, opening Setup or the Boot Manager, any UEFI shell command |
| `chassis` | `ipmitool chassis ...`, `ipmitool power ...` |
| `updates` | `ipmitool mc info`, Redfish `UpdateService`, `TaskService` or `UpdateHistory` |
| `notes` | `curl` of a `RELEASE-NOTES.txt` on `fwrepo.lab` |
| `lan` | `ipmitool lan print`, Redfish `EthernetInterfaces` |

Redfish reads count too: the SEL entries for `sel`, `Sensors` /
`PowerSubsystem` / `ThermalSubsystem` for `sensors`, `PCIeDevices` for `pcie`,
`Storage` for `firmware`, `Systems/1` or `Chassis/1` for `chassis`. A Redfish
`LogService.ClearLog` counts as clearing the SEL.

The verdict at the top: 90 and up is a clean fix, 70 and up is fixed with some
mess, anything lower is fixed the hard way. Not fixed is not fixed.

## Skills tests and progress

A skills test is a timed run of harder tickets, back to back, the way a
practical interview or an on-call shift goes.

```bash
lab test start                     # 3 tickets from hard + expert
lab test start --tier medium       # medium + hard
lab test start --count 4 --seed 7  # same seed, same tickets
lab test status                    # which ticket, how long you've been on it
lab test skip                      # skip this ticket (0 points), on to the next
lab test abandon                   # end the whole test, unfinished tickets score 0
```

Each ticket is 5 to 10 minutes of par. The tickets are picked to cover as
many skills as possible, easier ones first. The rules:

- No hints, and no `lab fault` / `lab debug` / spoiler commands. Want
  hints on a ticket? Play it on its own: `lab scenario start NAME`.
- `lab map` and `lab guide` still work. They explain the hardware, not the
  ticket.
- `lab scenario submit` grades the ticket and starts the next one.
  `lab test skip` skips it for 0. `lab test abandon` (or
  `lab scenario abandon`) ends the whole test.
- Every minute over par costs 2 points, up to 20 per ticket.
- You pass with an average of 70 or more and every ticket fixed.

At the end you get a report per ticket and per skill. `lab reset` in the
middle ends the test.

`lab progress` shows everything you've done so far:

- **Tickets**: tries, best, last, average time against par.
- **Skills**: how many tickets you've touched for each skill and your
  average best score. The skills are `logs`, `sensors`, `power`, `cooling`,
  `memory`, `pcie`, `storage`, `boot`, `firmware`, `network`, `i2c`,
  `redfish` and `judgment`.
- **What cost you points**: the habits that show up the most over your last
  20 attempts, like skipping the SEL or swapping parts.
- **Skills tests**: every test, its scores and pass or fail.

`lab progress --clear` forgets all of it.

## Writing your own

A scenario is one yaml file. Start it with a path instead of a name:

```bash
lab scenario start ./my-scenario.yaml
```

Example with every field:

```yaml
id: slot3-slow                 # used for scores
title: RAID card slow
difficulty: easy               # tutorial, easy, medium, hard, expert
par: 5m                        # how long it should take (default by tier)
skills: [pcie, logs]           # see lab progress for the list
brief: |
  TICKET 9001  node01  P3
  Backups on node01 take twice as long since Tuesday.
elapsed: 3h                    # story starts 3 hours before you do
events:                        # what happens, in time order (at = time after the start)
  - at: 0
    power: "off"               # on, off, force-off, restart, cycle
  - at: 5m
    fault: {type: pcie_link_degrade, target: SLOT3, params: {width: 4}}
  - at: 30m
    power: "on"
  # - at: 1m
  #   delete: 'fs0:\EFI\sandbox\shimx64.efi'   # remove a file from the ESP
  # - at: 2h
  #   firmware: {component: BMC, version: 1.5.0-sandbox}   # a real update, BMC reboots
  # - at: 3h
  #   ac: lost                   # facility power, then "restored"
  # - at: 4h
  #   hw: replace:SLOT1          # work someone did before you got there
  # - at: 5h
  #   sel: {message: Chassis intrusion, sensor: Intrusion, severity: Warning}
  # - at: 5h
  #   journal: {unit: sbx-coold, message: coolant setpoint reloaded}
  # - at: 6h
  #   bmc_lan: {vlan_id: 42}     # ip_address, netmask, gateway, vlan_id, ip_source
evidence: [pcie, dmesg]        # what they should look at before touching parts
prefer: [reseat:SLOT3]         # the cheap correct fix, optional
checks: [faults, host_os]      # what "fixed" means, this is the default
                               # (faults, host_os, boots, bmc_lan)
# expect_firmware: {BIOS: SBX-BIOS 2.4.0}   # fixed only if this is what's running
root_cause:
  question: What was the root cause?
  choices:
    - the drives are failing
    - the RAID card in SLOT3 trains at x4
  answer: 2                    # counts from 1
hints:
  - Compare LnkCap and LnkSta.
  - Reseat it with the host off.
hint_cost: 5                   # points per hint, 0 makes them free
no_downtime: false             # true: powering the host off costs 10 points
debrief: |
  Shown after submit and abandon.
```

Notes:

- Times can be numbers (seconds) or `45s`, `10m`, `8h`, `1h30m`, `2d`.
- Quote `"on"` and `"off"` in yaml, otherwise yaml reads them as true/false
  (the lab handles it either way, but it reads better).
- Fault types and targets are the same as `lab fault inject`, see
  [COMMANDS.md section 7](COMMANDS.md#7-faults-you-can-inject).
- Long `elapsed` values are fine. The sim replays them in up to 720 steps, so
  a 9 hour story uses 45 second steps.
- Firmware versions have to exist in `src/triagelab/data/firmware.yaml`.
  A release there can carry a known issue (a fault that comes with it and goes
  away with the next update), which is how the firmware tickets work.
- `bmc_lan` checks the BMC is reachable on the management network again.
- `boots` checks that a normal boot through BootOrder reaches an OS loader.
  Use it for boot problems so a one-time boot from the Boot Manager doesn't
  count as a fix.

To add one to the built-in list, drop the file in
`src/triagelab/data/scenarios/` and add a test for it in
`tests/test_scenarios.py` (or `tests/test_new_scenarios.py`) that plays it
through.
