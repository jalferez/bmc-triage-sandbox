"""Serial console for the BMC and the host: boot output, login prompt, shell.

Boot output is only played once per boot. Open the console again later and
you just get the login prompt, like hitting Enter on a real serial console.
"""

from __future__ import annotations

import getpass
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from triagelab.console import transcripts
from triagelab.console.transcripts import BMC_HOSTNAME, HOST_HOSTNAME, Line
from triagelab.core import clock
from triagelab.core.derive import BMC_REBOOT_S
from triagelab.core.models import PowerState
from triagelab.core.runtime import session
from triagelab.core.store import Store

USERNAME = "admin"
PASSWORD = "sandbox"

TOOLS = {
    "bmc": ["ipmitool", "i2cdetect", "i2cget", "i2cset", "i2cdump", "journalctl", "reboot"],
    "host": [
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
    ],
}

MOTD = {
    "bmc": """
Sandbox BMC shell. Tools available here:
  ipmitool help                     every ipmitool command (sdr, sel, fru, chassis, lan, ...)
  ipmitool sol activate             jump to the host's serial console
  i2cdetect -l | i2cdetect -y BUS   list buses / scan a bus
  i2cget | i2cset | i2cdump         read, write, dump chip registers (-f for UU chips)
  journalctl [-b] [-n N] [-u UNIT] [-p err]
  reboot                            reboots the BMC
Full list: docs/COMMANDS.md in the repo.
Type `exit` to log out.
""",
    "host": """
node01 shell. Tools available here:
  lspci [-tv] [-nn] [-k] [-s BDF] [-vv]
  dmesg [-T] [--level=err,warn]
  ipmitool ...        (in-band, talks to the BMC)
  i2cdetect -l | i2cdetect -y 0 | i2cget/i2cdump -y 0 ADDR   (DIMM SPD on the SMBus)
  reboot | poweroff | shutdown [-r|-h] now
Type `exit` to log out.
""",
}


def _fast() -> bool:
    return bool(os.environ.get("TRIAGELAB_FAST"))


def _data_dir(store: Store) -> Path:
    return store.path.parent


def _play(lines: list[Line], start: datetime, skip_past: bool) -> None:
    for off, text in lines:
        when = start + timedelta(seconds=off)
        now = clock.now()
        if when <= now:
            if skip_past:
                continue
            if not _fast():
                time.sleep(0.012)
        elif not _fast():
            time.sleep((when - now).total_seconds())
        print(text, flush=True)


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
    return shim_dir


def run_shell(store: Store, kind: str) -> int:
    hostname = BMC_HOSTNAME if kind == "bmc" else HOST_HOSTNAME
    shim_dir = _write_shims(store, kind)
    home = _data_dir(store) / "home" / kind
    home.mkdir(parents=True, exist_ok=True)
    rc = _data_dir(store) / f"{kind}.bashrc"
    rc.write_text(
        f'export PATH="{shim_dir}:$PATH"\n'
        f'export HOME="{home}"\n'
        f'export TRIAGELAB_DB="{store.path}"\n'
        f"export TRIAGELAB_CONTEXT={kind}\n"
        f'export HISTFILE="{home}/.bash_history"\n'
        f"PS1='root@{hostname}:\\w# '\n"
        'cd "$HOME"\n'
    )
    print(f"Last login: {clock.now():%a %b %d %H:%M:%S %Y} on ttyS{'4' if kind == 'bmc' else '0'}")
    print(MOTD[kind])
    env = dict(os.environ, TRIAGELAB_DB=str(store.path))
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
    with session(store, "lab", f"lab console {kind}") as s:
        node = s.node
        if kind == "bmc":
            booted = node.manager.booted_at or s.now
            start = booted - timedelta(seconds=BMC_REBOOT_S)
            lines = transcripts.bmc_boot_lines(node)
            stalled = False
        else:
            if node.system.power_state is not PowerState.ON or node.system.power_on_at is None:
                print("[lab] the host is powered off, nothing on its console.")
                print("[lab] power it on with `ipmitool chassis power on` or `lab power on`.")
                return 0
            start = node.system.power_on_at
            lines, stalled = transcripts.host_boot_lines(node)
        seen = node.sim.console_seen.get(kind) == start
        node.sim.console_seen[kind] = start

    _play(lines, start, skip_past=seen)

    if stalled:
        print("\n[lab] no more output from the host. Ctrl+C to disconnect.", flush=True)
        while not _fast():
            time.sleep(1)
        return 0

    hostname = BMC_HOSTNAME if kind == "bmc" else HOST_HOSTNAME
    if not os.environ.get("TRIAGELAB_AUTOLOGIN") and not _login(store, kind, hostname):
        return 1
    return run_shell(store, kind)
