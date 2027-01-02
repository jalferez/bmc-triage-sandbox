"""dmesg on the BMC: the BMC's own kernel, not the host's."""

from tests.test_scenarios import lab, start
from triagelab.core import actions, faults
from triagelab.core.runtime import session


def inject(store, ftype, target, **params):
    with session(store) as s:
        faults.inject(s.node, ftype, target, s.now, params)


def test_bmc_dmesg_is_the_bmc_kernel(sh, node_store):
    code, out = sh("bmc", "dmesg")
    assert code == 0, out
    assert "Linux version 6.6.0-sbx-bmc" in out
    assert "sbx-gpumon 7-0046: GPU management controller" in out
    assert "sbx-pmbus 1-0059: PMBus PSU, SBX-PS3200" in out
    assert "sbxgpu" not in out and "6.8.0-sbx" not in out  # that's the host
    _, host = sh("host", "dmesg")
    assert "sbx-bmc" not in host
    _, k = sh("bmc", "journalctl -k")
    assert "node01-bmc kernel: Booting Linux" in k


def test_bmc_dmesg_flags(sh, node_store):
    _, out = sh("bmc", "dmesg -T")
    assert out.startswith("[") and "Booting Linux" in out
    _, err = sh("bmc", "dmesg --level=err,warn")
    assert err.strip() == ""  # healthy node
    sh("bmc", "dmesg -C")
    _, out = sh("bmc", "dmesg")
    assert out.strip() == ""
    code, out = sh("bmc", "dmesg --bogus")
    assert code == 1


def test_dead_chip_and_psu_and_leak(sh, node_store, clk):
    inject(node_store, "i2c_device_dead", "3:0x48")
    inject(node_store, "psu_ac_lost", "PSU2")
    clk.advance(10)
    _, out = sh("bmc", "dmesg -l err,warn")
    assert "sbx-tmp 3-0048: i2c read of reg 0x00 failed: no ACK from device (-6)" in out
    assert "sbx-pmbus 1-0059: PMBus alert: STATUS_WORD 0x2848 (input fault, output off)" in out
    inject(node_store, "coolant_leak", "MANIFOLD")
    clk.advance(10)
    _, out = sh("bmc", "dmesg")
    assert "sbx-leak 5-002c: alert on channel" in out and ": wet" in out


def test_dead_chip_shows_at_bmc_boot(sh, node_store, clk):
    inject(node_store, "i2c_device_dead", "3:0x48")
    with session(node_store) as s:
        actions.reset_bmc(s.tx, s.node, s.now)
    clk.advance(60)
    _, out = sh("bmc", "dmesg")
    assert "sbx-tmp 3-0048: probe failed: no ACK from device (-6)" in out
    assert out.count("Booting Linux") == 1  # only this boot


def test_gpu_alerts_reach_the_bmc(sh, node_store, clk):
    inject(node_store, "gpu_off_bus", "GPU2", drop_after_s=30)
    inject(node_store, "hbm_row_remap", "GPU3", ue_after_s=20)
    clk.advance(60)
    _, out = sh("bmc", "dmesg")
    assert "sbx-gpumon 7-0046: SMBALERT: GPU2 status 0x10: PCIe link down" in out
    assert "sbx-gpumon 7-0047: SMBALERT: GPU3 status 0x24: HBM row remap pending" in out
    sh("host", "sbxgpu reset -i 3")
    clk.advance(10)
    _, out = sh("bmc", "dmesg")
    assert "sbx-gpumon 7-0047: GPU3 status 0x00: all clear" in out


def test_gpu_bus_follows_host_power(sh, node_store, clk):
    with session(node_store) as s:
        actions.reset_system(s.tx, s.node, s.now, "ForceOff")
    clk.advance(10)
    _, out = sh("bmc", "dmesg")
    assert "sbx-gpumon 7-0044: no response, GPU powered off with the host" in out
    with session(node_store) as s:
        actions.reset_bmc(s.tx, s.node, s.now)
    clk.advance(60)
    _, out = sh("bmc", "dmesg")
    assert "will retry at host power on" in out


def test_bmc_dmesg_counts_as_bmc_logs(store, sh, clk):
    start("gpu-missing")
    _, out = sh("bmc", "dmesg")
    assert "GPU2 status 0x10: PCIe link down" in out
    r = lab("scenario", "abandon", "-y")
    assert r.exit_code == 0


def test_vlan_in_bmc_kernel_log(sh, node_store, clk):
    with session(node_store) as s:
        s.node.manager.vlan_id = 42
        actions.reset_bmc(s.tx, s.node, s.now)
    clk.advance(60)
    _, out = sh("bmc", "dmesg")
    assert "sbx-eth eth0.42: VLAN 42 on eth0, tagged traffic only" in out
