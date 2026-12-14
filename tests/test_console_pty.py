"""Log into the consoles on a real terminal, the way you would by hand.

Runs bash under a pty, so it catches the stuff unit tests can't: the login
prompt, the shims on PATH, the shell prompt, exit. CI runs it on Linux and
macOS (bash 3.2 there).
"""

import os
import subprocess
import sys

import pytest

pexpect = pytest.importorskip("pexpect")

LAB = [sys.executable, "-m", "triagelab.cli.main"]
PROMPT = {"bmc": r"root@[^\r\n]*# $", "host": r"host@[^\r\n]*\$ $"}


@pytest.fixture
def env(tmp_path):
    e = dict(os.environ, TRIAGELAB_DB=str(tmp_path / "node.db"), TRIAGELAB_FAST="1")
    subprocess.run([*LAB, "init"], env=e, check=True, capture_output=True)
    return e


def login(env, kind, user, password):
    p = pexpect.spawn(LAB[0], [*LAB[1:], "console", kind], env=env, encoding="utf-8",
                      timeout=30, dimensions=(50, 200))  # fmt: skip
    p.expect("login: ")
    p.sendline(user)
    p.expect("Password: ")
    p.sendline(password)
    p.expect(PROMPT[kind])
    return p


def run(p, kind, cmd):
    p.sendline(cmd)
    p.expect(PROMPT[kind])
    return p.before.replace("\r", "")


def logout(p):
    p.sendline("exit")
    p.expect("logout")
    p.expect(pexpect.EOF)
    p.close()


def test_bmc_console(env):
    p = login(env, "bmc", "admin", "admin")
    assert "zsh" not in p.before  # no macOS bash nag
    assert "Chassis Power is on" in run(p, "bmc", "ipmitool power status")
    out = run(p, "bmc", "curl -sk -u admin:admin https://localhost/redfish/v1/Systems/1")
    assert '"PowerState": "On"' in out
    assert "(60)" in run(p, "bmc", "curl https://localhost/redfish/v1/")
    assert "command not found" in run(p, "bmc", "lspci")  # host tool, not on the BMC
    logout(p)


def test_bad_password_three_times(env):
    p = pexpect.spawn(LAB[0], [*LAB[1:], "console", "bmc"], env=env, encoding="utf-8",
                      timeout=30)  # fmt: skip
    for _ in range(3):
        p.expect("login: ")
        p.sendline("admin")
        p.expect("Password: ")
        p.sendline("nope")
        p.expect("Login incorrect")
    p.expect(pexpect.EOF)


def test_host_console(env):
    p = login(env, "host", "host", "host")
    assert "Ethernet controller" in run(p, "host", "lspci")
    assert "Boot0000" in run(p, "host", "efibootmgr")
    assert "command not found" in run(p, "host", "journalctl")  # BMC tool, not your real logs
    out = run(p, "host", "curl -sk -u admin:admin https://192.0.2.10/redfish/v1/Systems/1")
    assert '"PowerState": "On"' in out  # the BMC across the network
    assert "(7)" in run(p, "host", "curl -k https://localhost/redfish/v1/")
    out = run(p, "host", "lspci | head -1")
    assert "Host bridge" in out and "Traceback" not in out
    logout(p)
