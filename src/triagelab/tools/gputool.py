"""sbxgpu: the GPU driver's command line tool, host side.

It only knows what the driver knows. A GPU that fell off the bus is just
"lost" here, even though the BMC can still read its temperature over i2c-7.
"""

from __future__ import annotations

from triagelab.core import actions, firmware
from triagelab.core.derive import GPU_CLOCK_MHZ, GPU_SLOWDOWN_C, GpuView, View
from triagelab.core.models import Gpu
from triagelab.tools.common import Env, Usage

DRIVER = "2.4.1"
JOB = "48211 (train.py)"

HELP = """\
usage: sbxgpu [command] [options]

  sbxgpu                   every GPU on one line each (same as sbxgpu list)
  sbxgpu -q [-i N]         everything about one GPU (or all of them)
  sbxgpu topo              how the GPUs connect to each other and to the CPUs
  sbxgpu reset -i N        reset one GPU (the host and the other GPUs keep running)
"""


def _state(gv: GpuView) -> str:
    if gv.lost:
        return "LOST"
    if gv.remap_failed and gv.needs_reset:
        return "RESET NEEDED, REMAP FAILED"
    if gv.needs_reset:
        return "RESET NEEDED"
    if gv.slowdown:
        return "busy, SLOWDOWN"
    return "busy" if gv.busy else "idle"


def _remap(gv: GpuView) -> str:
    if gv.remap_failed:
        return "FAILED"
    return "pending" if gv.remap_pending else "-"


def _val(view: View, sid: str) -> float | None:
    r = view.readings.get(sid)
    return r.value if r is not None else None


def _link(view: View, g: Gpu) -> tuple[str, str]:
    dev = next(d for d in view.node.pcie.devices if d.slot == g.slot and d.kind == "endpoint")
    ln = dev.link
    if ln is None:
        return "", ""
    return (
        f"{ln.sta_speed_gts:g} GT/s x{ln.sta_width}",
        f"{ln.cap_speed_gts:g} GT/s x{ln.cap_width}",
    )


def _job(view: View) -> str:
    gpus = view.node.system.gpus
    bad = [g.id for g in gpus if not view.gpus[g.id].busy]
    idx = ",".join(g.id[-1] for g in gpus)
    if not bad:
        return f"Job {JOB} on GPUs {idx}: running"
    why = []
    for gid in bad:
        gv = view.gpus[gid]
        if gv.lost:
            why.append(f"{gid} was lost")
        elif gv.needs_reset:
            why.append(f"{gid} hit an uncorrectable memory error")
    reason = "; ".join(why) or "a GPU isn't available"
    return f"Job {JOB} on GPUs {idx}: stopped ({reason})"


def _list(view: View) -> None:
    fw = firmware.installed(view.node, "GPU")
    print(f"sbxgpu {DRIVER}   driver {DRIVER}   firmware {fw}")
    print()
    print(
        f"{'GPU':>3}  {'Bus':<9} {'Temp':>5} {'HBM':>5}  {'Power':>11}  {'Clock':>9}  "
        f"{'HBM ECC CE/UE':>13}  {'Remap':<8} State"
    )
    for g in view.node.system.gpus:
        gv = view.gpus[g.id]
        n = g.id[-1]
        bus = gv.bdf[5:]
        if gv.lost:
            print(
                f"{n:>3}  {bus:<9} {'--':>5} {'--':>5}  {'--':>11}  {'--':>9}  {'--':>13}  "
                f"{'--':<8} LOST (not responding on PCIe)"
            )
            continue
        t, h, p = (_val(view, x) for x in (g.temp_sensor, g.hbm_sensor, g.power_sensor))
        temp = f"{t:.0f}C" if t is not None else "--"
        hbm = f"{h:.0f}C" if h is not None else "--"
        power = f"{p:.0f}/{g.power_cap_w} W" if p is not None else "--"
        clock = f"{gv.clock_mhz} MHz" if gv.clock_mhz else "idle"
        ecc = f"{gv.ce}/{gv.ue}"
        print(
            f"{n:>3}  {bus:<9} {temp:>5} {hbm:>5}  {power:>11}  {clock:>9}  {ecc:>13}  "
            f"{_remap(gv):<8} {_state(gv)}"
        )
    print()
    print(_job(view))


def _yn(b: bool) -> str:
    return "yes" if b else "no"


def _query(view: View, g: Gpu) -> list[str]:
    gv = view.gpus[g.id]
    head = f"GPU {g.id[-1]}: {g.model}"
    if gv.lost:
        return [
            head,
            f"    Bus                    : {gv.bdf}",
            "    State                  : LOST",
            "    The driver can't reach this GPU over PCIe (reads return 0xffffffff).",
            "    Nothing below this line can be read until it's back on the bus.",
        ]
    t, h, p = (_val(view, x) for x in (g.temp_sensor, g.hbm_sensor, g.power_sensor))
    cur, cap = _link(view, g)
    na = "n/a"
    return [
        head,
        f"    Serial                 : {g.serial}",
        f"    Bus                    : {gv.bdf}",
        f"    Connected to           : {g.cpu}",
        f"    Firmware               : {firmware.installed(view.node, 'GPU')}",
        "    PCIe link",
        f"        Current            : {cur}",
        f"        Max                : {cap}",
        "    Temperature",
        f"        GPU                : {f'{t:.0f} C' if t is not None else na}"
        f"   (slowdown at {GPU_SLOWDOWN_C:.0f} C)",
        f"        HBM                : {f'{h:.0f} C' if h is not None else na}",
        f"    Power                  : {f'{p:.0f} W' if p is not None else na}"
        f"  (cap {g.power_cap_w} W)",
        f"    Clock                  : {gv.clock_mhz} MHz (max {GPU_CLOCK_MHZ} MHz)",
        f"    Thermal slowdown       : {'ACTIVE' if gv.slowdown else 'no'}",
        f"    HBM                    : {g.hbm_gb} GB, {g.hbm_stacks} stacks",
        "    ECC errors",
        f"        Since last reset   : {gv.ce} correctable, {gv.ue} uncorrectable",
        f"        Lifetime           : {gv.ce_agg} correctable, {gv.ue_agg} uncorrectable",
        "    Row remapping",
        f"        Rows remapped (CE) : {g.remapped_ce}",
        f"        Rows remapped (UE) : {g.remapped_ue}",
        f"        Pending            : {_yn(gv.remap_pending)}",
        f"        Remapping failure  : {_yn(gv.remap_failed)}",
        f"    State                  : {_state(gv)}",
    ]


def _topo(view: View) -> None:
    gpus = view.node.system.gpus
    names = [g.id for g in gpus]
    print("        " + "".join(f"{n:<7}" for n in names) + "CPU")
    for g in gpus:
        row = []
        for other in gpus:
            if other.id == g.id:
                row.append("X")
            elif view.gpus[g.id].lost or view.gpus[other.id].lost:
                row.append("--")
            else:
                row.append("GX4")
        print(f"{g.id:<8}" + "".join(f"{c:<7}" for c in row) + g.cpu)
    print()
    print("GX4 = 4 direct links over the GPU fabric on the baseboard. GPU-to-GPU traffic")
    print("goes over the fabric, not PCIe. PCIe is how each GPU talks to its CPU.")
    print("-- = the driver can't see that GPU.")


def _gpu_arg(view: View, args: list[str]) -> Gpu | None:
    if "-i" not in args:
        return None
    i = args.index("-i")
    if i + 1 >= len(args):
        raise Usage("sbxgpu: -i needs a GPU number")
    want = args[i + 1].upper().removeprefix("GPU")
    g = next((x for x in view.node.system.gpus if x.id[-1] == want), None)
    if g is None:
        raise Usage(f"sbxgpu: no GPU {args[i + 1]}, there are {len(view.node.system.gpus)}")
    return g


def sbxgpu(env: Env, args: list[str]) -> int:
    if args and args[0] in ("-h", "--help", "help"):
        print(HELP, end="")
        return 0
    with env.session() as s:
        view = s.view
        if not view.host_up:
            raise Usage("sbxgpu: the GPU driver isn't loaded (the host OS isn't running)")
        cmd = args[0] if args and not args[0].startswith("-") else "list"
        if cmd == "reset":
            g = _gpu_arg(view, args)
            if g is None:
                raise Usage("sbxgpu: say which GPU: sbxgpu reset -i N")
            print(f"Resetting {g.id} ({view.gpus[g.id].bdf})...")
            r = actions.gpu_reset(s.tx, s.node, s.now, g.id)
            print(r.message)
            return 0
        if cmd == "topo":
            _topo(view)
            return 0
        if "-q" in args:
            one = _gpu_arg(view, args)
            chosen = [one] if one else view.node.system.gpus
            blocks = ["\n".join(_query(view, g)) for g in chosen]
            print("\n\n".join(blocks))
            return 0
        if cmd != "list":
            raise Usage(f"sbxgpu: unknown command {cmd!r}\n{HELP}")
        _list(view)
    return 0
