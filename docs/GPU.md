# GPUs and HBM

node01 has four GPUs, GPU0-GPU3, on a baseboard next to the CPUs. Each is a
Sandbox SX-40 Accelerator with 96 GB of HBM3 (high bandwidth memory) stacked
right on the GPU package. They're why this box exists: a training job runs on
all four at once.

Read [HOW_IT_WORKS.md](HOW_IT_WORKS.md) first if the BMC/host split isn't
clear yet. This page builds on it.

## How they're wired

```
            CPU0                                   CPU1
             |                                      |
     PCIe Gen5 x16 (each)                   PCIe Gen5 x16 (each)
       |            |                         |            |
     GPU0         GPU1                       GPU2         GPU3
   (1a:00.0)    (3d:00.0)                  (9b:00.0)    (bc:00.0)
       |            |                         |            |
       +=========== GPU fabric: every GPU links to every other ==+
       |            |                         |            |
   i2c-7 0x44   i2c-7 0x45                 i2c-7 0x46   i2c-7 0x47   -> the BMC
```

Three different paths, and each one is good for something different:

| Path | Between | What goes over it | How you see it |
|---|---|---|---|
| PCIe | a CPU and its GPU | data in and out, the driver talking to the GPU | `lspci -vv -s 1a:00.0`, `dmesg`, `sbxgpu -q` |
| GPU fabric | GPU and GPU | the GPUs sharing work during training | `sbxgpu topo` |
| I2C bus 7 | the BMC and each GPU's management controller | temperatures, power, error flags | `ipmitool sdr elist \| grep GPU`, `i2cget -f -y 7 0x44 0x10` |

The I2C path doesn't care about PCIe. If a GPU falls off the PCIe bus, the
host loses it, but the BMC still reads its temperature. That one fact solves
a whole class of tickets.

## Who sees what

| | Host (`sbxgpu`, `dmesg`, `lspci`) | BMC (`ipmitool`, `i2cget`, Redfish) |
|---|---|---|
| Temperature, power | yes | yes, over i2c-7, even if PCIe is down |
| Clocks, thermal slowdown | yes | Redfish `Processors/GPUn`: `Throttled`, `OperatingSpeedMHz` |
| HBM errors as they happen | yes, `dmesg` and `sbxgpu -q` | the SEL gets the first correctable and every uncorrectable |
| Row remapping (pending, failed) | yes, `sbxgpu -q` | status bits in register 0x10, Redfish `Memory/GPUn_HBM/MemoryMetrics` |
| PCIe link speed and width | yes, `lspci -vv` | Redfish `PCIeDevices/GPUn` |
| The training job | yes, `sbxgpu` | no |
| With the host off | nothing | nothing: the GPUs run on main power |

## HBM errors and row remapping

HBM is memory, so it gets bit errors like any memory. The GPU handles them
in steps:

1. **Correctable error (CE).** ECC fixes it on the fly. Nothing stops. A few
   now and then is normal wear.
2. **Uncorrectable error (UE).** ECC can't fix it. The GPU contains it: only
   the job that touched that memory dies, the host keeps running. The GPU
   marks the bad row for remapping and refuses new work until it's reset.
3. **Row remapping.** Each HBM stack has a few spare rows. At the next GPU
   reset, the bad row is retired and a spare takes its place for good. The
   GPU is fine after that.
4. **Remapping failure.** The stack is out of spare rows. The bad row can't
   be retired, so the same error comes back after every reset. Replace the
   GPU. The HBM is part of the package, there's nothing smaller to swap.

What to read in `sbxgpu -q -i N`:

| You see | Means | Do |
|---|---|---|
| Lifetime CEs, a couple of rows remapped (CE), no UE, nothing pending | normal aging | nothing |
| Pending: yes, Remapping failure: no | a row went bad, a spare is waiting | `sbxgpu reset -i N` (no downtime) or a reboot |
| Remapping failure: yes | out of spares | replace the GPU (host off) |

Lifetime counts and remapped rows are stored on the GPU and survive reboots.
The "since last reset" counts start over at every GPU reset or host boot.

## Thermal slowdown

At 88 °C a GPU drops its clock from 1980 to 1155 MHz and its power by about
40% to stay alive. It never crashes from it, it just gets slow. In a job
spread across four GPUs every step waits for the slowest one, so one hot GPU
slows the whole job.

One hot GPU with a healthy coolant loop: that GPU's cold plate
(`GPUn_PLATE`). All of them hot: the loop (flow, pressure, the rear quick
disconnects). Same logic as CPU0 vs CPU1.

## Commands

On the host:

| Command | What |
|---|---|
| `sbxgpu` | One line per GPU: bus, temps, power, clock, HBM errors, remap, state. Then the job |
| `sbxgpu -q -i N` | One GPU in detail |
| `sbxgpu topo` | Fabric links and CPU affinity |
| `sbxgpu reset -i N` | Reset one GPU. Host and other GPUs keep running |
| `dmesg \| grep sbxgpu` | The driver's side of the story, in order |
| `lspci -vv -s 1a:00.0` | GPU0's link: `LnkCap` (what it can do) vs `LnkSta` (what it got) |

On the BMC:

| Command | What |
|---|---|
| `ipmitool sdr elist \| grep GPU` | Temp, HBM temp and power per GPU |
| `ipmitool sel elist` | HBM ECC events, GPU temperature thresholds |
| `i2cget -f -y 7 0x44 0x10` | GPU0's status bits (register map in [COMMANDS.md](COMMANDS.md)) |
| `curl ... /redfish/v1/Systems/1/Processors/GPU0` | Health, clocks, throttling, firmware |
| `curl ... /redfish/v1/Systems/1/Memory/GPU0_HBM/MemoryMetrics` | HBM errors, row remapping |
| `curl ... /redfish/v1/UpdateService/FirmwareInventory/GPU` | GPU firmware (one image for all four) |

At the rack: `lab hw reseat GPU2`, `lab hw replace GPU2`,
`lab hw replace GPU2_PLATE`. None of them are hot-swap.

`lab map GPU2`, `lab map GPU2_PLATE` and `lab map HBM` explain each part, and
`lab guide 10` is the GPU symptom checklist.

## The GPU tickets

| Name | Tier | What it teaches |
|---|---|---|
| `gpu-slow` | medium | one slow GPU slows the job; the loop vs one cold plate |
| `gpu-missing` | medium | host lost it, BMC still sees it: a link problem, not a dead GPU |
| `hbm-remap` | hard | pending row remap: a GPU reset fixes it with no downtime |
| `hbm-remap-fail` | expert | out of spare rows, and telling normal aging from a failing part |
| `gpu-fw-gen4` | expert | every GPU degraded the same way at once is firmware, not hardware |

## Injecting by hand

```
lab fault inject gpu_off_bus GPU2 -p drop_after_s=120
lab fault inject hbm_row_remap GPU3 -p ue_after_s=60
lab fault inject hbm_remap_failure GPU0 -p ue_after_s=60 -p ue_every_s=300
lab fault inject coolant_flow_low GPU1_PLATE
lab fault inject gpu_pcie_gen ALL -p speed_gts=16
```
