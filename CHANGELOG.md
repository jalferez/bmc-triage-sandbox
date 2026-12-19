# Changelog

Every version is a git tag. To go back to one, see [Versions](#versions) at
the bottom.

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
