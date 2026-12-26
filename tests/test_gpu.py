"""GPUs and HBM: the tools, the faults, and the GPU tickets end to end."""

import json

from tests.test_scenarios import lab, start, submit, wait_for_os
from triagelab.core import actions, faults
from triagelab.core.baseline import initialize
from triagelab.core.runtime import session

RF = "https://localhost/redfish/v1"
CURL = "curl -sk -u admin:admin"


def rf(sh, path):
    code, out = sh("bmc", f"{CURL} {RF}{path}")
    assert code == 0, out
    return json.loads(out)


def inject(store, ftype, target, **params):
    with session(store) as s:
        faults.inject(s.node, ftype, target, s.now, params)


# healthy node


def test_four_gpus_healthy(sh, node_store):
    code, out = sh("host", "sbxgpu")
    assert code == 0, out
    for i, bus in enumerate(("1a:00.0", "3d:00.0", "9b:00.0", "bc:00.0")):
        assert f"  {i}  {bus}" in out
    assert out.count("busy") == 4
    assert "Job 48211 (train.py) on GPUs 0,1,2,3: running" in out
    _, lspci = sh("host", "lspci")
    assert lspci.count("3D controller: Sandbox Devices SX-40 Accelerator") == 4
    _, dmesg = sh("host", "dmesg")
    assert "GPU2: SX-40 Accelerator, 96 GB HBM3, firmware 1.8.2, PCIe 32 GT/s x16" in dmesg


def test_gpu_seen_from_both_sides(sh, node_store):
    _, sdr = sh("bmc", "ipmitool sdr elist")
    for i in range(4):
        assert f"GPU{i} Temp" in sdr and f"GPU{i} HBM Temp" in sdr and f"GPU{i} Power" in sdr
    _, det = sh("bmc", "i2cdetect -y 7")
    row = next(ln for ln in det.splitlines() if ln.startswith("40:"))
    assert row.split()[5:9] == ["UU"] * 4  # 0x44-0x47, claimed by the BMC's driver
    _, temp = sh("bmc", "i2cget -f -y 7 0x46 0x00")
    assert 45 < int(temp, 16) < 65
    code, out = sh("bmc", "sbxgpu")
    assert code == 127  # host tool, not on the BMC


def test_sbxgpu_query_topo_and_help(sh, node_store):
    _, q = sh("host", "sbxgpu -q -i 1")
    assert "GPU 1: Sandbox SX-40 Accelerator" in q
    assert "Rows remapped (CE) : 2" in q and "Lifetime           : 41 correctable" in q
    assert "Current            : 32 GT/s x16" in q
    _, topo = sh("host", "sbxgpu topo")
    assert "GPU0    X      GX4" in topo and "CPU1" in topo
    _, help_ = sh("host", "sbxgpu -h")
    assert "sbxgpu reset -i N" in help_
    code, out = sh("host", "sbxgpu -q -i 7")
    assert code == 1 and "no GPU 7" in out


def test_redfish_gpus_and_hbm(sh, node_store):
    procs = rf(sh, "/Systems/1/Processors")
    ids = [m["@odata.id"].rsplit("/", 1)[1] for m in procs["Members"]]
    assert ids == ["CPU0", "CPU1", "GPU0", "GPU1", "GPU2", "GPU3"]
    gpu = rf(sh, "/Systems/1/Processors/GPU2")
    assert gpu["ProcessorType"] == "GPU" and gpu["Status"]["Health"] == "OK"
    assert gpu["ProcessorMemory"][0]["MemoryType"] == "HBM3"
    m = rf(sh, "/Systems/1/Memory/GPU1_HBM/MemoryMetrics")
    assert m["Oem"]["Sandbox"]["RowRemapping"]["CorrectableRows"] == 2
    inv = rf(sh, "/UpdateService/FirmwareInventory/GPU")
    assert inv["Version"] == "1.8.2" and len(inv["RelatedItem"]) == 4


# faults


def test_gpu_off_bus_host_loses_it_bmc_still_sees_it(sh, node_store, clk):
    inject(node_store, "gpu_off_bus", "GPU2", drop_after_s=60)
    clk.advance(90)
    _, out = sh("host", "sbxgpu")
    assert "LOST (not responding on PCIe)" in out and "GPU2 was lost" in out
    _, lspci = sh("host", "lspci -s 9b:00.0")
    assert "(rev ff)" in lspci
    _, dmesg = sh("host", "dmesg")
    assert "GPU2: GPU has fallen off the bus" in dmesg
    _, sdr = sh("bmc", "ipmitool sdr elist")
    line = next(ln for ln in sdr.splitlines() if ln.startswith("GPU2 Temp"))
    assert "ok" in line  # the BMC still reads it over i2c-7
    code, out = sh("host", "sbxgpu reset -i 2")
    assert code == 1 and "isn't answering on PCIe" in out
    gpu = rf(sh, "/Systems/1/Processors/GPU2")
    assert gpu["Status"]["State"] == "UnavailableOffline"


def test_row_remap_needs_reset_then_clears(sh, node_store, clk):
    inject(node_store, "hbm_row_remap", "GPU3", ue_after_s=30)
    clk.advance(60)
    _, out = sh("host", "sbxgpu")
    assert "pending" in out and "RESET NEEDED" in out
    _, sel = sh("bmc", "ipmitool sel elist")
    assert "GPU3 HBM" in sel and "Uncorrectable ECC" in sel
    _, raw = sh("bmc", "i2cget -f -y 7 0x47 0x10")
    assert int(raw, 16) & 0x04  # remap pending bit
    code, out = sh("host", "sbxgpu reset -i 3")
    assert code == 0 and "Pending row remap applied" in out
    clk.advance(10)
    _, q = sh("host", "sbxgpu -q -i 3")
    assert "Pending            : no" in q and "Rows remapped (UE) : 1" in q
    with session(node_store) as s:
        assert not s.node.active_faults()


def test_reboot_applies_pending_remap_too(node_store, clk):
    inject(node_store, "hbm_row_remap", "GPU0", ue_after_s=10)
    clk.advance(30)
    with session(node_store) as s:
        actions.reset_system(s.tx, s.node, s.now, "ForceRestart")
    wait_for_os(clk, node_store)
    with session(node_store) as s:
        assert not s.node.active_faults()
        assert s.node.system.gpu("GPU0").remapped_ue == 1


def test_remap_failure_survives_resets(sh, node_store, clk):
    inject(node_store, "hbm_remap_failure", "GPU0", ue_after_s=10, ue_every_s=120)
    clk.advance(30)
    code, out = sh("host", "sbxgpu reset -i 0")
    assert "Row remapping failed" in out
    clk.advance(200)
    _, q = sh("host", "sbxgpu -q -i 0")
    assert "Remapping failure  : yes" in q and "RESET NEEDED" in q
    m = rf(sh, "/Systems/1/Memory/GPU0_HBM/MemoryMetrics")
    assert m["HealthData"]["AlarmTrips"]["SpareBlock"] is True


def test_clogged_gpu_plate_slows_one_gpu(sh, node_store, clk):
    inject(node_store, "coolant_flow_low", "GPU1_PLATE")
    clk.advance(1800)
    _, out = sh("host", "sbxgpu")
    rows = {ln.split()[0]: ln for ln in out.splitlines() if ln[:3].strip().isdigit()}
    assert "SLOWDOWN" in rows["1"] and "1155 MHz" in rows["1"]
    assert "SLOWDOWN" not in rows["0"] + rows["2"] + rows["3"]
    _, sel = sh("bmc", "ipmitool sel elist")
    # hysteresis: crossing the line once, not flapping on it
    assert sel.count("GPU1 Temp | Upper Critical going high (") == 1


def test_gpu_firmware_bug_trains_every_link_at_gen4(store, clk):
    initialize(store)
    with session(store) as s:
        from triagelab.core import firmware

        firmware.set_version(s.tx, s.node, s.now, "GPU", "1.9.0", "test")
        actions.reset_system(s.tx, s.node, s.now, "ForceRestart")
    wait_for_os(clk, store)
    with session(store) as s:
        speeds = {d.slot: d.link.sta_speed_gts for d in s.view.node.pcie.devices
                  if d.driver == "sbxgpu"}  # fmt: skip
    assert set(speeds.values()) == {16.0}


def test_gpu_parts_in_hw_and_map(node_store):
    r = lab("hw", "parts")
    assert "GPU2" in r.output and "GPU2_PLATE" in r.output
    r = lab("map", "GPU2")
    assert r.exit_code == 0 and "i2c" in r.output.lower() and "sbxgpu -q -i 2" in r.output
    r = lab("map", "GPU2_PLATE")
    assert r.exit_code == 0 and "slowdown" in r.output
    r = lab("map", "HBM")
    assert r.exit_code == 0 and "remap" in r.output.lower()


# the tickets


def test_gpu_slow_clean(store, sh, clk):
    start("gpu-slow")
    sh("host", "sbxgpu")
    sh("bmc", "ipmitool sdr type 'Cooling Device'")
    lab("power", "off")
    lab("hw", "replace", "GPU1_PLATE")
    lab("power", "on")
    wait_for_os(clk, store)
    assert "100/100" in submit("--cause", "2")


def test_gpu_slow_replacing_the_gpu_doesnt_help(store, sh, clk):
    start("gpu-slow")
    sh("host", "sbxgpu")
    sh("bmc", "ipmitool sdr elist")
    lab("power", "off")
    lab("hw", "replace", "GPU1")
    lab("power", "on")
    wait_for_os(clk, store)
    out = submit("--cause", "3")
    assert "Not fixed" in out and "replace GPU1 didn't fix anything" in out


def test_gpu_missing_clean(store, sh, clk):
    start("gpu-missing")
    _, out = sh("host", "sbxgpu")
    assert "LOST" in out
    sh("host", "dmesg")
    lab("power", "off")
    lab("hw", "reseat", "GPU2")
    lab("power", "on")
    wait_for_os(clk, store)
    clk.advance(1800)  # past the point where it used to drop
    _, out = sh("host", "sbxgpu")
    assert "LOST" not in out
    assert "100/100" in submit("--cause", "2")


def test_hbm_remap_clean_no_downtime(store, sh, clk):
    start("hbm-remap")
    _, q = sh("host", "sbxgpu -q -i 3")
    assert "Pending            : yes" in q and "Remapping failure  : no" in q
    sh("host", "dmesg")
    sh("host", "sbxgpu reset -i 3")
    assert "100/100" in submit("--cause", "2")


def test_hbm_remap_reboot_costs_downtime(store, sh, clk):
    start("hbm-remap")
    sh("host", "sbxgpu -q -i 3")
    sh("host", "dmesg")
    lab("power", "restart")
    wait_for_os(clk, store)
    out = submit("--cause", "2")
    assert "took the host down" in out
    assert "Not fixed" not in out


def test_hbm_remap_replacing_is_pricier(store, sh, clk):
    start("hbm-remap")
    sh("host", "sbxgpu -q -i 3")
    sh("host", "dmesg")
    lab("power", "off")
    lab("hw", "replace", "GPU3")
    lab("power", "on")
    wait_for_os(clk, store)
    out = submit("--cause", "1")
    assert "a reset of GPU3 would have done it cheaper" in out
    assert "wrong root cause" in out


def test_hbm_remap_fail_clean(store, sh, clk):
    start("hbm-remap-fail")
    _, q = sh("host", "sbxgpu -q -i 0")
    assert "Remapping failure  : yes" in q
    sh("host", "dmesg")
    lab("power", "off")
    lab("hw", "replace", "GPU0")
    lab("power", "on")
    wait_for_os(clk, store)
    clk.advance(1800)
    _, out = sh("host", "sbxgpu")
    assert "RESET NEEDED" not in out
    assert "100/100" in submit("--cause", "2")


def test_hbm_remap_fail_gpu_reset_and_gpu1_dont_fix_it(store, sh, clk):
    start("hbm-remap-fail")
    sh("host", "sbxgpu -q -i 0")
    sh("host", "dmesg")
    sh("host", "sbxgpu reset -i 0")
    lab("power", "off")
    lab("hw", "replace", "GPU1")
    lab("power", "on")
    wait_for_os(clk, store)
    out = submit("--cause", "4")
    assert "Not fixed" in out and "replace GPU1 didn't fix anything" in out
    assert "reset of GPU0" not in out  # a reset that didn't help isn't a wasted part


def test_gpu_fw_gen4_clean(store, sh, clk):
    start("gpu-fw-gen4")
    _, out = sh("host", "lspci -vv -s 1a:00.0")
    assert "Speed 16GT/s (downgraded)" in out
    _, hist = sh("bmc", f"{CURL} {RF}/Managers/1/LogServices/UpdateHistory/Entries")
    assert "1.9.0" in hist
    _, notes = sh("bmc", "curl -s http://fwrepo.lab/gpu/RELEASE-NOTES.txt")
    assert "Gen4" in notes
    code, out = sh("bmc", f"{CURL} -X POST -H 'Content-Type: application/json' "
                          "-d '{\"ImageURI\": \"http://fwrepo.lab/gpu/sx40-1.9.1.fw\"}' "
                          f"{RF}/UpdateService/Actions/UpdateService.SimpleUpdate")  # fmt: skip
    assert code == 0, out
    clk.advance(200)
    lab("power", "restart")
    wait_for_os(clk, store)
    _, out = sh("host", "lspci -vv -s 1a:00.0")
    assert "Speed 32GT/s, Width x16" in out
    assert "100/100" in submit("--cause", "2")
