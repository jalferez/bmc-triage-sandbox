import json

import pytest
from typer.testing import CliRunner

from triagelab.cli.main import app
from triagelab.console.uefishell import Shell
from triagelab.core import clock, scenarios
from triagelab.core.runtime import session

runner = CliRunner()


def lab(*args, input=None):
    return runner.invoke(app, list(args), input=input)


def start(name):
    r = lab("scenario", "start", name, "-y")
    assert r.exit_code == 0, r.output
    return r


def wait_for_os(clk, store, limit=120):
    for _ in range(limit // 5):
        clk.advance(5)
        with session(store) as s:
            if s.view.host_up:
                return
    raise AssertionError("host never came up")


def submit(*extra):
    r = lab("scenario", "submit", *extra)
    assert r.exit_code == 0, r.output
    return " ".join(r.output.split())  # rich wraps long lines


def last_score(store, sid):
    with store.transaction() as tx:
        return scenarios.scores(tx)[sid]["last"]


# loading


def test_builtin_scenarios_load_and_are_broken(store):
    all_ = scenarios.builtin()
    assert len(all_) >= 5
    assert len({s.id for s in all_}) == len(all_)
    for sc in all_:
        assert sc.hints and sc.brief and sc.root_cause
        scenarios.start(store, sc, clock.now())
        with session(store) as s:
            assert scenarios.health(sc, s.node, s.view), f"{sc.id} starts out healthy"
            assert s.tx.get_meta(scenarios.ACTIVE) == sc.id


def test_durations():
    assert scenarios.parse_duration(90) == 90
    assert scenarios.parse_duration("45s") == 45
    assert scenarios.parse_duration("10m") == 600
    assert scenarios.parse_duration("1h30m") == 5400
    with pytest.raises(ValueError):
        scenarios.parse_duration("soon")


def test_bad_scenario_files(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        "id: x\ntitle: x\nbrief: x\nelapsed: 1m\nevents:\n  - at: 5m\n    power: cycle\n"
    )
    with pytest.raises(scenarios.ScenarioError, match="after elapsed"):
        scenarios.find(str(bad))
    bad.write_text("id: x\ntitle: x\nbrief: x\nevents:\n  - power: cycle\n    delete: fs0:\\a\n")
    with pytest.raises(scenarios.ScenarioError, match="exactly one"):
        scenarios.find(str(bad))
    with pytest.raises(scenarios.ScenarioError, match="no scenario"):
        scenarios.find("nope")


def test_custom_scenario_from_file(store, tmp_path, sh, clk):
    f = tmp_path / "mine.yaml"
    f.write_text(
        "id: mine\ntitle: My own\nbrief: SLOT3 is slow\nelapsed: 10m\n"
        "events:\n  - at: 1m\n    fault: {type: pcie_link_degrade, target: SLOT3}\n"
        "hints: [look at lspci]\n"
    )
    r = lab("scenario", "start", str(f), "-y")
    assert r.exit_code == 0, r.output
    assert "SLOT3 is slow" in r.output
    lab("power", "force-off")
    lab("hw", "reseat", "SLOT3")
    lab("power", "on")
    wait_for_os(clk, store)
    out = submit()
    assert "Clean fix" in out


# the audit trail


def test_evidence_classifier():
    ev = scenarios.evidence_of
    assert ev("bmc", "ipmitool sel elist") == {"sel"}
    assert ev("host", "ipmitool -I lanplus -H 192.0.2.10 -U admin -P admin sel list") == {"sel"}
    assert ev("bmc", "ipmitool sel info") == set()
    assert ev("bmc", "ipmitool sdr type 'Cooling Device'") == {"sensors"}
    assert ev("host", "lspci -vv") == {"pcie"}
    assert ev("bmc", "i2cdetect -y 3") == {"i2c"}
    assert ev("host-fw", "uefi> pci") == {"firmware", "pcie"}
    assert ev("lab", "lab hw reseat SLOT2") == set()
    assert scenarios.is_sel_clear("bmc", "ipmitool sel clear")
    assert not scenarios.is_sel_clear("bmc", "ipmitool sel list")
    assert scenarios.is_spoiler("lab", "lab fault list")


# playing


def test_nic_clean_run_scores_100(store, sh, clk):
    r = start("nic-x8")
    assert "TICKET" in r.output
    code, out = sh("host", "lspci -vv")
    assert "Width x8 (downgraded)" in out
    assert lab("power", "off").exit_code == 0
    clk.advance(30)
    assert "Reseated SLOT2" in lab("hw", "reseat", "SLOT2").output
    lab("power", "on")
    wait_for_os(clk, store)
    out = submit("--cause", "2")
    assert "Clean fix: 100/100" in out
    assert "right" in out
    assert lab("status").output.count("none") >= 1  # scenario ended


def test_nic_messy_run_loses_points(store, sh, clk):
    start("nic-x8")
    r = lab("hw", "reseat", "SLOT2")  # host still on
    assert "Refused" in r.output
    lab("power", "force-off")
    lab("hw", "replace", "SLOT1")  # wrong card, and no evidence yet
    lab("hw", "replace", "SLOT2")  # works, but a reseat would have done
    lab("power", "on")
    wait_for_os(clk, store)
    out = submit("--cause", "1")
    assert "-10" in out and "unsafe" in out
    assert "replace SLOT1 didn't fix anything" in out
    assert "reseat SLOT2 would have done it cheaper" in out
    assert "didn't look at PCIe" in out
    assert "wrong root cause" in out
    # 100 - 10 unsafe - 10 wrong part - 5 cheaper - 5 evidence - 15 cause
    assert last_score(store, "nic-x8") == 55


def test_not_fixed_and_sel_cleared_first(store, sh, clk):
    start("leak-overnight")
    sh("bmc", "ipmitool sel clear")
    sh("bmc", "ipmitool sel elist")
    out = submit("--cause", "3")
    assert "Not fixed" in out
    assert "cleared the SEL before reading it" in out
    assert "host is powered off" in out
    assert last_score(store, "leak-overnight") == 100 - 50 - 15 - 5  # no sensors either


def test_leak_overnight_proper(store, sh, clk):
    start("leak-overnight")
    code, out = sh("bmc", "ipmitool sel elist")
    assert "power off by leak response" in out
    sh("bmc", "ipmitool sdr type 'Cooling Device'")
    r = lab("power", "on")
    assert r.exit_code == 1  # still wet
    lab("hw", "replace", "CPU0_PLATE")
    assert lab("power", "on").exit_code == 0
    r = lab("scenario", "submit")
    assert "still booting" in r.output
    wait_for_os(clk, store)
    out = submit("--cause", "3")
    assert "100/100" in out


def test_false_leak_reseat_harness(store, sh, clk):
    start("false-leak")
    sh("bmc", "ipmitool sel list")
    sh("bmc", "ipmitool sdr elist")
    lab("hw", "replace", "CPU1_PLATE")  # the classic wrong guess
    lab("hw", "reseat", "LEAK_HARNESS")
    lab("power", "on")
    wait_for_os(clk, store)
    out = submit("--cause", "2")
    assert "replace CPU1_PLATE didn't fix anything" in out
    assert last_score(store, "false-leak") == 90


def test_inlet_sensor(store, sh, clk):
    start("inlet-sensor")
    code, out = sh("bmc", "journalctl")
    assert "failsafe" in out.lower()
    sh("bmc", "ipmitool sdr elist")
    sh("bmc", "i2cdetect -y 3")
    lab("power", "off")
    clk.advance(30)
    lab("hw", "replace", "FRONT_IO_BOARD")
    lab("power", "on")
    wait_for_os(clk, store)
    assert "100/100" in submit("--cause", "2")


def test_mem_train(store, sh, clk):
    start("mem-train")
    code, out = sh("bmc", "ipmitool sel elist")
    assert "CPU1_MEM1" in out
    assert "CPU1_MEM1" not in lab("hw", "parts").output  # soldered, not a part
    lab("power", "force-off")
    lab("power", "ac-cycle")
    clk.advance(120)
    lab("power", "on")
    wait_for_os(clk, store)
    assert "100/100" in submit("--cause", "3")


def test_mem_train_module_swap_works_but_costs_more(store, sh, clk):
    start("mem-train")
    sh("bmc", "ipmitool sel elist")
    lab("power", "force-off")
    lab("hw", "replace", "CPU1_MODULE")
    lab("power", "on")
    wait_for_os(clk, store)
    out = submit("--cause", "3")
    assert "an AC power cycle would have done it cheaper" in out


def test_no_boot_fixed_from_uefi_shell(store, sh, clk):
    start("no-boot")
    with session(store) as s:
        assert s.view.fw_stop == "shell"
    out = []
    shell = Shell(
        store,
        out.append,
        iter_input(
            [
                "map",
                "bcfg boot dump -v",
                "cp fs0:\\EFI\\BOOT\\BOOTX64.EFI fs0:\\EFI\\sandbox\\shimx64.efi",
                "reset",
            ]
        ),
    )
    assert shell.run() == "reset"
    wait_for_os(clk, store)
    assert "100/100" in submit("--cause", "2")


def test_no_boot_one_off_boot_is_not_enough(store, sh, clk):
    start("no-boot")
    shell = Shell(store, lambda x: None, iter_input(["fs0:\\EFI\\BOOT\\BOOTX64.EFI"]))
    assert shell.run() == "os"
    wait_for_os(clk, store)
    out = submit("--cause", "2")
    assert "Not fixed" in out and "normal boot" in out


def test_warm_cpu1_wrong_guess_first(store, sh, clk):
    start("warm-cpu1")
    sh("bmc", "ipmitool sensor")
    sh("bmc", "journalctl -p warning")
    lab("power", "off")
    clk.advance(30)
    lab("hw", "reseat", "REAR_QD")
    lab("hw", "replace", "CPU1_PLATE")
    lab("power", "on")
    wait_for_os(clk, store)
    out = submit("--cause", "3")
    assert "reseat REAR_QD didn't fix anything" in out
    assert last_score(store, "warm-cpu1") == 90


# hints, spoilers, abandon, scores


def test_hints_and_spoilers_cost_points(store, sh, clk):
    start("inlet-sensor")
    r = lab("scenario", "hint")
    assert "Hint 1/3" in r.output
    lab("scenario", "hint")
    assert "2/3 hints" in lab("scenario", "status").output
    r = lab("fault", "list", input="n\n")
    assert r.exit_code == 1 and "inlet" not in r.output.lower().split("go ahead")[-1]
    r = lab("fault", "list", input="y\n")
    assert "i2c_device_dead" in r.output
    out = submit("--cause", "2")
    assert "used 2 hints" in out and "dev commands" in out
    # not fixed -50, hints -10, spoiler -25, no evidence -10
    assert last_score(store, "inlet-sensor") == 5


def test_abandon_shows_answer_and_keeps_node(store, sh, clk):
    start("mem-train")
    r = lab("scenario", "abandon", "-y")
    assert "CPU1_MEM1" in r.output and "replace:CPU1_MODULE" in r.output
    assert lab("scenario", "hint").exit_code == 1  # nothing running
    with session(store) as s:
        assert s.node.active_faults()


def test_scores_survive_reset_and_show_in_list(store, sh, clk):
    start("mem-train")
    submit("--cause", "1", "--force")
    assert lab("reset", "-y").exit_code == 0
    r = lab("scenario", "list")
    assert "mem-train" in r.output
    with store.transaction() as tx:
        assert "mem-train" in json.loads(tx.get_meta("scores"))


def test_scenario_commands_need_a_scenario(store, sh):
    lab("init")
    for cmd in ("status", "hint", "submit"):
        r = lab("scenario", cmd)
        assert r.exit_code == 1 and "No scenario running" in r.output


def iter_input(lines):
    it = iter(lines)

    def _inp(prompt=""):
        try:
            return next(it)
        except StopIteration:
            raise EOFError from None

    return _inp


def test_submit_asks_for_root_cause(store, sh, clk):
    start("mem-train")
    r = lab("scenario", "submit", input="9\n3\n")
    assert r.exit_code == 0, r.output
    assert "Pick a number from 1 to 4" in r.output
    assert "Root cause: right" in r.output


def test_tutorial_walkthrough(store, sh, clk):
    r = start("first-ticket")
    assert "lab scenario commands" in r.output
    # the steps from docs/TUTORIAL.md
    assert "Inlet Temp" in sh("bmc", "ipmitool sel elist")[1]
    assert "no reading" in sh("bmc", "ipmitool sdr elist")[1]
    sh("bmc", "ipmitool sensor")
    sh("bmc", "ipmitool chassis status")
    assert "failsafe" in sh("bmc", "journalctl")[1]
    assert "--" in sh("bmc", "i2cdetect -y 3")[1]
    assert "Width x8 (downgraded)" in sh("host", "lspci -vv -s 3b:00.0")[1]
    sh("host", "dmesg --level=err,warn")
    hint = lab("scenario", "hint").output
    assert "Hint 1/5" in hint and "points" not in hint
    parts = " ".join(lab("hw", "parts").output.split())
    assert "inlet temp chip (i2c 3:0x48)" in parts
    assert "(PCIe 3b:00)" in parts
    lab("power", "off")
    assert "Off" in lab("power", "status").output
    lab("hw", "reseat", "SLOT2")
    lab("hw", "replace", "FRONT_IO_BOARD")
    lab("power", "on")
    wait_for_os(clk, store)
    assert "Width x16" in sh("host", "lspci -vv -s 3b:00.0")[1]
    out = submit("--cause", "2")
    assert "100/100" in out  # hints are free here


def test_commands_cheat_sheet(store):
    out = lab("scenario", "commands").output
    for cmd in (
        "lab hw replace",
        "lab power status",
        "ipmitool sel elist",
        "lspci -vv",
        "admin / admin",
        "host / host",
    ):
        assert cmd in out


# real-world failure patterns


def test_psu_redundancy_hot_fix(store, sh, clk):
    start("psu-redundancy")
    out = sh("bmc", "ipmitool sel elist")[1]
    assert "Power Supply AC lost" in out and "Redundancy Lost" in out
    sdr = sh("bmc", "ipmitool sdr elist")[1]
    assert "PSU2 Vin" in sdr and "0.00 Volts" in sdr
    assert "STATUS_WORD=0x2848" in sh("bmc", "journalctl")[1]
    assert "0x2848" in sh("bmc", "i2cget -y -f 1 0x59 0x79 w")[1]
    lab("hw", "reseat", "PSU2")  # hot-swap, host stays up
    clk.advance(10)
    out = sh("bmc", "ipmitool sdr elist")[1]
    assert "Fully Redundant" in out
    assert "100/100" in submit("--cause", "2")


def test_psu_redundancy_downtime_costs_points(store, sh, clk):
    start("psu-redundancy")
    sh("bmc", "ipmitool sel elist")
    sh("bmc", "ipmitool sdr elist")
    lab("power", "off")
    lab("hw", "replace", "PSU2")
    lab("power", "on")
    wait_for_os(clk, store)
    out = submit("--cause", "2")
    assert "took the host down" in out and "reseat PSU2 would have done it cheaper" in out
    assert last_score(store, "psu-redundancy") == 85


def test_ecc_reboot(store, sh, clk):
    start("ecc-reboot")
    sel = sh("bmc", "ipmitool sel elist")[1]
    for text in (
        "Correctable ECC logging limit reached",
        "Uncorrectable ECC",
        "Run-time critical stop",
        "Watchdog 2 OS Watchdog | Hard reset",
    ):
        assert text in sel, text
    assert "Hard reset" not in sel.split("Uncorrectable ECC")[0]  # in the right order
    dm = sh("host", "dmesg")[1]
    assert "BERT: Error records from previous boot" in dm
    assert "multi-bit ECC" in dm
    assert "Kernel panic" not in dm  # gone with the old boot
    assert "CE CPU0_MEM2 on CPU0_MEM2" in dm
    assert "CPU0_MEM2" in sh("host", "edac-util")[1]
    assert "CPU0_MEM0-3" in " ".join(lab("hw", "parts").output.split())
    lab("power", "off")
    clk.advance(30)
    lab("hw", "replace", "CPU0_MODULE")
    lab("power", "on")
    wait_for_os(clk, store)
    clk.advance(600)
    assert "No errors to report" in sh("host", "edac-util")[1]
    assert "100/100" in submit("--cause", "3")


def test_ecc_reseat_doesnt_help(store, sh, clk):
    start("ecc-reboot")
    sh("bmc", "ipmitool sel elist")
    lab("power", "off")
    lab("power", "ac-cycle")
    clk.advance(120)
    lab("power", "on")
    wait_for_os(clk, store)
    clk.advance(300)
    assert "Corrected Errors" in sh("host", "edac-util")[1]
    out = submit("--cause", "3")
    assert "Not fixed" in out and "an AC power cycle didn't fix anything" in out


def test_nvme_readonly(store, sh, clk):
    start("nvme-readonly")
    dm = sh("host", "dmesg")[1]
    assert "CSTS=0xffffffff" in dm and "Remounting filesystem read-only" in dm
    assert "(rev ff)" in sh("host", "lspci")[1]
    assert "Unknown header type 7f" in sh("host", "lspci -vv -s 5e:00.0")[1]
    assert "Width x0" in sh("host", "lspci -vv -s 5d:00.0")[1]
    assert "nvme0n1" not in sh("host", "lsblk")[1]
    assert "/dev/nvme0n1" not in sh("host", "nvme list")[1]
    assert "NVMe0 Temp       | 0Bh | ns" in sh("bmc", "ipmitool sdr elist")[1]
    # a reboot brings it back for a while
    lab("power", "cycle")
    wait_for_os(clk, store)
    assert "/dev/nvme0n1" in sh("host", "nvme list")[1]
    assert "media_errors" in sh("host", "nvme smart-log /dev/nvme0")[1]
    clk.advance(1800)
    assert "(rev ff)" in sh("host", "lspci")[1]
    # the fix
    lab("power", "force-off")
    lab("hw", "reseat", "SLOT1")
    lab("power", "on")
    wait_for_os(clk, store)
    clk.advance(2400)
    assert "(rev ff)" not in sh("host", "lspci")[1]
    assert "100/100" in submit("--cause", "3")
