# How a server node works (read this first)

The tutorial tells you what to type. This page tells you why: what is
inside the box, which part talks to which, and how to decide whether to
look at the BMC or the host. Fifteen minutes here saves hours of guessing
later.

The lab draws all of this for you as well:

```
lab map            the whole node, drawn from the current state
lab map PSU1       one part: what it is, who can see it, how to check it
lab guide          symptoms, and whether to start at the BMC or the host
lab guide 3        the steps for one symptom
```

They don't give anything away, so use them as often as you like, even in a
skills test.

## One box, two computers

The thing to get first: **a server is two computers in one box.**

| | BMC (`node01-bmc`) | Host (`node01`) |
|---|---|---|
| What it is | a small management computer on the mainboard | the server itself: CPU0, CPU1, four GPUs, memory, PCIe cards, disks |
| Power | **standby power**: runs whenever the cords are plugged in | **main power**: only runs when powered on |
| OS | its own small Linux | the Linux the customer runs |
| You get in with | `lab console bmc`, `admin` / `admin` | `lab console host`, `host` / `host` |
| Tools | `ipmitool`, `i2cdetect`/`i2cget`, `journalctl`, `dmesg`, `curl` (Redfish) | `lspci`, `dmesg`, `sbxgpu`, `edac-util`, `nvme`, `lsblk`, `efibootmgr` |
| Remembers | event log (SEL), journal, firmware history: they survive host crashes and reboots. Its own `dmesg` starts over when the BMC reboots | almost nothing: `dmesg` and memory error counts start fresh every boot |

The BMC exists so somebody can look after the host without being in front
of it. It reads every sensor, keeps the event log, and can press the host's
power button for you. Because it's on standby power it keeps working
when the host is off, hung or crashed. That's why it is almost always the
first place you look.

## Standby vs main power

When the power cords are in, the PSUs give the board a small **standby**
rail. That's enough for the BMC, the sensors and the leak detection. The
host stays off.

When you power the host on (`lab power on`, or `ipmitool chassis power on`
on the BMC), the PSUs turn on the main 12 V rail, the CPU voltage
regulators (VRs) start, and the host begins POST (the firmware's power-on
self test), then boots Linux.

So:

- **Host off, BMC up:** normal. The host is just switched off.
- **Host off, BMC down too:** the box has no power at all (both cords,
  both PSUs, or the feed), or the BMC is rebooting.
- `lab power off` turns off the host. Only `lab power ac-cycle` (pulling
  the cords) turns off the BMC too.

## Who talks to whom

```
 management network 192.0.2.x
   | Redfish (curl), ipmitool -I lanplus
   v
 +-------+  KCS (in-band IPMI)   +--------+
 |       |<--------------------->|        |
 |  BMC  |  SOL (serial console) |  HOST  |----- PCIe ----- SLOT1 NVMe drive
 |       |<--------------------->|        |                 SLOT2 100GbE NIC
 |       |-- power/reset ------->|        |                 SLOT3 RAID controller
 |       |                       |        |                 GPU0-GPU3 (96 GB HBM each,
 |       |                       |        |                   GPU fabric between them)
 |       |<-- POST codes --------|        |----- memory ---- CPU0_MEM0-3, CPU1_MEM0-3
 +-------+                       +--------+
     |
   I2C / PMBus wires
     |-- bus 1: voltages, PSU1, PSU2
     |-- bus 2: RISER1 temperature and FRU
     |-- bus 3: inlet and outlet temperature, front I/O board FRU
     |-- bus 4: CPU0 and CPU1 voltage regulators
     |-- bus 5: leak sensors, coolant flow / pressure / temperature
     |-- bus 6: mainboard FRU, real-time clock
     |-- bus 7: GPU0-GPU3 management (temps, power, HBM error flags)
```

`lab map` draws the same picture with the live state filled in.

What each link is:

| Link | Between | What goes over it | You see it with |
|---|---|---|---|
| **I2C / PMBus** | BMC and the chips on the board | sensor readings, PSU status, FRU (part number) data | `ipmitool sdr`, `i2cdetect -y N`, `i2cget` |
| **Management network** | you and the BMC | Redfish (HTTPS) and IPMI over LAN | `ipmitool lan print 1`, `curl https://localhost/redfish/v1` |
| **KCS** | host and BMC, inside the box | IPMI commands from the host's OS, no network needed | `ipmitool sel elist` on the **host** |
| **SOL** (serial over LAN) | BMC and the host's serial port | the host's console text: boot messages, login prompt | `ipmitool sol activate` on the BMC |
| **Power / reset** | BMC to the host | the BMC presses the host's buttons | `ipmitool chassis power on/off/cycle` |
| **POST codes** | host firmware to the BMC | a number for each boot step | `lab status` |
| **PCIe** | CPUs and cards, CPUs and GPUs | everything the cards do, data in and out of the GPUs | `lspci`, `dmesg` on the host |
| **GPU fabric** | GPU to GPU | the GPUs sharing work during training | `sbxgpu topo` on the host |

A few things follow from this, and they're what most tickets turn on:

- **The host has no idea the PSUs, coolant or leak sensors exist.** They
  hang off the BMC's I2C buses. Power and cooling problems are BMC problems.
- **The BMC can't see inside a PCIe card.** It gets a summary (Redfish
  `PCIeDevices`) and a SEL entry when a fatal bus error happens. The link
  width, driver errors and timeouts are only in `lspci` and `dmesg` on the
  host, and only while the host is up.
- **Memory is seen from both sides.** The host sees errors as they happen
  (`edac-util`, `dmesg`). The BMC logs the bad ones in the SEL, and the
  SEL survives the crash.
- **GPUs are seen from both sides too, separately.** The host drives them
  over PCIe (`sbxgpu`, `dmesg`). The BMC reads each GPU's temperature,
  power and error flags over I2C bus 7, which doesn't go through PCIe. So
  when a GPU falls off the bus, the host loses it but the BMC can still
  read it. That tells you the GPU is alive and the link is the problem.
  More in [GPU.md](GPU.md).
- **The SEL is one log you can read from two places.** `ipmitool sel elist`
  on the BMC, on the host (over KCS), and through Redfish all read the same
  log.

## What survives what

| Event | BMC event log (SEL) | BMC journal | Host `dmesg` | Memory error counts | GPU errors since reset | GPU lifetime errors, remapped rows |
|---|---|---|---|---|---|---|
| Host reboot or crash | kept | kept | **gone** | **reset** | **reset** | kept |
| `sbxgpu reset -i N` | kept | kept | kept | kept | **reset** (that GPU) | kept |
| `lab bmc reset` | kept | kept | kept (host stays up) | kept | kept | kept |
| `lab power ac-cycle` | kept | kept | **gone** | **reset** | **reset** | kept |
| `ipmitool sel clear` | **gone** (don't, it's evidence) | kept | kept | kept | kept | kept |

**`dmesg` means two different logs.** On the host it's the host's kernel:
PCIe, drivers, disks, GPUs, memory errors. On the BMC it's the BMC's own
kernel: its I2C chips, PSU and GPU alerts, its network port. The BMC's
`dmesg` starts over when the BMC reboots (`lab bmc reset`, `lab power
ac-cycle`) but keeps going through host reboots. The same lines also stay in
the BMC journal (`journalctl -k`).

If the host crashed and came back, whatever it printed before the crash is
gone from `dmesg`. The SEL still has it. Read the SEL before you reboot
anything.

## Where to look first

1. **Read the ticket.** What did the customer actually see, and when?
2. **`lab status`.** Is the BMC up? Is the host on? Where did POST stop?
3. **The SEL, always:** `lab console bmc`, then `ipmitool sel elist`.
   Read from the bottom up and look at timestamps around when the ticket
   says it started.
4. **Go where the SEL points:**

| What the SEL / ticket is about | Look at | Why |
|---|---|---|
| PSU, power, AC lost, voltage | BMC: `ipmitool sdr type 'Power Supply'`, `journalctl -u sbx-sensord` | PSUs are on the BMC's PMBus |
| Leak, coolant, temperature | BMC: `ipmitool sdr type 'Cooling Device'`, `journalctl -u sbx-coold -u sbx-leakd` | cooling sensors are on the BMC's I2C |
| Memory, ECC | both: SEL for history, `edac-util -v` on the host for now | host sees live errors, BMC keeps the record |
| A card, slot, link speed, "Bus Fatal Error" | host: `lspci -vv`, `dmesg --level=err,warn` | only the host talks PCIe |
| Disk, read-only filesystem | host: `nvme list`, `nvme smart-log`, `dmesg` | the drive is a PCIe device |
| Host won't boot / stuck in POST | `lab status` for the POST code, then the SOL console | the host's own logs don't exist yet |
| Can't reach the BMC | the host: `ipmitool lan print 1` (over KCS), or `lab console bmc` (serial) | its network is what's broken, so come in another way |
| After a firmware update | BMC: Redfish `FirmwareInventory` and `UpdateHistory`, release notes at `fwrepo.lab` | the BMC keeps the version history |

5. **Find the part, then decide reseat or replace.** `lab map PART` and
   `lab hw parts` tell you whether it's hot-swap. Anything that isn't
   needs `lab power off` first, or it counts as unsafe.
6. **Check it's fixed.** Same reads as before. Errors gone, sensor back to
   normal, link at full width. Then `lab scenario submit`.

`lab guide` has the full steps for each symptom.

## Words you'll see

| Word | Means |
|---|---|
| BMC | baseboard management controller: the second computer |
| SEL | system event log, kept by the BMC |
| SDR | sensor data records: the BMC's list of sensors and thresholds |
| IPMI / `ipmitool` | the old standard way to talk to a BMC |
| Redfish | the newer one: JSON over HTTPS, here only via `curl` from inside the BMC |
| PMBus | I2C with a standard command set for power supplies and regulators |
| FRU | field replaceable unit, and the little EEPROM that holds its serial number |
| POST | power-on self test, the firmware's checks before the OS boots |
| PCIe, BDF | the bus the cards sit on; `3b:00.0` is a card's address (bus:device.function) |
| EDAC | the Linux kernel's memory error counting |
| VR | voltage regulator, turns 12 V into what a CPU needs |
| GPU | the accelerators that run training jobs; four here, GPU0-GPU3 |
| HBM | high bandwidth memory, stacked on the GPU package. Not a separate part |
| Row remapping | the GPU retiring a bad HBM row and using a spare instead. Takes effect at the next GPU reset |
| Thermal slowdown | a hot GPU dropping its clocks to protect itself |
| Hot-swap | safe to pull with the host running (PSUs, here) |
| AC cycle | pulling the cords so even the BMC loses power |
