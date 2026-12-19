"""Mock ipmitool: entry point, global options, help, exec and shell."""

from __future__ import annotations

import shlex
from collections.abc import Callable
from pathlib import Path

from triagelab.core import netcheck
from triagelab.tools.common import Disconnected, Env, Usage
from triagelab.tools.ipmi import misc, network, sensors, system
from triagelab.tools.ipmi.common import Cmd

Handler = Callable[[Cmd], list[str]]

COMMANDS: dict[str, tuple[Handler, str]] = {
    "raw": (misc.raw_cmd, "Send a raw request (netfn, cmd, data) and print the reply"),
    "i2c": (misc.i2c_cmd, "I2C master write-read through the BMC"),
    "spd": (system.spd_cmd, "Decode a DIMM's SPD EEPROM"),
    "lan": (network.lan_cmd, "Show or change the BMC network settings"),
    "chassis": (system.chassis_cmd, "Chassis status, power, identify, boot device"),
    "power": (lambda c: system.power_cmd(c, c.arg(0)), "Shortcut for chassis power"),
    "event": (misc.event_cmd, "Add a sample event to the SEL"),
    "mc": (system.mc_cmd, "BMC info, reset, self test, watchdog"),
    "sdr": (sensors.sdr_cmd, "Sensor Data Repository records and readings"),
    "sensor": (sensors.sensor_cmd, "Sensor details and thresholds"),
    "fru": (system.fru_cmd, "Field Replaceable Unit inventory"),
    "sel": (system.sel_cmd, "System Event Log"),
    "pef": (misc.pef_cmd, "Platform Event Filtering"),
    "sol": (misc.sol_cmd, "Serial-over-LAN settings and console"),
    "user": (network.user_cmd, "BMC user accounts"),
    "channel": (network.channel_cmd, "BMC channel settings"),
    "session": (network.session_cmd, "Session information"),
    "dcmi": (misc.dcmi_cmd, "Data Center Manageability Interface (power, temps, asset tag)"),
}
LOCAL_COMMANDS = {
    "exec": "Run ipmitool commands from a file",
    "shell": "Interactive ipmitool prompt",
}
VENDOR_ONLY = {
    "delloem",
    "sunoem",
    "kontronoem",
    "picmg",
    "fwum",
    "firewall",
    "hpm",
    "ekanalyzer",
    "ime",
    "nm",
    "vita",
    "gendev",
    "tsol",
    "isol",
    "lan6",
    "bootdev",
}

_OPTS_WITH_VALUE = {
    "-I",
    "-H",
    "-U",
    "-P",
    "-p",
    "-C",
    "-L",
    "-N",
    "-R",
    "-y",
    "-k",
    "-t",
    "-b",
    "-T",
    "-B",
    "-m",
    "-f",
    "-K",
    "-e",
    "-O",
    "-z",
    "-l",
}


def usage() -> str:
    lines = [
        "usage: ipmitool [options...] <command>",
        "",
        "       -I intf        Interface to use (open, lanplus)",
        "       -H hostname    Remote host name for LAN interface",
        "       -U username    Remote session username",
        "       -P password    Remote session password",
        "       -E             Read password from IPMI_PASSWORD environment variable",
        "       -c             Display output in comma separated format",
        "       -v             Verbose",
        "",
        "Commands:",
    ]
    for name, (_, desc) in COMMANDS.items():
        lines.append(f"\t{name:<13} {desc}")
    for name, desc in LOCAL_COMMANDS.items():
        lines.append(f"\t{name:<13} {desc}")
    return "\n".join(lines) + "\n"


def _parse_global(args: list[str]) -> tuple[dict[str, str], list[str]]:
    opts: dict[str, str] = {}
    out, i = [], 0
    while i < len(args):
        a = args[i]
        if a in _OPTS_WITH_VALUE and not out:
            if i + 1 >= len(args):
                raise Usage(f"ipmitool: option requires an argument -- '{a[1:]}'")
            opts[a] = args[i + 1]
            i += 2
            continue
        if a in ("-E", "-v", "-vv", "-c", "-A") and not out:
            opts[a] = "1"
            i += 1
            continue
        out.append(a)
        i += 1
    return opts, out


def _check_lan_login(env: Env, opts: dict[str, str]) -> None:
    """With -H, check -U/-P against the BMC's user table, like a real LAN session."""
    if "-H" not in opts:
        return
    import os

    host = opts["-H"]
    user = opts.get("-U", "")
    pw = opts.get("-P", os.environ.get("IPMI_PASSWORD", "") if "-E" in opts else "")
    with env.session() as s:
        m = s.node.manager
        if host not in (m.ip_address, "localhost", "127.0.0.1", "node01-bmc") or not m.lan_access:
            raise Usage("Error: Unable to establish IPMI v2 / RMCP+ session")
        local = env.ctx == "bmc" and host in ("localhost", "127.0.0.1")
        if not local and not netcheck.bmc_reachable(s.node):
            # nothing answers on the network: ipmitool retries, then gives up
            raise Usage(
                "Error: Unable to establish IPMI v2 / RMCP+ session\n"
                "(no reply from the BMC on the network)"
            )
        ok = any(
            u.enabled and u.name == user and u.password == pw and u.privilege != "NO ACCESS"
            for u in m.users
        )
    if not ok:
        raise Usage(
            "Error: Unable to establish IPMI v2 / RMCP+ session\n"
            "(check the user name, password and that the user is enabled)"
        )


def run_command(env: Env, args: list[str]) -> int:
    if not args or args[0] in ("help", "-h", "--help"):
        print(usage(), end="")
        return 0 if args else 1
    cmd, rest = args[0], args[1:]

    if cmd in VENDOR_ONLY:
        print(f"'{cmd}' is a vendor specific command set and is not part of this sandbox.")
        return 1
    if cmd == "exec":
        if not rest:
            raise Usage("usage: exec <filename>")
        code = 0
        for line in Path(rest[0]).read_text().splitlines():
            line = line.strip()
            if line in ("exit", "quit"):
                break
            if line and not line.startswith("#"):
                code = run_command(env, shlex.split(line)) or code
        return code
    if cmd == "shell":
        return _shell(env)
    if cmd == "sol" and rest[:1] == ["activate"]:
        return _sol_activate(env)
    if cmd not in COMMANDS:
        print(f"Invalid command: {cmd}")
        print(usage(), end="")
        return 1

    handler = COMMANDS[cmd][0]
    with env.session() as s:
        if env.ctx == "host" and not s.view.bmc_up:
            print("Error: BMC not responding (KCS interface timeout)")
            return 1
        lines = handler(Cmd(env, s, rest))
    if lines:
        print("\n".join(lines))
    return 0


def _sol_activate(env: Env) -> int:
    if env.ctx != "bmc":
        raise Usage("Error: SOL is not available over the in-band (KCS) interface")
    with env.session() as s:
        enabled = s.node.manager.sol_enabled
    if not enabled:
        print("Error: Unable to establish SOL session: SOL payload disabled")
        return 1
    from triagelab.console.console import open_console

    print("[SOL Session operational.  Type exit to quit, or Ctrl+C before you log in]")
    try:
        open_console(env.store, "host", via_sol=True)
    finally:
        print("\n[terminated ipmitool]")
    return 0


def _shell(env: Env) -> int:
    while True:
        try:
            line = input("ipmitool> ").strip()
        except EOFError:
            print()
            return 0
        if line in ("exit", "quit"):
            return 0
        if not line:
            continue
        try:
            run_command(env, shlex.split(line))
        except Usage as e:
            print(e)


def main(env: Env, args: list[str]) -> int:
    opts, rest = _parse_global(args)
    _check_lan_login(env, opts)
    try:
        return run_command(env, rest)
    except Disconnected:
        raise
