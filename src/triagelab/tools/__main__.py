"""Entry point the shell shims call: python -m triagelab.tools CONTEXT TOOL [ARGS...]"""

from __future__ import annotations

import os
import sys

from triagelab.core.actions import ActionError
from triagelab.core.store import Store, StoreNotInitialized
from triagelab.tools import curl, gputool, hosttools, i2c, ipmi
from triagelab.tools.common import DISCONNECT, Disconnected, Env, Usage

TOOLS = {
    "bmc": {
        "ipmitool": ipmi.main,
        "i2cdetect": i2c.i2cdetect,
        "i2cget": i2c.i2cget,
        "i2cset": i2c.i2cset,
        "dmesg": hosttools.bmc_dmesg,
        "i2cdump": i2c.i2cdump,
        "journalctl": hosttools.journalctl,
        "curl": curl.curl,
        "reboot": hosttools.bmc_reboot,
        "uname": hosttools.uname,
        "hostname": hosttools.hostname,
    },
    "host": {
        "lspci": hosttools.lspci,
        "dmesg": hosttools.dmesg,
        "ipmitool": ipmi.main,
        "i2cdetect": i2c.i2cdetect,
        "i2cget": i2c.i2cget,
        "i2cset": i2c.i2cset,
        "i2cdump": i2c.i2cdump,
        "reboot": lambda env, args: hosttools.host_power(env, args, reboot=True),
        "poweroff": lambda env, args: hosttools.host_power(env, args, reboot=False),
        "shutdown": hosttools.shutdown,
        "systemctl": hosttools.systemctl,
        "efibootmgr": hosttools.efibootmgr,
        "lsblk": hosttools.lsblk,
        "nvme": hosttools.nvme,
        "edac-util": hosttools.edac_util,
        "sbxgpu": gputool.sbxgpu,
        "curl": curl.curl,
        "uname": hosttools.uname,
        "hostname": hosttools.hostname,
    },
}


def run(ctx: str, tool: str, args: list[str], store: Store | None = None) -> int:
    fn = TOOLS.get(ctx, {}).get(tool)
    if fn is None:
        print(f"-bash: {tool}: command not found", file=sys.stderr)
        return 127
    env = Env(ctx=ctx, store=store or Store.open(), argv=[tool, *args])
    try:
        return fn(env, args)
    except Usage as e:
        print(e, file=sys.stderr)
        return 1
    except ActionError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except Disconnected as e:
        print(f"Connection to {e.hostname} closed by remote host.", flush=True)
        return DISCONNECT
    except StoreNotInitialized as e:
        print(f"lab: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        # `lspci | head` closed the pipe early: stop quietly like the real tools
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        return 141


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: python -m triagelab.tools CONTEXT TOOL [ARGS...]", file=sys.stderr)
        return 2
    return run(sys.argv[1], sys.argv[2], sys.argv[3:])


if __name__ == "__main__":
    sys.exit(main())
