"""The tickets added with firmware updates: clean runs and the usual wrong turns."""

import json

from tests.test_scenarios import (
    iter_input,
    lab,
    start,
    submit,
    wait_for_os,
)
from triagelab.console.uefishell import Shell
from triagelab.core.runtime import session

RF = "https://localhost/redfish/v1"
CURL = "curl -sk -u admin:admin"


def rf_post(sh, path, body, method="POST"):
    code, out = sh("bmc", f"{CURL} -X {method} -H 'Content-Type: application/json' "
                          f"-d '{json.dumps(body)}' {RF}{path}")  # fmt: skip
    assert code == 0, out
    return json.loads(out) if out.strip() else {}


def boot_os_first(sh):
    order = [f"Boot000{i}" for i in range(5)]
    rf_post(sh, "/Systems/1", {"Boot": {"BootOrder": order}}, "PATCH")


def test_bmc_fw_regression_clean(store, sh, clk):
    start("bmc-fw-regression")
    sh("bmc", "ipmitool sdr type 'Cooling Device'")
    _, journal = sh("bmc", "journalctl -p warning")
    assert "failsafe" in journal
    _, raw = sh("bmc", "i2cget -f -y 5 0x3a 0x10")
    assert int(raw, 16) > 10  # the chip reads fine
    _, hist = sh("bmc", f"{CURL} {RF}/Managers/1/LogServices/UpdateHistory/Entries")
    assert "1.5.0-sandbox" in hist
    _, notes = sh("bmc", "curl -s http://fwrepo.lab/bmc/RELEASE-NOTES.txt")
    assert "rev A" in notes
    task = rf_post(sh, "/UpdateService/Actions/UpdateService.SimpleUpdate",
                   {"ImageURI": "http://fwrepo.lab/bmc/sbx-bmc-1.5.1.img"})  # fmt: skip
    assert task["TaskState"] == "Running"
    clk.advance(150)
    _, journal = sh("bmc", "journalctl -u sbx-coold")
    assert "leaving failsafe" in journal
    assert "100/100" in submit("--cause", "3")


def test_bmc_fw_regression_manifold_swap(store, sh, clk):
    start("bmc-fw-regression")
    sh("bmc", "ipmitool sdr elist")
    lab("power", "force-off")
    lab("hw", "replace", "MANIFOLD")
    lab("power", "on")
    wait_for_os(clk, store)
    out = submit("--cause", "2")
    assert "Not fixed" in out
    assert "MANIFOLD didn't fix anything" in out
    assert "took the host down" in out


def test_cmos_battery_clean(store, sh, clk):
    start("cmos-battery")
    with session(store) as s:
        assert s.view.fw_stop == "shell"
        assert s.node.system.post_notice.startswith("CMOS checksum")
    sh("bmc", "ipmitool sel elist")
    _, sdr = sh("bmc", "ipmitool sdr elist")
    assert "VBAT             | 1Ah | cr" in sdr
    lab("power", "force-off")
    assert lab("hw", "replace", "CMOS_BATTERY").exit_code == 0
    boot_os_first(sh)
    lab("power", "on")
    wait_for_os(clk, store)
    assert "100/100" in submit("--cause", "2")


def test_cmos_battery_boot_order_alone_isnt_enough(store, sh, clk):
    start("cmos-battery")
    sh("bmc", "ipmitool sel elist")
    sh("bmc", "ipmitool sdr elist")
    boot_os_first(sh)
    lab("power", "cycle")
    wait_for_os(clk, store)
    _, dmesg = sh("host", "dmesg")
    assert "setting system clock to 2025-01-01" in dmesg
    assert "Not fixed" in submit("--cause", "1")


def test_bios_update_defaults(store, sh, clk):
    start("bios-update-defaults")
    with session(store) as s:
        assert s.node.system.bios_version == "SBX-BIOS 2.4.0"
        assert s.view.fw_stop == "shell"
    sh("bmc", f"{CURL} {RF}/Managers/1/LogServices/UpdateHistory/Entries")
    sh("bmc", f"{CURL} {RF}/Systems/1/Storage")
    boot_os_first(sh)
    rf_post(sh, "/Systems/1/Actions/ComputerSystem.Reset", {"ResetType": "ForceRestart"})
    wait_for_os(clk, store)
    assert "100/100" in submit("--cause", "2")


def test_bios_rollback_doesnt_count(store, sh, clk):
    start("bios-update-defaults")
    rf_post(sh, "/UpdateService/Actions/UpdateService.SimpleUpdate",
            {"ImageURI": "http://fwrepo.lab/bios/sbx-bios-2.3.1.bin"})  # fmt: skip
    clk.advance(90)
    boot_os_first(sh)
    rf_post(sh, "/Systems/1/Actions/ComputerSystem.Reset", {"ResetType": "ForceRestart"})
    wait_for_os(clk, store)
    out = submit("--cause", "2")
    assert "Not fixed" in out and "BIOS is on SBX-BIOS 2.3.1" in out


def test_pcie_fatal_riser(store, sh, clk):
    start("pcie-fatal-riser")
    _, sel = sh("bmc", "ipmitool sel elist")
    assert "Bus Fatal Error (bus 3a dev 00 fn 0)" in sel
    _, dmesg = sh("host", "dmesg")
    assert "port_type: 4, root port" in dmesg
    lab("power", "off")
    lab("hw", "replace", "RISER1")
    lab("power", "on")
    wait_for_os(clk, store)
    _, before = sh("bmc", "ipmitool sel elist")
    clk.advance(1800)  # no more crashes
    _, after = sh("bmc", "ipmitool sel elist")
    assert after.count("Bus Fatal Error") == before.count("Bus Fatal Error")
    assert "100/100" in submit("--cause", "3")


def test_pcie_fatal_new_card_keeps_crashing(store, sh, clk):
    start("pcie-fatal-riser")
    sh("bmc", "ipmitool sel elist")
    sh("host", "dmesg")
    lab("power", "off")
    lab("hw", "replace", "SLOT2")
    lab("power", "on")
    wait_for_os(clk, store)
    clk.advance(1300)
    _, sel = sh("bmc", "ipmitool sel elist")
    assert sel.count("Bus Fatal Error") >= 2
    wait_for_os(clk, store)
    out = submit("--cause", "1")
    assert "Not fixed" in out and "SLOT2 didn't fix anything" in out


def test_psu_output(store, sh, clk):
    start("psu-output")
    _, sel = sh("bmc", "ipmitool sel elist")
    assert "Predictive failure" in sel and "Failure detected" in sel
    _, sdr = sh("bmc", "ipmitool sdr elist")
    assert "PSU2 Vin         | 52h | ok" in sdr  # AC is fine
    assert "PSU1 Vout" in sdr and "PSU2 Vout" in sdr
    _, jr = sh("bmc", "journalctl -u sbx-sensord")
    assert "VOUT_UV_WARNING" in jr and "VOUT_UV_FAULT" in jr
    assert "FAN" not in jr.upper().replace("FANS", "")
    lab("hw", "replace", "PSU2")
    assert "100/100" in submit("--cause", "2")


def test_psu_output_reseat_does_nothing(store, sh, clk):
    start("psu-output")
    sh("bmc", "ipmitool sel elist")
    sh("bmc", "ipmitool sdr elist")
    lab("hw", "reseat", "PSU2")
    out = submit("--cause", "1")
    assert "Not fixed" in out and "reseat PSU2 didn't fix anything" in out


def test_bmc_vlan(store, sh, clk):
    start("bmc-vlan")
    code, _ = sh("host", "curl -sk -u admin:admin https://192.0.2.10/redfish/v1")
    assert code != 0
    code, _ = sh("host", "ipmitool -I lanplus -H 192.0.2.110 -U admin -P admin chassis status")
    assert code != 0
    _, lan = sh("bmc", "ipmitool lan print 1")
    assert "3012" in lan and "192.0.2.110" in lan
    sh("bmc", "ipmitool lan set 1 vlan id off")
    sh("bmc", "ipmitool lan set 1 ipaddr 192.0.2.10")
    code, _ = sh("host", "curl -sk -u admin:admin https://192.0.2.10/redfish/v1")
    assert code == 0
    assert "100/100" in submit("--cause", "2")


def test_bmc_vlan_half_fixed(store, sh, clk):
    start("bmc-vlan")
    sh("bmc", "ipmitool lan print 1")
    sh("bmc", "ipmitool lan set 1 vlan id off")
    out = submit("--cause", "2")
    assert "Not fixed" in out and "192.0.2.110" in out


def test_stuck_sensor(store, sh, clk):
    start("stuck-sensor")
    readings = set()
    for _ in range(3):
        _, out = sh("bmc", "ipmitool sensor get 'Riser1 Temp'")
        readings.add([ln for ln in out.splitlines() if "Sensor Reading" in ln][0])
        clk.advance(20)
    assert len(readings) == 1
    _, raw = sh("bmc", "i2cget -f -y 2 0x4a 0x00")
    assert raw.strip() == "0x29"
    lab("bmc", "reset")
    clk.advance(40)
    _, raw = sh("bmc", "i2cget -f -y 2 0x4a 0x00")
    assert raw.strip() == "0x29"
    lab("power", "off")
    lab("hw", "replace", "RISER1")
    lab("power", "on")
    wait_for_os(clk, store)
    assert "100/100" in submit("--cause", "2")


def test_nvme_fw(store, sh, clk):
    start("nvme-fw")
    _, dmesg = sh("host", "dmesg")
    assert "Remounting filesystem read-only" in dmesg
    _, inv = sh("bmc", f"{CURL} {RF}/UpdateService/FirmwareInventory/NVME")
    assert '"Version": "1.1.4"' in inv
    rf_post(sh, "/UpdateService/Actions/UpdateService.SimpleUpdate",
            {"ImageURI": "http://fwrepo.lab/nvme/nv4-1.2.3.fw"})  # fmt: skip
    clk.advance(60)
    lab("power", "restart")
    wait_for_os(clk, store)
    clk.advance(1800)
    with session(store) as s:
        assert not s.view.nvme_dropped
    _, out = sh("host", "nvme list")
    assert "1.2.3" in out
    assert "100/100" in submit("--cause", "3")


def test_nvme_fw_new_drive_doesnt_help(store, sh, clk):
    start("nvme-fw")
    sh("host", "dmesg")
    sh("bmc", f"{CURL} {RF}/UpdateService/FirmwareInventory")
    lab("power", "force-off")
    lab("hw", "replace", "SLOT1")
    lab("power", "on")
    wait_for_os(clk, store)
    clk.advance(1600)
    out = submit("--cause", "1")
    assert "Not fixed" in out and "SLOT1 didn't fix anything" in out


def test_weekend_alerts(store, sh, clk):
    start("weekend-alerts")
    _, sel = sh("bmc", "ipmitool sel elist")
    for noise in ("General Chassis intrusion", "Sensor failure (cable open)"):
        assert noise in sel
    sh("bmc", "ipmitool sdr elist")
    lab("hw", "reseat", "PSU2")
    lab("power", "off")
    lab("hw", "replace", "CPU1_MODULE")
    lab("power", "on")
    wait_for_os(clk, store)
    assert "100/100" in submit("--cause", "2")


def test_weekend_alerts_chasing_noise(store, sh, clk):
    start("weekend-alerts")
    sh("bmc", "ipmitool sel elist")
    sh("bmc", "ipmitool sdr elist")
    lab("hw", "reseat", "LEAK_HARNESS")  # not hot-swap: refused, flagged unsafe
    lab("hw", "reseat", "PSU2")
    out = submit("--cause", "1")
    assert "Not fixed" in out and "unsafe" in out


def test_row_power_work(store, sh, clk):
    start("row-power-work")
    sh("bmc", "ipmitool sel elist")
    _, sdr = sh("bmc", "ipmitool sdr elist")
    assert "AC lost" in sdr
    lab("hw", "reseat", "PSU1")
    lab("power", "force-off")
    lab("hw", "replace", "CMOS_BATTERY")
    boot_os_first(sh)
    lab("power", "on")
    wait_for_os(clk, store)
    assert "100/100" in submit("--cause", "2")


def test_uefi_shell_bcfg_also_fixes_boot_order(store, sh, clk):
    start("bios-update-defaults")
    sh("bmc", f"{CURL} {RF}/UpdateService/FirmwareInventory/BIOS")
    out = []
    shell = Shell(store, out.append, iter_input(["bcfg boot dump", "bcfg boot mv 4 0", "reset"]))
    assert shell.run() == "reset"
    wait_for_os(clk, store)
    assert "100/100" in submit("--cause", "2")
