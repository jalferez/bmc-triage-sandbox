# Changelog

Every version is a git tag. To go back to one, see [Versions](#versions) at
the bottom.

## 0.8.0 (2027-01-02)

- `dmesg` on the BMC. It's the BMC's own kernel, not the host's: every I2C
  chip binding at boot, chips that fail to probe or stop answering, PMBus
  alerts from the PSUs, the leak controller's interrupts, the GPU
  management controllers powering with the host, and GPU status alerts
  (link down, row remap pending, remapping failed, slowdown) over i2c-7.
  Supports `-T`, `-l`, `-C` and `-c`.
- `journalctl -k` on the BMC shows the same lines, and they're in the
  journal (and Redfish's Journal log) as `kernel`.
- The BMC boot console and `dmesg` come from the same place, so they always
  match.
- Reading `dmesg` on the BMC counts as reading the BMC's logs when grading.

## 0.7.0 (2026-12-26)

GPUs and HBM. Still one node.

- Four GPUs (GPU0-GPU3, Sandbox SX-40, 96 GB HBM3 each), two per CPU on
  PCIe Gen5 x16, linked to each other over a GPU fabric. Each has its own
  cold plate. PSUs are 3200 W now so either one can still carry the load
  (about 2.65 kW).
- New host tool `sbxgpu`: status, `-q` detail, `topo`, and `reset -i N` to
  reset one GPU without taking the host down.
- The BMC sees each GPU over a new I2C bus 7 (temps, power, status bits,
  error counts). 12 new sensors, 54 in total. Works even when the host has
  lost the GPU.
- HBM errors the way GPUs really handle them: correctable errors, a
  contained uncorrectable error, row remapping that applies at the next GPU
  reset, and remapping failure when a stack runs out of spare rows.
- Thermal slowdown at 88 C: clocks drop, power drops, the job slows.
- Redfish: GPUs under `Processors`, HBM under `Memory/GPUn_HBM` with row
  remapping in `MemoryMetrics`, GPU firmware in `FirmwareInventory`.
- GPU firmware with history: 1.9.0 has a bug that trains every GPU link at
  Gen4, 1.9.1 fixes it.
- Faults: `gpu_off_bus`, `hbm_row_remap`, `hbm_remap_failure`,
  `gpu_pcie_gen`, and `coolant_flow_low` on any GPU plate.
- Five GPU tickets: `gpu-slow`, `gpu-missing` (medium), `hbm-remap` (hard),
  `hbm-remap-fail`, `gpu-fw-gen4` (expert). Ticket files renumbered so they
  stay in difficulty order.
- A GPU reset that didn't help doesn't cost points like a wasted part.
- Threshold events don't flap: a sensor has to back off a little before a
  threshold deasserts.
- `lab map` and `lab guide` cover the GPUs. New docs/GPU.md.

## 0.6.0 (2026-12-19)

For people who've never touched a server.

- `lab map`: the node drawn out from its current state. BMC and host side by
  side, what each runs on and remembers, the links between them (KCS, SOL,
  power, POST codes), every I2C bus and PCIe slot.
- `lab map PART`: one part explained. What it is, which computer can see it,
  the commands to check it, and whether to reseat or replace.
- `lab guide`: nine common symptoms, and for each one whether to start at
  the BMC or the host, the steps, and the usual causes.
- Both are free, even during a skills test.
- New docs/HOW_IT_WORKS.md: two computers in one box, standby vs main power,
  who talks to whom, what survives a reboot, where to look first.

## 0.5.1 (2026-12-19)

- Skills test: `lab test abandon` (or `lab scenario abandon`, or
  `lab test stop`) ends the whole test. `lab test skip` skips one ticket.
- Asking for a hint in a test says why there are none and how to practice
  that ticket with hints.

## 0.5.0 (2026-12-19)

The node looks like a real GPU compute board now.

- Memory is LPDDR5X soldered next to each CPU (`CPU0_MEM0` to `CPU1_MEM3`).
  Nothing to reseat; the replaceable part is `CPU0_MODULE` / `CPU1_MODULE`.
- `lab power ac-cycle`: pull both cords, wait, plug back in. Retrains memory.
- No fans anywhere: the PSU fan failure became a failing PSU output (12 V
  sags until the PSU shuts itself off), with new PSU Vout sensors.
- Tickets listed easy to expert. `dimm-train` is now `mem-train`,
  `psu-fan` is now `psu-output`.

## 0.4.0 (2026-12-19)

- Firmware: version history, a repo at `fwrepo.lab` with release notes,
  updates through Redfish UpdateService, update tasks.
- Redfish EventService: alerts pushed to a monitoring box.
- Ten new tickets (medium, hard, expert), par times, skills.
- `lab test`: timed skills test. `lab progress`: your history.
- `uname` and `hostname` show the lab box, SOL in the README tour.

## 0.3.0 (2026-12-14)

- Redfish lives on the BMC: curl it from the BMC shell, no web server.
- Runs on Linux, macOS and WSL, CI on both. Shorter README with a tour.

## 0.2.0 (2026-12-14)

- Real-world failures: PSU AC loss, ECC errors that end in a crash, NVMe
  dropping off the bus.
- Tutorial ticket, command cheat sheet, `admin`/`admin` and `host`/`host`
  logins.

## 0.1.0 (2026-12-14)

First playable version.

- Simulated node: BMC, host, sensors, liquid cooling, PSUs, I2C, PCIe, UEFI.
- BMC and host consoles, ipmitool, i2c tools, lspci, dmesg, journalctl.
- Scenarios with grading, seven starter tickets.

## Versions

```bash
git tag -n                     # every version and what it is
git checkout v0.4.0            # look at an old version (read only)
git checkout main              # back to the latest
pip install -e '.[dev]'        # after switching, so lab matches the code
```

Undo a change for good with `git revert <commit>`: it adds a new commit
that takes the old one back out, so nothing is lost.
