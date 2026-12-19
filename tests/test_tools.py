import pytest

from triagelab.console import console as con
from triagelab.console.transcripts import bmc_boot_lines, host_boot_lines
from triagelab.core import faults
from triagelab.core.models import PowerState
from triagelab.core.runtime import session
from triagelab.tools.__main__ import run
from triagelab.tools.common import DISCONNECT


@pytest.fixture
def sh(node_store, capsys, monkeypatch):
    """sh("bmc", "ipmitool sdr elist") -> (exit code, stdout)"""
    monkeypatch.setenv("TRIAGELAB_FAST", "1")

    def _run(ctx, line):
        parts = line.split()
        code = run(ctx, parts[0], parts[1:], store=node_store)
        out = capsys.readouterr()
        return code, out.out + out.err

    return _run


def inject(store, ftype, target):
    with session(store) as s:
        faults.inject(s.node, ftype, target, s.now)


# ipmitool


def test_sdr_and_sensor(sh):
    code, out = sh("bmc", "ipmitool sdr elist full")
    assert code == 0
    assert "Inlet Temp       | 01h | ok  |   7.1 | 24 degrees C" in out
    assert len(out.strip().splitlines()) == 42
    assert "RPM" not in out  # no fans on this node
    _, out = sh("bmc", "ipmitool -I lanplus -H 192.0.2.10 -U admin -P admin sensor")
    assert "Coolant Flow" in out and "L/min" in out
    _, out = sh("host", "ipmitool sdr type Cooling Device")
    assert "Leak Chassis Tray" in out and "Coolant Press In" in out


def test_sel_shows_flow_loss_and_clear(sh, node_store, clk):
    inject(node_store, "coolant_flow_low", "REAR_QD")
    clk.advance(30)
    _, out = sh("bmc", "ipmitool sel elist")
    assert "Cooling Device Coolant Flow | Lower Critical going low (reading" in out
    _, out = sh("bmc", "ipmitool sel list")
    assert "Cooling Device #0x30 | Lower Critical going low | Asserted" in out
    _, out = sh("bmc", "ipmitool chassis status")
    assert "Cooling/Fan Fault    : true" in out
    sh("bmc", "ipmitool sel clear")
    _, out = sh("bmc", "ipmitool sel elist")
    assert out.strip().endswith("Log area reset/cleared | Asserted")


def test_power_off_from_host_drops_shell(sh, node_store):
    code, out = sh("host", "ipmitool chassis power off")
    assert code == DISCONNECT and "Down/Off" in out
    with session(node_store) as s:
        assert s.node.system.power_state is PowerState.OFF
    code, _ = sh("host", "lspci")
    assert code == DISCONNECT
    code, out = sh("bmc", "ipmitool chassis power status")
    assert "Chassis Power is off" in out


def test_mc_reset_from_bmc(sh, clk):
    code, out = sh("bmc", "ipmitool mc reset cold")
    assert code == DISCONNECT and "Sent cold reset" in out
    assert sh("bmc", "ipmitool mc info")[0] == DISCONNECT
    clk.advance(31)
    code, out = sh("bmc", "ipmitool mc info")
    assert code == 0 and "Firmware Revision         : 1.04" in out


def test_soft_off_ignored_when_os_down(sh, node_store):
    inject(node_store, "mem_training_failure", "CPU1_MEM1")
    sh("bmc", "ipmitool chassis power reset")
    _, out = sh("bmc", "ipmitool chassis power soft")
    assert "Soft" in out
    with session(node_store) as s:
        assert s.node.system.power_state is PowerState.ON  # nothing listened


# i2c


def test_i2cdetect_and_i2cget(sh, node_store):
    _, out = sh("bmc", "i2cdetect -y 3")
    assert "40: -- -- -- -- -- -- -- -- UU UU" in out
    _, out = sh("host", "i2cdetect -y 0")
    assert "50: -- -- -- -- -- -- -- --" in out  # soldered memory, no SPD EEPROMs
    code, out = sh("host", "i2cdetect -y 3")
    assert code == 1 and "No such file" in out
    _, out = sh("bmc", "i2cget -y 3 0x48 0x00")
    assert "busy" in out
    _, out = sh("bmc", "i2cget -y -f 3 0x48 0x00")
    assert out.strip() == "0x18"

    inject(node_store, "i2c_device_dead", "3:0x48")
    _, out = sh("bmc", "i2cdetect -y 3")
    assert "40: -- -- -- -- -- -- -- -- -- UU" in out
    code, out = sh("bmc", "i2cget -y -f 3 0x48 0x00")
    assert code == 2 and "Read failed" in out


def test_i2cdetect_asks_first(sh, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _: "n")
    _, out = sh("bmc", "i2cdetect 3")
    assert "WARNING!" in out and "Aborting" in out


# host tools


def test_lspci_degraded(sh, node_store):
    inject(node_store, "pcie_link_degrade", "SLOT2")
    _, out = sh("host", "lspci -vv -s 3b:00.0")
    assert "LnkCap:\tPort #0, Speed 16GT/s, Width x16" in out
    assert "LnkSta:\tSpeed 8GT/s (downgraded), Width x4 (downgraded)" in out
    _, out = sh("host", "lspci -nn")
    assert (
        "Ethernet controller [0200]: Sandbox Devices NX-100 2-Port 100GbE Adapter [f1a0:0101]"
        in out
    )
    _, out = sh("host", "lspci -tv")
    assert "-[0000:3a]---00.0-[3b]--+-00.0" in out


def test_dmesg_aer_and_levels(sh, node_store, clk):
    inject(node_store, "pcie_link_degrade", "SLOT2")
    clk.advance(300)
    _, out = sh("host", "dmesg --level=warn")
    assert "RxErr" in out and "Linux version" not in out
    _, out = sh("host", "dmesg")
    assert out.startswith("[    0.000000] Linux version")
    sh("host", "dmesg -C")
    assert sh("host", "dmesg")[1] == ""


def test_journalctl(sh, node_store, clk):
    inject(node_store, "i2c_device_dead", "3:0x48")
    clk.advance(10)
    _, out = sh("bmc", "journalctl -u sbx-sensord")
    assert "Inlet Temp: read failed on i2c-3 addr 0x48" in out
    _, out = sh("bmc", "journalctl -p err")
    assert "sbx-sensord" in out and "cooling manager started" not in out
    _, out = sh("bmc", "journalctl -n 1")
    assert len(out.strip().splitlines()) == 1


def test_host_reboot_and_poweroff(sh, node_store, clk):
    code, out = sh("host", "reboot")
    assert code == DISCONNECT and "Restarting system" in out
    clk.advance(60)
    code, out = sh("host", "shutdown -h now")
    assert code == DISCONNECT and "Power down" in out
    with session(node_store) as s:
        assert s.node.system.power_state is PowerState.OFF


def test_tools_are_per_context(sh):
    assert sh("bmc", "lspci")[0] == 127
    assert sh("host", "journalctl")[0] == 127


# consoles


@pytest.fixture
def console(node_store, capsys, monkeypatch):
    monkeypatch.setenv("TRIAGELAB_FAST", "1")
    monkeypatch.setenv("TRIAGELAB_AUTOLOGIN", "1")
    monkeypatch.setattr(con, "run_shell", lambda store, kind: 0)

    def _open(kind):
        con.open_console(node_store, kind)
        return capsys.readouterr().out

    return _open


def test_bmc_boot_log_only_once_per_boot(console, sh, clk):
    first = console("bmc")
    assert "SBX-Boot" in first and "Reached target Multi-User System" in first
    assert "SBX-Boot" not in console("bmc")
    sh("bmc", "reboot")
    clk.advance(40)
    assert "SBX-Boot" in console("bmc")


def test_bmc_boot_log_shows_dead_sensor(node_store):
    inject(node_store, "i2c_device_dead", "3:0x48")
    with session(node_store) as s:
        text = "\n".join(t for _, t in bmc_boot_lines(s.node))
    assert "sbx-tmp 3-0048: probe failed: no ACK from device (-6)" in text
    assert "sbx-tmp 3-0049: temperature sensor" in text


def test_host_console_post_and_kernel(console, node_store):
    inject(node_store, "pcie_link_degrade", "SLOT2")
    with session(node_store) as s:
        lines, end = host_boot_lines(s.node)
    text = "\n".join(t for _, t in lines)
    assert end == "login"
    assert "SLOT2" in text and "Gen3 x4" in text
    assert "limited by 8 GT/s PCIe x4 link at 0000:3a:00.0" in text
    out = console("host")
    assert "Memory training..." in out and "node01 ttyS0" in out


def test_host_console_stalled(console, sh, node_store, clk):
    inject(node_store, "mem_training_failure", "CPU1_MEM1")
    sh("bmc", "ipmitool chassis power cycle")
    clk.advance(60)
    out = console("host")
    assert "CPU1_MEM1 32GB 6400 MT/s ....... FAILED" in out
    assert "System halted" in out and "login" not in out


def test_host_console_powered_off(console, sh):
    sh("bmc", "ipmitool chassis power off")
    assert "powered off" in console("host")
