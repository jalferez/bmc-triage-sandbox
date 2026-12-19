"""Firmware screens on the host console: Setup, the Boot Manager and the
glue that moves between them and the UEFI shell.

Menus are numbered instead of arrow-key driven so they work in any terminal
(and can be scripted). Setup keeps your edits in a pending copy until you pick
one of the Save options, same as a real BIOS.
"""

from __future__ import annotations

from collections.abc import Callable

from triagelab.console.transcripts import attempt_lines
from triagelab.console.uefishell import Shell
from triagelab.core import actions, clock
from triagelab.core.actions import ResetType
from triagelab.core.models import Firmware, PowerState
from triagelab.core.runtime import Session, session
from triagelab.core.store import Store

WIDTH = 68
DONE = ("os", "reset", "off", "gone", "detach")


def _box(title: str, right: str = "") -> list[str]:
    inner = WIDTH - 4
    head = f"{title}{right.rjust(inner - len(title))}"
    return ["+" + "-" * (WIDTH - 2) + "+", f"| {head} |", "+" + "-" * (WIDTH - 2) + "+"]


def _onoff(v: bool) -> str:
    return "Enabled" if v else "Disabled"


class Screens:
    def __init__(
        self,
        store: Store,
        out: Callable[[str], None] = print,
        inp: Callable[[str], str] | None = None,
    ) -> None:
        self.store = store
        self.out = out
        self.inp = inp or (lambda prompt: input(prompt))
        with session(store) as s:
            self.power_on_at = s.node.system.power_on_at
            self.pending = s.node.system.firmware.model_copy(deep=True)
            self.leak_response = s.node.chassis.cooling.leak_response
            self.saved_leak = self.leak_response

    # helpers

    def ask(self, prompt: str) -> str:
        try:
            return self.inp(prompt).strip()
        except EOFError:
            raise _Detach() from None

    def _gone(self, s: Session) -> bool:
        sysm = s.node.system
        return sysm.power_state is not PowerState.ON or sysm.power_on_at != self.power_on_at

    def dirty(self, s: Session) -> bool:
        saved = s.node.system.firmware
        return (
            self.pending.model_dump(exclude={"esp_files"})
            != saved.model_dump(exclude={"esp_files"})
            or self.leak_response != s.node.chassis.cooling.leak_response
        )

    def commit(self, s: Session) -> None:
        fw = self.pending.model_copy(deep=True)
        fw.esp_files = s.node.system.firmware.esp_files  # the shell may have written files
        s.node.system.firmware = fw
        s.node.chassis.cooling.leak_response = self.leak_response

    def boot(self, order: list[int]) -> str | None:
        """Try to boot; returns the next screen, or None to stay where we are."""
        with session(self.store, "host-fw", f"boot {order}") as s:
            if self._gone(s):
                return "gone"
            stop, tried = actions.fw_boot(s.tx, s.node, s.now, order)
            for num in tried:
                for line in attempt_lines(s.node, num):
                    self.out(line)
        if stop is None:
            return "os"
        if stop == "shell":
            return "shell"
        self.out("")
        self.out("No bootable option was found in that list.")
        return None

    # main loop

    def _note(self, what: str) -> None:
        with self.store.transaction() as tx:
            tx.audit(clock.now(), "host-fw", what)

    def run(self, where: str) -> str:
        try:
            while where not in DONE:
                if where == "noboot":
                    self.ask("")
                    where = "setup"
                elif where == "setup":
                    self._note("setup: opened")
                    where = self.setup()
                elif where == "bootmgr":
                    self._note("boot manager: opened")
                    where = self.boot_manager()
                elif where == "shell":
                    where = Shell(self.store, self.out, self.inp).run()
                else:
                    where = "setup"
            return where
        except _Detach:
            return "detach"

    # Boot Manager

    def boot_manager(self) -> str:
        while True:
            with session(self.store) as s:
                if self._gone(s):
                    return "gone"
                fw = s.node.system.firmware
                opts = [fw.option(n) for n in fw.boot_order]
                opts = [o for o in opts if o is not None and o.active]
                extra = [o for o in fw.boot_options if o.active and o.num not in fw.boot_order]
                opts += extra
            self.out("")
            for line in _box("Boot Manager", "boot once"):
                self.out(line)
            for i, o in enumerate(opts, 1):
                self.out(f"   {i}) {o.desc:<44} Boot{o.num:04X}")
            self.out("")
            self.out("   S) Enter Setup")
            self.out("   Enter) continue with the normal boot order")
            choice = self.ask("Select: ").lower()
            if choice == "s":
                return "setup"
            if choice == "":
                nxt = self.boot(list(fw.boot_order))
            elif choice.isdigit() and 1 <= int(choice) <= len(opts):
                nxt = self.boot([opts[int(choice) - 1].num])
            else:
                continue
            if nxt:
                return nxt

    # Setup

    def setup(self) -> str:
        while True:
            with session(self.store) as s:
                if self._gone(s):
                    return "gone"
                bios = s.node.system.bios_version
                changed = self.dirty(s)
            self.out("")
            for line in _box("SBX Setup Utility", bios):
                self.out(line)
            self.out("   1) Main          system summary, date and time")
            self.out("   2) Advanced      processor, memory, PCIe, network boot")
            self.out("   3) Server Mgmt   BMC, coolant loop, leak sensors")
            self.out("   4) Boot          boot order, BootNext, timeout")
            self.out("   5) Security      Secure Boot")
            self.out("   6) Save & Exit   save, discard, boot override, UEFI shell")
            if changed:
                self.out("")
                self.out("   * you have unsaved changes")
            choice = self.ask("Select [1-6]: ")
            nxt = {
                "1": self.page_main,
                "2": self.page_advanced,
                "3": self.page_server,
                "4": self.page_boot,
                "5": self.page_security,
                "6": self.page_exit,
            }.get(choice)
            if nxt is None:
                continue
            result = nxt()
            if result:
                return result

    def page_main(self) -> None:
        with session(self.store) as s:
            n = s.view.node
            sysm = n.system
            good = sum(d.size_gb for d in sysm.memory if d.status.value == "OK")
            lines = [
                f"   BIOS version       {sysm.bios_version}",
                "   Build date         03/03/2025",
                f"   System             {sysm.model}",
                f"   Serial number      {sysm.serial}",
                "",
            ]
            for c in sysm.cpus:
                lines.append(f"   {c.id:<18} {c.model}")
            lines += [
                f"   Memory             {good} GB usable "
                f"(LPDDR5X, {len(sysm.memory)} packages, soldered)",
                f"   BMC                firmware {n.manager.firmware_version}, "
                f"IP {n.manager.ip_address}",
                f"   System date/time   {s.now:%m/%d/%Y %H:%M:%S} UTC (kept by the BMC)",
            ]
        self.out("")
        for line in _box("Main"):
            self.out(line)
        for line in lines:
            self.out(line)
        self.ask("Enter to go back: ")

    def page_advanced(self) -> None:
        while True:
            p = self.pending
            self.out("")
            for line in _box("Advanced"):
                self.out(line)
            self.out(f"   1) Hyper-Threading        [{_onoff(p.hyperthreading)}]")
            self.out(f"   2) Virtualization         [{_onoff(p.virtualization)}]")
            self.out(f"   3) Power profile          [{p.power_profile.title()}]")
            self.out(f"   4) SR-IOV                 [{_onoff(p.sriov)}]")
            self.out(f"   5) Network boot (PXE)     [{_onoff(p.pxe_enabled)}]")
            self.out("   6) Memory configuration   (view)")
            self.out("   7) PCIe slots             (view)")
            self.out("   0) Back")
            c = self.ask("Select: ")
            if c in ("0", ""):
                return
            if c == "1":
                p.hyperthreading = not p.hyperthreading
            elif c == "2":
                p.virtualization = not p.virtualization
            elif c == "3":
                profiles = ["performance", "balanced", "efficiency"]
                p.power_profile = profiles[(profiles.index(p.power_profile) + 1) % 3]
            elif c == "4":
                p.sriov = not p.sriov
            elif c == "5":
                p.pxe_enabled = not p.pxe_enabled
            elif c == "6":
                self.view_memory()
            elif c == "7":
                self.view_pcie()

    def view_memory(self) -> None:
        with session(self.store) as s:
            mem = s.view.node.system.memory
        self.out("")
        self.out("   Location   Size   Speed      Status")
        for d in mem:
            st = "OK" if d.status.value == "OK" else "Disabled (training failed)"
            self.out(f"   {d.loc:<10} {d.size_gb:>3}GB  {d.speed_mts} MT/s  {st}")
        self.ask("Enter to go back: ")

    def view_pcie(self) -> None:
        with session(self.store) as s:
            devs = [
                d for d in s.view.node.pcie.devices if d.slot and d.link and d.bdf.endswith(".0")
            ]
        self.out("")
        self.out("   Slot    Device                               Capable     Current")
        for d in devs:
            ln = d.link
            assert ln is not None
            cap = f"{ln.cap_speed_gts:g}GT x{ln.cap_width}"
            cur = f"{ln.sta_speed_gts:g}GT x{ln.sta_width}"
            mark = "  <--" if cap != cur else ""
            self.out(f"   {d.slot:<7} {d.name.removeprefix('Sandbox '):<36} {cap:<11} {cur}{mark}")
        self.ask("Enter to go back: ")

    def page_server(self) -> None:
        while True:
            with session(self.store) as s:
                v = s.view
                m = v.node.manager
                rd = {
                    k: v.reading(k)
                    for k in (
                        "coolant_flow",
                        "coolant_in_temp",
                        "coolant_out_temp",
                        "coolant_p_in",
                        "coolant_p_out",
                    )
                }
                leaks = dict(v.leaks)
            self.out("")
            for line in _box("Server Management"):
                self.out(line)
            self.out(f"   BMC firmware        {m.firmware_version}")
            self.out(f"   BMC IP              {m.ip_address} ({m.ip_source})")
            self.out("")
            self.out("   Coolant loop (read from the BMC)")

            def val(r, fmt: str) -> str:
                return "no reading" if r.value is None else fmt.format(r.value)

            self.out(f"     Flow              {val(rd['coolant_flow'], '{:.2f} L/min')}")
            self.out(
                f"     Temp in / out     {val(rd['coolant_in_temp'], '{:.0f} C')} / "
                f"{val(rd['coolant_out_temp'], '{:.0f} C')}"
            )
            self.out(
                f"     Pressure in / out {val(rd['coolant_p_in'], '{:.0f} kPa')} / "
                f"{val(rd['coolant_p_out'], '{:.0f} kPa')}"
            )
            self.out("   Leak sensors")
            for name, st in leaks.items():
                self.out(f"     {name:<18}  {st.upper()}")
            self.out("")
            resp = "Power off host" if self.leak_response == "power-off" else "Log only"
            self.out(f"   1) Leak response     [{resp}]")
            self.out("   0) Back")
            c = self.ask("Select: ")
            if c in ("0", ""):
                return
            if c == "1":
                self.leak_response = (
                    "log-only" if self.leak_response == "power-off" else "power-off"
                )

    def page_boot(self) -> None:
        while True:
            p = self.pending
            self.out("")
            for line in _box("Boot"):
                self.out(line)
            self.out("   Boot mode              UEFI")
            self.out(f"   Timeout                {p.timeout_s} s")
            nxt = f"Boot{p.boot_next:04X}" if p.boot_next is not None else "not set"
            self.out(f"   BootNext (one time)    {nxt}")
            self.out("   Boot order:")
            for i, num in enumerate(p.boot_order, 1):
                o = p.option(num)
                if o is None:
                    continue
                flag = "" if o.active else "  (disabled)"
                skip = "  (PXE off)" if o.kind == "pxe" and not p.pxe_enabled else ""
                self.out(f"     {i}. Boot{o.num:04X}  {o.desc}{flag}{skip}")
            self.out("")
            self.out("   1) Move an option up      2) Move an option down")
            self.out("   3) Enable/disable option  4) Set timeout")
            self.out("   5) Set BootNext           6) Clear BootNext")
            self.out("   0) Back")
            c = self.ask("Select: ")
            if c in ("0", ""):
                return
            if c in ("1", "2", "3", "5"):
                pos = self.ask(f"Position in the list [1-{len(p.boot_order)}]: ")
                if not pos.isdigit() or not 1 <= int(pos) <= len(p.boot_order):
                    continue
                i = int(pos) - 1
                order = list(p.boot_order)
                if c == "1" and i > 0:
                    order[i - 1], order[i] = order[i], order[i - 1]
                elif c == "2" and i < len(order) - 1:
                    order[i + 1], order[i] = order[i], order[i + 1]
                elif c == "3":
                    o = p.option(order[i])
                    if o:
                        o.active = not o.active
                elif c == "5":
                    p.boot_next = order[i]
                p.boot_order = order
            elif c == "4":
                t = self.ask("Timeout in seconds [0-30]: ")
                if t.isdigit() and 0 <= int(t) <= 30:
                    p.timeout_s = int(t)
            elif c == "6":
                p.boot_next = None

    def page_security(self) -> None:
        while True:
            p = self.pending
            self.out("")
            for line in _box("Security"):
                self.out(line)
            self.out(f"   1) Secure Boot          [{_onoff(p.secure_boot)}]")
            self.out("      Secure Boot mode      Standard")
            self.out("      Keys installed        PK, KEK, db, dbx")
            self.out("")
            self.out("   With Secure Boot on, only signed EFI programs start. The OS loader")
            self.out("   is signed, the diagnostics on the USB stick are not.")
            self.out("   0) Back")
            c = self.ask("Select: ")
            if c in ("0", ""):
                return
            if c == "1":
                p.secure_boot = not p.secure_boot

    def page_exit(self) -> str | None:
        while True:
            self.out("")
            for line in _box("Save & Exit"):
                self.out(line)
            self.out("   1) Save changes and reset")
            self.out("   2) Save changes and exit (continue booting)")
            self.out("   3) Discard changes and exit")
            self.out("   4) Discard changes")
            self.out("   5) Load setup defaults")
            self.out("   6) Boot override (boot one option now)")
            self.out("   7) Launch UEFI shell")
            self.out("   0) Back")
            c = self.ask("Select: ")
            if c in ("0", ""):
                return None
            if c == "1":
                with session(self.store, "host-fw", "setup: save and reset") as s:
                    if self._gone(s):
                        return "gone"
                    self.commit(s)
                    actions.reset_system(s.tx, s.node, s.now, ResetType.FORCE_RESTART)
                self.out("Saving changes and resetting ...")
                return "reset"
            if c == "2":
                with session(self.store, "host-fw", "setup: save and exit") as s:
                    if self._gone(s):
                        return "gone"
                    self.commit(s)
                    order = list(s.node.system.firmware.boot_order)
                r = self.boot(order)
                if r:
                    return r
            elif c == "3":
                with session(self.store) as s:
                    self.pending = s.node.system.firmware.model_copy(deep=True)
                    self.leak_response = s.node.chassis.cooling.leak_response
                    order = list(self.pending.boot_order)
                r = self.boot(order)
                if r:
                    return r
            elif c == "4":
                with session(self.store) as s:
                    self.pending = s.node.system.firmware.model_copy(deep=True)
                    self.leak_response = s.node.chassis.cooling.leak_response
                self.out("Changes discarded.")
            elif c == "5":
                files = self.pending.esp_files
                self.pending = Firmware(esp_files=files)
                self.leak_response = "power-off"
                self.out("Defaults loaded (not saved yet).")
            elif c == "6":
                opts = [o for o in self.pending.boot_options if o.active]
                for i, o in enumerate(opts, 1):
                    self.out(f"   {i}) {o.desc}")
                pick = self.ask("Boot which one: ")
                if pick.isdigit() and 1 <= int(pick) <= len(opts):
                    r = self.boot([opts[int(pick) - 1].num])
                    if r:
                        return r
            elif c == "7":
                return "shell"


class _Detach(Exception):
    pass


def run(
    store: Store,
    where: str,
    out: Callable[[str], None] = print,
    inp: Callable[[str], str] | None = None,
) -> str:
    """Drive the firmware screens. Returns os | reset | off | gone | detach."""
    return Screens(store, out, inp).run(where)
