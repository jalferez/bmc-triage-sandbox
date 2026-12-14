# Scenarios

A scenario is a practice ticket. Something on the node is broken, you get the
ticket the way it would come in (vague, from someone who isn't a hardware
person), and you have to find what's wrong and fix it with the same tools you
would use on a real box. When you're done you submit and get graded.

- [Playing](#playing)
- [The scenarios](#the-scenarios)
- [How grading works](#how-grading-works)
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
lab console host       # lspci, dmesg, efibootmgr, F2/F11 during POST ...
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

Your best and last score for each scenario are kept, even across `lab reset`.

## The scenarios

| Name | Difficulty | Ticket |
|---|---|---|
| `nic-x8` | easy | NIC slow after a drive swap |
| `leak-overnight` | easy | Node powered off overnight |
| `false-leak` | medium | Leak alarm, but the tray is dry |
| `inlet-sensor` | medium | CPUs capped, nothing is hot |
| `dimm-train` | medium | Stuck in POST after patching |
| `no-boot` | hard | Host keeps landing in the UEFI shell |
| `warm-cpu1` | hard | CPU1 runs hot, CPU0 is fine |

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
| Each reseat/replace that didn't fix anything (parts swapping until it works) | -10 (up to 3) |
| Fixed it, but with a more expensive fix than needed (replaced what a reseat would have fixed) | -5 |
| Each unsafe action, like pulling a non-hot-swap part with the host on | -10 (up to 3) |
| Cleared the SEL before reading it | -15 |
| Each piece of evidence you didn't look at before touching hardware | -5 |
| Used `lab fault` or `lab debug` during the scenario | -25 |
| Each hint | -5 |
| Wrong root cause | -15 |

"Evidence" depends on the scenario. A leak ticket wants you to read the SEL
and look at the sensors before you start pulling parts, a slow NIC wants you
to look at the PCIe link. What counts for each kind:

| Evidence | Commands that count |
|---|---|
| `sel` | `ipmitool sel list`, `elist`, `get`, `save` (in band or out of band) |
| `sensors` | `ipmitool sdr ...`, `ipmitool sensor ...` |
| `journal` | `journalctl` on the BMC |
| `dmesg` | `dmesg` on the host |
| `pcie` | `lspci`, or `pci` in the UEFI shell |
| `i2c` | `i2cdetect`, `i2cget`, `i2cdump` |
| `firmware` | `efibootmgr`, `lsblk`, opening Setup or the Boot Manager, any UEFI shell command |
| `chassis` | `ipmitool chassis ...`, `ipmitool power ...` |

The verdict at the top: 90 and up is a clean fix, 70 and up is fixed with some
mess, anything lower is fixed the hard way. Not fixed is not fixed.

## Writing your own

A scenario is one yaml file. Start it with a path instead of a name:

```bash
lab scenario start ./my-scenario.yaml
```

Example with every field:

```yaml
id: slot3-slow                 # used for scores
title: RAID card slow
difficulty: easy               # just a label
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
evidence: [pcie, dmesg]        # what they should look at before touching parts
prefer: [reseat:SLOT3]         # the cheap correct fix, optional
checks: [faults, host_os]      # what "fixed" means, this is the default
                               # (faults, host_os, boots)
root_cause:
  question: What was the root cause?
  choices:
    - the drives are failing
    - the RAID card in SLOT3 trains at x4
  answer: 2                    # counts from 1
hints:
  - Compare LnkCap and LnkSta.
  - Reseat it with the host off.
debrief: |
  Shown after submit and abandon.
```

Notes:

- Times can be numbers (seconds) or `45s`, `10m`, `8h`, `1h30m`.
- Quote `"on"` and `"off"` in yaml, otherwise yaml reads them as true/false
  (the lab handles it either way, but it reads better).
- Fault types and targets are the same as `lab fault inject`, see
  [COMMANDS.md section 7](COMMANDS.md#7-faults-you-can-inject).
- Long `elapsed` values are fine. The sim replays them in up to 720 steps, so
  a 9 hour story uses 45 second steps.
- `boots` checks that a normal boot through BootOrder reaches an OS loader.
  Use it for boot problems so a one-time boot from the Boot Manager doesn't
  count as a fix.

To add one to the built-in list, drop the file in
`src/triagelab/data/scenarios/` and add a test for it in
`tests/test_scenarios.py` that plays it through.
