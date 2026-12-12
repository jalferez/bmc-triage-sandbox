from triagelab.core import actions, faults
from triagelab.core.actions import ActionError, ResetType
from triagelab.core.derive import POST_CODE_MEM_TRAINING_FAIL
from triagelab.core.models import BootProgress, Health, LogName, PowerState
from triagelab.core.runtime import session

from .helpers import log_text, view


def inject(store, ftype, target, **params):
    with session(store) as s:
        faults.inject(s.node, ftype, target, s.now, params)


def act(store, fn, *args):
    with session(store, "test", fn.__name__) as s:
        return s.record(fn(s.tx, s.node, s.now, *args))


# healthy node


def test_healthy_node_is_quiet(node_store, clk):
    sel_before = log_text(node_store, LogName.SEL)
    clk.advance(600)
    v = view(node_store)
    assert v.host_up and v.boot_progress is BootProgress.OS_RUNNING
    assert all(r.status == "ok" for r in v.readings.values())
    assert log_text(node_store, LogName.SEL) == sel_before


def test_readings_are_repeatable_at_same_time(node_store):
    a, b = view(node_store), view(node_store)
    assert {k: r.value for k, r in a.readings.items()} == {
        k: r.value for k, r in b.readings.items()
    }


# power + boot


def test_power_off_and_boot_sequence(node_store, clk):
    act(node_store, actions.reset_system, ResetType.FORCE_OFF)
    v = view(node_store)
    assert not v.host_up
    assert v.reading("cpu0_temp").status == "ns"
    assert v.reading("inlet_temp").available  # standby sensor still reads

    act(node_store, actions.reset_system, ResetType.ON)
    clk.advance(5)
    assert view(node_store).boot_progress is BootProgress.MEMORY_INIT
    clk.advance(60)
    v = view(node_store)
    assert v.host_up
    dmesg = log_text(node_store, LogName.DMESG)
    assert dmesg[0].startswith("Linux version")  # ring buffer starts fresh
    sel = log_text(node_store, LogName.SEL)
    assert "Power Unit: power off" in sel and "OS Boot: boot completed" in sel


def test_power_state_errors(node_store):
    try:
        act(node_store, actions.reset_system, ResetType.ON)
        raise AssertionError("should have failed")
    except ActionError as e:
        assert "already" in str(e)


# fan failure -> thermal


def test_fan_failure_heats_cpu_and_logs(node_store, clk):
    inject(node_store, "fan_failure", "FAN2")
    clk.advance(10)
    v = view(node_store)
    assert v.reading("fan2_tach").value == 0.0
    assert v.reading("fan1_tach").value > 12000  # others at full speed
    assert v.fan_failsafe

    clk.advance(15 * 60)
    v = view(node_store)
    assert v.reading("cpu0_temp").value > 90
    assert "CPU0" in v.throttling
    sel = log_text(node_store, LogName.SEL)
    assert any(m.startswith("FAN2: Lower Critical going low") for m in sel)
    assert any(m.startswith("CPU0 Temp: Upper Non-critical going high") for m in sel)
    assert any("cpu clock throttled" in m for m in log_text(node_store, LogName.DMESG))


def test_fan_replacement_recovers(node_store, clk):
    inject(node_store, "fan_failure", "FAN2")
    clk.advance(15 * 60)
    r = act(node_store, actions.hw, "replace", "FAN2")  # hot-swap ok while on
    assert not r.unsafe
    clk.advance(10 * 60)
    v = view(node_store)
    assert all(r.status == "ok" for r in v.readings.values())
    assert not v.throttling
    sel = log_text(node_store, LogName.SEL)
    assert any("CPU0 Temp: Upper Non-critical going high" in m for m in sel)
    assert any(m == "CPU0 Temp: Upper Non-critical going high" for m in sel)  # deassert


# I2C


def test_dead_i2c_sensor(node_store, clk):
    inject(node_store, "i2c_device_dead", "3:0x48")
    clk.advance(10)
    v = view(node_store)
    assert v.reading("inlet_temp").status == "fail"
    assert v.reading("outlet_temp").available  # rest of the bus is fine
    assert v.fan_failsafe
    assert "Inlet Temp: reading unavailable" in log_text(node_store, LogName.SEL)


def test_i2c_fix_needs_power_off(node_store, clk):
    inject(node_store, "i2c_device_dead", "3:0x48")
    r = act(node_store, actions.hw, "replace", "FRONT_IO_BOARD")
    assert r.unsafe and "Refused" in r.message
    act(node_store, actions.reset_bmc)  # a BMC reset doesn't fix hardware
    clk.advance(60)
    assert view(node_store).reading("inlet_temp").status == "fail"

    act(node_store, actions.reset_system, ResetType.GRACEFUL_SHUTDOWN)
    act(node_store, actions.hw, "replace", "FRONT_IO_BOARD")
    act(node_store, actions.reset_system, ResetType.ON)
    clk.advance(60)
    v = view(node_store)
    assert v.reading("inlet_temp").status == "ok" and not v.fan_failsafe


# PCIe


def test_pcie_degrade_and_aer(node_store, clk):
    inject(node_store, "pcie_link_degrade", "SLOT2")
    clk.advance(5 * 60)
    v = view(node_store)
    nic = v.node.pcie_device("3b:00.0")
    assert (nic.link.sta_width, nic.link.sta_speed_gts) == (4, 8.0)
    assert nic.status is Health.WARNING
    assert nic.aer.correctable > 0
    assert v.node.pcie_device("3a:00.0").link.sta_width == 4  # upstream port too
    assert any("RxErr" in m for m in log_text(node_store, LogName.DMESG))


def test_pcie_degrade_survives_reboot_and_shows_in_boot_log(node_store, clk):
    inject(node_store, "pcie_link_degrade", "SLOT2")
    act(node_store, actions.reset_system, ResetType.FORCE_RESTART)
    clk.advance(60)
    dmesg = log_text(node_store, LogName.DMESG)
    assert any("0000:3b:00.0" in m and "8 GT/s PCIe x4" in m for m in dmesg)


def test_pcie_reseat(node_store, clk):
    inject(node_store, "pcie_link_degrade", "SLOT2")
    assert act(node_store, actions.hw, "reseat", "SLOT2").unsafe
    act(node_store, actions.reset_system, ResetType.FORCE_OFF)
    act(node_store, actions.hw, "reseat", "SLOT2")
    act(node_store, actions.reset_system, ResetType.ON)
    clk.advance(60)
    nic = view(node_store).node.pcie_device("SLOT2")
    assert (nic.link.sta_width, nic.link.sta_speed_gts) == (16, 16.0)


# POST stall


def test_dimm_failure_stalls_next_boot(node_store, clk):
    inject(node_store, "dimm_training_failure", "DIMM_B2")
    assert view(node_store).host_up  # running OS isn't affected
    act(node_store, actions.reset_system, ResetType.FORCE_RESTART)
    clk.advance(120)
    v = view(node_store)
    assert not v.host_up and v.post_stalled
    assert v.boot_progress is BootProgress.MEMORY_INIT
    assert v.post_code == POST_CODE_MEM_TRAINING_FAIL
    sel = log_text(node_store, LogName.SEL)
    assert "Memory: DIMM_B2 training failure, slot disabled" in sel
    # graceful shutdown can't work without an OS
    try:
        act(node_store, actions.reset_system, ResetType.GRACEFUL_SHUTDOWN)
        raise AssertionError("should have failed")
    except ActionError:
        pass
    act(node_store, actions.reset_system, ResetType.FORCE_OFF)
    act(node_store, actions.hw, "reseat", "DIMM_B2")
    act(node_store, actions.reset_system, ResetType.ON)
    clk.advance(60)
    assert view(node_store).host_up


# BMC + logs


def test_bmc_reset_goes_offline_then_returns(node_store, clk):
    act(node_store, actions.reset_bmc)
    clk.advance(10)
    v = view(node_store)
    assert not v.bmc_up and v.host_up  # host keeps running
    assert all(r.status == "ns" for r in v.readings.values())
    try:
        act(node_store, actions.clear_sel)
        raise AssertionError("should have failed")
    except ActionError:
        pass
    clk.advance(30)
    assert view(node_store).bmc_up
    with session(node_store) as s:
        assert s.node.manager.state.value == "Enabled"


def test_clear_sel_leaves_marker_and_audit(node_store):
    act(node_store, actions.clear_sel)
    assert log_text(node_store, LogName.SEL) == ["Event Logging Disabled: Log area reset/cleared"]
    with session(node_store) as s:
        assert ("test", "clear_sel") in [(c, cmd) for _, c, cmd in s.tx.list_audit()]


def test_unsafe_attempt_is_audited(node_store):
    act(node_store, actions.hw, "reseat", "DIMM_A1")
    with session(node_store) as s:
        assert any(c == "unsafe" for _, c, _ in s.tx.list_audit())
        assert s.node.system.power_state is PowerState.ON


def test_unknown_targets_rejected(node_store):
    for ftype, target in [
        ("fan_failure", "FAN9"),
        ("pcie_link_degrade", "SLOT7"),
        ("i2c_device_dead", "3:0x77"),
        ("nope", "x"),
    ]:
        try:
            inject(node_store, ftype, target)
            raise AssertionError(f"{ftype} {target} accepted")
        except faults.FaultError:
            pass
