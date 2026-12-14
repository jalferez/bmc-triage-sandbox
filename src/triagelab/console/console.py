"""Serial console for the BMC and the host: boot output, login prompt, shell.

Boot output is only played once per boot. Open the console again later and
you just get the login prompt, like hitting Enter on a real serial console.
"""

from __future__ import annotations

import getpass
import os
import select
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from triagelab.console import firmware, transcripts
from triagelab.console.transcripts import BMC_HOSTNAME, HOST_HOSTNAME, Line
from triagelab.core import actions, clock
from triagelab.core.derive import BMC_REBOOT_S, FW_STOP_S
from triagelab.core.models import PowerState
from triagelab.core.runtime import session
from triagelab.core.store import Store

# host login. The BMC login comes from its own user table (admin/admin)
USERNAME = "host"
PASSWORD = "host"

TOOLS = {
    "bmc": [
        "ipmitool",
        "i2cdetect",
        "i2cget",
        "i2cset",
        "i2cdump",
        "journalctl",
        "curl",
        "reboot",
    ],
    "host": [
        "curl",
        "nvme",
        "edac-util",
        "lspci",
        "dmesg",
        "ipmitool",
        "i2cdetect",
        "i2cget",
        "i2cset",
        "i2cdump",
        "reboot",
        "poweroff",
        "shutdown",
        "systemctl",
        "efibootmgr",
        "lsblk",
    ],
}

MOTD = {
    "bmc": """
Sandbox BMC shell. Tools available here:
  ipmitool help                     every ipmitool command (sdr, sel, fru, chassis, lan, ...)
  ipmitool sol activate             jump to the host's serial console
  i2cdetect -l | i2cdetect -y BUS   list buses / scan a bus
  i2cget | i2cset | i2cdump         read, write, dump chip registers (-f for UU chips)
  ipmitool sdr type "Cooling Device"   coolant loop and leak sensors
  journalctl [-b] [-n N] [-u UNIT] [-p err]
  curl -k -u admin:admin https://localhost/redfish/v1/Systems/1   Redfish
  reboot                            reboots the BMC
Full list: docs/COMMANDS.md in the repo.
Type `exit` (or Ctrl+D) to log out and go back to your terminal.
""",
    "host": """
node01 shell. Tools available here:
  lspci [-tv] [-nn] [-k] [-s BDF] [-vv]
  dmesg [-T] [--level=err,warn]
  ipmitool ...        (in-band, talks to the BMC)
  i2cdetect -l | i2cdetect -y 0 | i2cget/i2cdump -y 0 ADDR   (DIMM SPD on the SMBus)
  efibootmgr [-v]      UEFI boot entries (-n XXXX sets BootNext, -o sets BootOrder)
  lsblk               disks and partitions
  nvme list | nvme smart-log /dev/nvme0     NVMe drives and their health
  edac-util [-v]      memory error counts per DIMM (since this boot)
  systemctl reboot --firmware-setup    reboot straight into Setup
  reboot | poweroff | shutdown [-r|-h] now
During POST on this console: F2/Del/s = Setup, F11/b = Boot Manager, F12/n = network boot.
Type `exit` (or Ctrl+D) to log out and go back to your terminal.
""",
}


def _fast() -> bool:
    return bool(os.environ.get("TRIAGELAB_FAST"))


def _data_dir(store: Store) -> Path:
    return store.path.parent


# escape sequences terminals send for the POST hotkeys
_KEYS = {
    "\x1bOQ": "setup",  # F2
    "\x1b[12~": "setup",  # F2 (some terminals)
    "\x1b[3~": "setup",  # Delete
    "\x1b": "setup",  # Esc
    "\x7f": "setup",  # Mac "delete" (sends backspace)
    "\x1b[23~": "bootmgr",  # F11
    "\x1b[24~": "pxe",  # F12
    # F11 is fullscreen in Windows Terminal and Show Desktop on a Mac,
    # so plain keys do the same thing on any keyboard
    "s": "setup",
    "S": "setup",
    "b": "bootmgr",
    "B": "bootmgr",
    "n": "pxe",
    "N": "pxe",
}


class KeyWatch:
    """Reads POST hotkeys without waiting for Enter. Does nothing when stdin isn't a terminal."""

    def __init__(self) -> None:
        self.on = sys.stdin.isatty() and not _fast()
        self._saved = None

    def __enter__(self) -> KeyWatch:
        if self.on:
            import termios
            import tty

            fd = sys.stdin.fileno()
            self._saved = termios.tcgetattr(fd)
            tty.setcbreak(fd)
        return self

    def __exit__(self, *exc) -> None:
        if self._saved is not None:
            import termios

            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, self._saved)
            self._saved = None

    def wait(self, seconds: float) -> str | None:
        if not self.on:
            if not _fast():
                time.sleep(seconds)
            return None
        ready, _, _ = select.select([sys.stdin], [], [], max(0.0, seconds))
        if not ready:
            return None
        data = os.read(sys.stdin.fileno(), 16).decode(errors="ignore")
        return _KEYS.get(data) or (_KEYS.get(data[:1]) if data == "\x1b" else None)


def _play(
    lines: list[Line],
    start: datetime,
    skip_past: bool,
    keys: KeyWatch | None = None,
    key_until: float = 0.0,
    skip_lines: int | None = None,
) -> tuple[str | None, int]:
    """Print lines at their time offsets.

    Returns (hotkey or None, how many lines are done). With skip_past, lines
    that were already due when we got here are skipped (they were shown
    before). skip_lines instead skips exactly that many, for picking up a
    replay right where it stopped.
    """
    opened = clock.now()
    for i, (off, text) in enumerate(lines):
        when = start + timedelta(seconds=off)
        if skip_lines is not None:
            if i < skip_lines:
                continue
        elif skip_past and when <= opened:
            continue
        now = clock.now()
        if when <= now:
            if not _fast():
                time.sleep(0.012)
        elif keys is not None and off <= key_until:
            key = keys.wait((when - now).total_seconds())
            if key:
                return key, i
        elif not _fast():
            time.sleep((when - now).total_seconds())
        print(text, flush=True)
    return None, len(lines)


def _check_password(store: Store, kind: str, user: str, pw: str) -> bool:
    if kind == "host":
        return user == USERNAME and pw == PASSWORD
    # the BMC console uses the BMC's own user table (ipmitool user ...)
    with session(store) as s:
        return any(
            u.enabled
            and u.name == user
            and u.password == pw
            and u.privilege in ("ADMINISTRATOR", "OPERATOR")
            for u in s.node.manager.users
        )


def _login(store: Store, kind: str, hostname: str) -> bool:
    for _ in range(3):
        try:
            user = input(f"{hostname} login: ").strip()
            pw = getpass.getpass("Password: ")
        except EOFError:
            return False
        if _check_password(store, kind, user, pw):
            return True
        print("\nLogin incorrect")
    return False


# Real tools on your own machine that would show your real hardware or logs.
# Inside a console that doesn't have them, they're "command not found".
_HIDE = {
    "lspci", "setpci", "lsusb", "lshw", "lscpu", "lsmem", "lsblk", "dmidecode", "biosdecode",
    "hwinfo", "inxi", "dmesg", "journalctl", "systemctl", "efibootmgr", "mokutil", "nvme",
    "smartctl", "edac-util", "ras-mc-ctl", "mcelog", "sensors", "ipmitool", "ipmi-sensors",
    "ipmi-sel", "i2cdetect", "i2cget", "i2cset", "i2cdump", "i2ctransfer", "fwupdmgr",
    "curl", "wget", "reboot", "poweroff", "shutdown", "halt",
}  # fmt: skip


def _write_shims(store: Store, kind: str) -> Path:
    shim_dir = _data_dir(store) / "shims" / kind
    shim_dir.mkdir(parents=True, exist_ok=True)
    for old in shim_dir.iterdir():
        old.unlink()
    for tool in TOOLS[kind]:
        p = shim_dir / tool
        p.write_text(
            "#!/usr/bin/env bash\n"
            f'"{sys.executable}" -m triagelab.tools {kind} {tool} "$@"\n'
            "rc=$?\n"
            # 75 = the machine went down under us, so close this shell like ssh would
            'if [ "$rc" -eq 75 ]; then kill -HUP "$PPID" 2>/dev/null; fi\n'
            'exit "$rc"\n'
        )
        p.chmod(0o755)
    for tool in sorted(_HIDE - set(TOOLS[kind])):
        p = shim_dir / tool
        msg = f"-bash: {tool}: command not found"
        p.write_text(f'#!/usr/bin/env bash\necho "{msg}" >&2\nexit 127\n')
        p.chmod(0o755)
    return shim_dir


def run_shell(store: Store, kind: str) -> int:
    hostname = BMC_HOSTNAME if kind == "bmc" else HOST_HOSTNAME
    shim_dir = _write_shims(store, kind)
    home = _data_dir(store) / "home" / kind
    home.mkdir(parents=True, exist_ok=True)
    rc = _data_dir(store) / f"{kind}.bashrc"
    # BMC shells log you in as root, the host as the "host" user
    prompt = f"root@{hostname}:\\w# " if kind == "bmc" else f"{USERNAME}@{hostname}:\\w$ "
    rc.write_text(
        f'export PATH="{shim_dir}:$PATH"\n'
        f'export HOME="{home}"\n'
        f'export TRIAGELAB_DB="{store.path}"\n'
        f"export TRIAGELAB_CONTEXT={kind}\n"
        f'export HISTFILE="{home}/.bash_history"\n'
        f"PS1='{prompt}'\n"
        'cd "$HOME"\n'
    )
    print(f"Last login: {clock.now():%a %b %d %H:%M:%S %Y} on ttyS{'4' if kind == 'bmc' else '0'}")
    print(MOTD[kind])
    # macOS ships bash 3.2, which nags about zsh on every interactive start
    env = dict(os.environ, TRIAGELAB_DB=str(store.path), BASH_SILENCE_DEPRECATION_WARNING="1")
    code = subprocess.call(["bash", "--rcfile", str(rc), "-i"], env=env)
    if code == 128 + 1:  # SIGHUP: the machine went down and dropped us
        return 0
    print("logout")
    return code


def open_console(store: Store, kind: str, via_sol: bool = False) -> int:
    """Attach to a console. Returns when the user logs out or hits Ctrl+C."""
    try:
        return _open(store, kind, via_sol)
    except KeyboardInterrupt:
        print("\n[lab] console disconnected")
        return 0


def _open(store: Store, kind: str, via_sol: bool) -> int:
    if kind == "host":
        return _open_host(store)
    with session(store, "lab", "lab console bmc") as s:
        node = s.node
        booted = node.manager.booted_at or s.now
        start = booted - timedelta(seconds=BMC_REBOOT_S)
        lines = transcripts.bmc_boot_lines(node)
        seen = node.sim.console_seen.get(kind) == start
        node.sim.console_seen[kind] = start
    _play(lines, start, skip_past=seen)
    if not os.environ.get("TRIAGELAB_AUTOLOGIN") and not _login(store, kind, BMC_HOSTNAME):
        return 1
    return run_shell(store, kind)


def _hotkey(store: Store, key: str, start: datetime) -> None:
    with session(store, "lab", f"POST hotkey {key}") as s:
        sysm = s.node.system
        if sysm.power_on_at != start or (s.now - start).total_seconds() >= FW_STOP_S:
            return  # too late, the boot manager already moved on
        if key == "pxe":
            fw = sysm.firmware
            pxe = [o.num for o in fw.boot_options if o.kind == "pxe"]
            actions.fw_boot(s.tx, s.node, s.now, pxe + [n for n in fw.boot_order if n not in pxe])
        else:
            actions.fw_enter(s.node, s.now, key)
    label = {"setup": "Setup", "bootmgr": "Boot Manager", "pxe": "Network Boot"}[key]
    print(f"\n[{label} selected]", flush=True)


def _open_host(store: Store) -> int:
    resume: int | None = None
    with KeyWatch() as keys:
        while True:
            with session(store, "lab", "lab console host") as s:
                node = s.node
                sysm = node.system
                if sysm.power_state is not PowerState.ON or sysm.power_on_at is None:
                    print("[lab] the host is powered off, nothing on its console.")
                    print("[lab] power it on with `ipmitool chassis power on` or `lab power on`.")
                    return 0
                start = sysm.power_on_at
                lines, end = transcripts.host_boot_lines(node)
                seen = node.sim.console_seen.get("host") == start
                node.sim.console_seen["host"] = start
                can_key = sysm.fw_stop is None and (s.now - start).total_seconds() < FW_STOP_S

            key, done = _play(
                lines,
                start,
                skip_past=seen,
                keys=keys if can_key else None,
                key_until=FW_STOP_S,
                skip_lines=resume,
            )
            resume = None
            if key:
                _hotkey(store, key, start)
                resume = done  # the POST lines before the key press come out the same
                continue

            if end == "stalled":
                print("\n[lab] no more output from the host. Ctrl+C to disconnect.", flush=True)
                while not _fast():
                    time.sleep(1)
                return 0
            if end == "login":
                keys.__exit__()
                if not os.environ.get("TRIAGELAB_AUTOLOGIN") and not _login(
                    store, "host", HOST_HOSTNAME
                ):
                    return 1
                return run_shell(store, "host")

            keys.__exit__()  # menus read whole lines
            result = firmware.run(store, end)
            if result == "detach":
                print("\n[lab] console disconnected, the host stays where it is")
                return 0
            if result == "off":
                print("[lab] host powered off")
                return 0
            if result == "gone":
                print("\n[lab] the host was reset or powered off from somewhere else")
            # os / reset / gone: go round again and play what comes next
            keys.__enter__()
