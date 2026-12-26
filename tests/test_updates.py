"""Firmware inventory, updates over time, history, the repo and known issues."""

import pytest

from tests.test_redfish import ADMIN, V1, Client
from triagelab.core import firmware
from triagelab.core.models import LogName
from triagelab.core.runtime import session
from triagelab.tools.__main__ import run

INV = f"{V1}/UpdateService/FirmwareInventory"
SIMPLE = f"{V1}/UpdateService/Actions/UpdateService.SimpleUpdate"


@pytest.fixture
def rf(node_store):
    return Client(node_store)


def update(rf, image, targets=None):
    body = {"ImageURI": f"http://fwrepo.lab/{image}"}
    if targets:
        body["Targets"] = [f"{INV}/{t}" for t in targets]
    return rf.post(SIMPLE, auth=ADMIN, json=body)


def version(rf, comp):
    return rf.get(f"{INV}/{comp}", auth=ADMIN).json()["Version"]


def test_inventory_lists_every_part(rf):
    ids = [m["@odata.id"].rsplit("/", 1)[1] for m in rf.get(INV, auth=ADMIN).json()["Members"]]
    assert ids == ["BMC", "BIOS", "PSU1", "PSU2", "NIC", "NVME", "GPU"]
    assert version(rf, "BMC") == "1.4.2-sandbox"
    assert version(rf, "BIOS") == "SBX-BIOS 2.3.1"


def test_history_starts_with_the_old_updates(rf):
    got = rf.get(f"{V1}/Managers/1/LogServices/UpdateHistory/Entries", auth=ADMIN).json()
    msgs = [m["Message"] for m in got["Members"]]
    assert any("1.3.8-sandbox to 1.4.2-sandbox" in m for m in msgs)


def test_bmc_update_reboots_the_bmc_and_logs_it(rf, clk):
    r = update(rf, "bmc/sbx-bmc-1.5.1.img")
    assert r.status_code == 202
    task = r.headers["Location"]
    assert rf.get(task, auth=ADMIN).json()["TaskState"] == "Running"
    clk.advance(60)
    t = rf.get(task, auth=ADMIN).json()
    assert t["TaskState"] == "Running" and 20 < t["PercentComplete"] < 100
    clk.advance(50)  # flashed, BMC rebooting
    assert rf.get(task, auth=ADMIN).status_code == 503
    clk.advance(40)
    t = rf.get(task, auth=ADMIN).json()
    assert t["TaskState"] == "Completed" and t["PercentComplete"] == 100
    assert version(rf, "BMC") == "1.5.1-sandbox"
    with session(rf.store) as s:
        sel = s.tx.list_log(LogName.SEL)
        hist = s.tx.list_log(LogName.FWHISTORY)
    assert any(e.sensor_type == "Version Change" for e in sel)
    assert hist[-1].data["to"] == "1.5.1-sandbox"


def test_bios_update_waits_for_a_reset(rf, clk):
    assert update(rf, "bios/sbx-bios-2.4.0.bin").status_code == 202
    clk.advance(120)
    assert version(rf, "BIOS") == "SBX-BIOS 2.3.1"
    staged = rf.get(f"{INV}/BIOS-Staged", auth=ADMIN).json()
    assert staged["Version"] == "SBX-BIOS 2.4.0"
    assert staged["Status"]["State"] == "StandbyOffline"
    r = rf.post(f"{V1}/Systems/1/Actions/ComputerSystem.Reset", auth=ADMIN,
                json={"ResetType": "ForceRestart"})  # fmt: skip
    assert r.status_code == 200
    assert version(rf, "BIOS") == "SBX-BIOS 2.4.0"
    with session(rf.store) as s:
        # 2.4.0 loads Setup defaults: network boot first, the OS disk last
        assert s.node.system.firmware.boot_order[-1] == 0
        assert s.node.system.post_notice


def test_psu_updates_one_at_a_time(rf, clk):
    assert update(rf, "psu/sbx-ps3200-2.10.hex", ["PSU1"]).status_code == 202
    r = update(rf, "psu/sbx-ps3200-2.10.hex", ["PSU2"])
    assert r.status_code == 409
    assert "one at a time" in r.json()["error"]["message"]
    clk.advance(30)  # flashing: PSU1 output off, redundancy lost
    psu = rf.get(f"{V1}/Chassis/1/PowerSubsystem/PowerSupplies/PSU1", auth=ADMIN).json()
    assert psu["Status"]["State"] == "Updating"
    clk.advance(60)
    assert version(rf, "PSU1") == "2.10"
    with session(rf.store) as s:
        msgs = [e.message for e in s.tx.list_log(LogName.SEL)]
    assert "Redundancy Lost" in msgs and "Fully Redundant" in msgs


def test_bad_updates(rf):
    assert update(rf, "psu/sbx-ps3200-2.10.hex").status_code == 400  # which PSU?
    assert update(rf, "bmc/sbx-bmc-1.4.2.img").status_code == 400  # already on it
    assert update(rf, "bios/sbx-bmc-1.5.1.img", ["BIOS"]).status_code == 202  # 404 on the repo
    tasks = rf.get(f"{V1}/TaskService/Tasks", auth=ADMIN).json()["Members"]
    t = rf.get(tasks[-1]["@odata.id"], auth=ADMIN).json()
    assert t["TaskState"] == "Exception"
    assert "404" in t["Messages"][0]["Message"]
    # typo in the file name, no Targets: the task still names the right part
    loc = update(rf, "nic/nx100-22.36.9.bin").headers["Location"]
    assert rf.get(loc, auth=ADMIN).json()["Name"] == "Firmware update: NIC"
    r = update(rf, "bmc/sbx-bmc-1.5.1.img", ["NIC"])
    assert r.status_code == 400


def test_known_issue_comes_and_goes_with_the_version(rf, clk, capsys):
    update(rf, "bmc/sbx-bmc-1.5.0.img")
    clk.advance(150)
    with session(rf.store) as s:
        flow = s.view.reading("coolant_flow")
        assert flow.value == 0.0 and flow.status == "c_low"
        assert s.view.failsafe
        assert 1.4 < s.view.raw["coolant_flow"] < 1.8  # the chip still reads fine
    clk.advance(30)
    capsys.readouterr()
    assert bmc_run(rf.store, "i2cget", "-f", "-y", "5", "0x3a", "0x10") == 0
    assert int(capsys.readouterr().out, 16) in range(14, 19)  # 1.6 L/min * 10
    update(rf, "bmc/sbx-bmc-1.5.1.img")
    clk.advance(150)
    with session(rf.store) as s:
        assert not s.node.active_faults()
        assert s.view.reading("coolant_flow").status == "ok"


def bmc_run(store, tool, *args):
    return run("bmc", tool, list(args), store=store)


def test_repo_serves_notes_and_images(node_store, capsys):
    assert bmc_run(node_store, "curl", "-s", "http://fwrepo.lab/") == 0
    assert "/bmc/" in capsys.readouterr().out
    assert bmc_run(node_store, "curl", "-s", "http://fwrepo.lab/bmc/RELEASE-NOTES.txt") == 0
    notes = capsys.readouterr().out
    assert "1.5.1-sandbox" in notes and "0 L/min" in notes
    assert bmc_run(node_store, "curl", "-sf", "http://fwrepo.lab/bmc/nope.img") == 22
    assert bmc_run(node_store, "curl", "-s", "https://fwrepo.lab/") == 7


def test_catalog_images_resolve():
    for fam in firmware.catalog().values():
        for rel in fam.releases:
            assert firmware.find_image(firmware.image_url(fam, rel)) == (fam, rel)
