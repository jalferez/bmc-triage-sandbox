# Tutorial: your first ticket

This walks you through one whole ticket, start to finish, using every kind of
command the lab has. Do this one first. After it, the other scenarios give you
the ticket and nothing else.

What you're learning here isn't the answer to this ticket, it's the loop you
use on every ticket:

1. read the ticket
2. look before you touch anything (logs, sensors, devices)
3. work out what's wrong
4. power off, fix it, power on
5. check that it's actually fixed
6. submit

## Before you start

If "BMC" doesn't mean much to you yet, read
[HOW_IT_WORKS.md](HOW_IT_WORKS.md) first, or at least run `lab map` and look
at the picture. Every step below makes more sense once you know the box has
two computers in it and which one can see what.

## Where you type things

There are three places, and it matters which one you're in.

| Where | How you get there | What it's for | Prompt looks like |
|---|---|---|---|
| Your terminal | it's just your terminal | the ticket (`lab scenario ...`) and your hands at the rack (`lab power`, `lab hw`) | `you@pc:~/bmc-triage-sandbox$` |
| The BMC | `lab console bmc`, login `admin` / `admin` | event log, sensors, BMC logs, I2C | `root@node01-bmc:~#` |
| The host (Linux) | `lab console host`, login `host` / `host` | PCIe devices, kernel log, boot entries | `host@node01:~$` |

To leave a console, type **`exit`** (or press **Ctrl+D**) at its prompt. That
drops you back in your terminal, venv still active. Ctrl+C does *not*
leave once you're logged in, it just cancels the line you're typing (it only
works to bail out during the boot text or at the login prompt). The `lab ...`
commands only work in your terminal, not inside a console.

If you forget a command, run `lab scenario commands` in your terminal.
It prints a cheat sheet of everything.

## Step 1: start the ticket

In your terminal:

```bash
lab scenario start first-ticket
```

```
TICKET 4400  node01  P3
Opened by: DC tech (Sam)

I was in the back of node01's rack yesterday re-running a network cable.
Today the app team says node01 is slower than its neighbors, and the BMC
web page shows a sensor alarm I haven't seen before. Can you check it out?
```

Two complaints: **slow**, and **a sensor alarm**. And a clue: somebody had
their hands in the rack yesterday.

Quick look at the overall state:

```bash
lab status
```

The host is on and running the OS (`OSRunning`), so this isn't a "server is
down" ticket.

## Step 2: look at the BMC

The BMC watches the hardware even when the OS is fine, so that's where to
start.

```bash
lab console bmc
```

Log in with `admin` / `admin`. You're now inside the BMC.

**The event log (SEL)** is the first thing to read on any ticket. It's the
hardware's diary: what happened, and when.

```bash
ipmitool sel elist
```

```
   4 | 12/13/2026 | 05:44:58 | Power Unit Host Power | power off | Asserted
   5 | 12/13/2026 | 05:51:03 | Temperature Inlet Temp | reading unavailable | Asserted
   6 | 12/13/2026 | 06:04:58 | Power Unit Host Power | power on | Deasserted
```

So the node was powered off (that's Sam working on it), the **Inlet Temp**
sensor stopped giving a reading while it was off, then it was powered back on.

**The sensors:**

```bash
ipmitool sdr elist
```

```
Inlet Temp       | 01h | ns  |   7.1 | no reading
Outlet Temp      | 02h | ok  |   7.1 | 30 degrees C
CPU0 Temp        | 03h | ok  |   3.1 | 48 degrees C
```

Everything is `ok` except Inlet Temp, which has no reading (`ns`). Nothing is
actually hot. Also try:

```bash
ipmitool sensor                     # same sensors with their thresholds
ipmitool sdr type "Cooling Device"  # coolant loop and leak sensors, all fine here
ipmitool chassis status             # power and fault flags
```

**The BMC's own logs** tell you what the BMC did about the missing sensor:

```bash
journalctl -p warning
journalctl | grep -i failsafe
```

```
sbx-sensord[412]: Inlet Temp: read failed on i2c-3 addr 0x48 reg 0x00: No such device or address (-6)
sbx-coold[398]: temperature input missing, entering failsafe: CPU power capped to 70%
```

That explains part of "slow": the BMC lost a temperature input, so it played
it safe and capped CPU power at 70%.

The journal also tells you **where** the sensor lives: bus 3, address 0x48.
Ask that bus who's there:

```bash
i2cdetect -y 3
```

```
40: -- -- -- -- -- -- -- -- -- UU -- -- -- -- -- --
50: UU -- -- -- -- -- -- -- -- -- -- -- -- -- -- --
```

0x49 and 0x50 answer (`UU`). 0x48 shows `--`: the chip isn't answering at
all. It's dead, not just reading wrong.

Type **`exit`** to leave the BMC.

## Step 3: look at the host

The sensor explains the CPU cap, but the ticket also says the network is slow
and Sam was messing with network cables. Look at the network card from the
OS side.

```bash
lab console host
```

Log in with `host` / `host`.

```bash
lspci
```

```
3b:00.0 Ethernet controller: Sandbox Devices NX-100 2-Port 100GbE Adapter (rev 01)
3b:00.1 Ethernet controller: Sandbox Devices NX-100 2-Port 100GbE Adapter (rev 01)
```

Now look at that card in detail. The interesting lines are `LnkCap` (what the
card can do) and `LnkSta` (what it actually got):

```bash
lspci -vv -s 3b:00.0
```

```
LnkCap: Port #0, Speed 16GT/s, Width x16, ASPM not supported
LnkSta: Speed 16GT/s, Width x8 (downgraded)
```

The card can run at x16 but only trained at x8: half the lanes, half the
bandwidth. That's the slow network. The kernel log backs it up with
correctable PCIe errors from the same card:

```bash
dmesg --level=err,warn | tail
```

```
sbxnic 0000:3b:00.1: PCIe Bus Error: severity=Corrected, type=Physical Layer, (Receiver ID)
```

A card that half-trains and throws physical layer errors right after someone
worked in the rack is almost always a card that isn't fully seated.

Type **`exit`** to leave the host.

## Step 4: work out what to fix

Back in your terminal:

```bash
lab hw parts
```

```
FRONT_IO_BOARD │ inlet temp chip (i2c 3:0x48), FRU EEPROM chip (i2c 3:0x50) │ no, power off first
SLOT2          │ Sandbox NX-100 2-Port 100GbE Adapter (PCIe 3b:00)          │ no, power off first
```

This maps what you found to physical parts:

- the dead chip at 3:0x48 sits on **FRONT_IO_BOARD**
- the x8 network card at 3b:00 is in **SLOT2**

You have two fixes, and picking the right one matters:

- `lab hw reseat PART`: pull it out and push it back in. Fixes a **bad
  contact**: a card that got bumped, a loose connector. Costs nothing.
- `lab hw replace PART`: put in a new one. Fixes a **dead part**. Costs a
  part, so don't do it when a reseat would do.

The card is fine, it's just not seated: **reseat SLOT2**. The sensor chip
doesn't answer at all, and reseating won't bring a dead chip back: **replace
FRONT_IO_BOARD**.

Neither part is hot-swap, so the host has to be off first. If you try with
the host on, the lab refuses and it counts against you as unsafe.

## Step 5: fix it

```bash
lab power off            # clean shutdown, like pressing the power button once
lab power status         # make sure it says Off before you touch anything
lab hw reseat SLOT2
lab hw replace FRONT_IO_BOARD
lab power on
```

The host takes about a minute to boot. `lab status` shows how far it got:
wait until Boot progress says `OSRunning`.

## Step 6: check it

Don't trust a fix you haven't checked. Look at the same things that were
wrong:

```bash
lab console host
lspci -vv -s 3b:00.0     # LnkSta: Speed 16GT/s, Width x16
```

`exit`, then:

```bash
lab console bmc
ipmitool sdr elist       # Inlet Temp has a reading again
journalctl | grep -i failsafe   # "leaving failsafe, CPU power cap removed"
```

`exit`.

## Step 7: submit

```bash
lab scenario submit
```

It asks what the root cause was. Pick the answer that matches what you found
(both problems), and you get your score and a write-up of what happened. If
you followed along, it's 100.

## What costs points

On the real scenarios:

- swapping parts that weren't broken (guessing until it works)
- touching hardware before you looked at the logs and sensors
- pulling a non-hot-swap part with the power on
- clearing the SEL before reading it (that's the evidence)
- replacing something a reseat would have fixed
- hints (free in this tutorial, 5 points each after)
- using `lab fault` or `lab debug`, which show the answer
- picking the wrong root cause

Full details are in [SCENARIOS.md](SCENARIOS.md#how-grading-works).

## Next

```bash
lab scenario list
lab scenario start nic-x8
```

Same loop, but no walkthrough this time. `lab scenario commands` has the
cheat sheet if you need it.
