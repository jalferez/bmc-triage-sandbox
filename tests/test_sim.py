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


# coolant loop


def test_rear_qd_restriction_heats_both_cpus(node_store, clk):
    inject(node_store, "coolant_flow_low", "REAR_QD")
    clk.advance(10)
    v = view(node_store)
    assert v.reading("coolant_flow").status == "c_low"
    assert v.reading("coolant_p_in").value < 130
    assert v.failsafe

    clk.advance(15 * 60)
    v = view(node_store)
    assert v.reading("cpu0_temp").value > 90 and v.reading("cpu1_temp").value > 85
    assert v.reading("coolant_out_temp").status == "nc_high"  # same heat, less flow
    assert "CPU0" in v.throttling
    sel = log_text(node_store, LogName.SEL)
    assert any(m.startswith("Coolant Flow: Lower Critical going low") for m in sel)
    assert any(m.startswith("CPU0 Temp: Upper Non-critical going high") for m in sel)
    assert any("cpu clock throttled" in m for m in log_text(node_store, LogName.DMESG))
    assert any("entering failsafe" in m for m in log_text(node_store, LogName.JOURNAL))


def test_clogged_cold_plate_only_heats_its_cpu(node_store, clk):
    inject(node_store, "coolant_flow_low", "CPU1_PLATE")
    clk.advance(15 * 60)
    v = view(node_store)
    assert v.reading("coolant_flow").status == "nc_low"  # only a small drop overall
    assert v.reading("cpu1_temp").value > 85
    assert v.reading("cpu0_temp").status == "ok"
    assert not v.failsafe


def test_reseating_the_qd_recovers(node_store, clk):
    inject(node_store, "coolant_flow_low", "REAR_QD")
    clk.advance(15 * 60)
    r = act(node_store, actions.hw, "reseat", "REAR_QD")
    assert r.unsafe  # not hot-swap
    act(node_store, actions.reset_system, ResetType.FORCE_OFF)
    act(node_store, actions.hw, "reseat", "REAR_QD")
    act(node_store, actions.reset_system, ResetType.ON)
    clk.advance(10 * 60)
    v = view(node_store)
    assert all(r.status == "ok" for r in v.readings.values())
    assert not v.throttling and not v.failsafe
    sel = log_text(node_store, LogName.SEL)
    assert "Coolant Flow: Lower Critical going low" in sel  # deassert


def test_leak_trips_sensor_then_tray_and_powers_off(node_store, clk):
    inject(node_store, "coolant_leak", "MANIFOLD")
    clk.advance(5)
    v = view(node_store)
    assert v.leaks["Leak Manifold"] == "wet" and v.leaks["Leak Chassis Tray"] == "dry"
    clk.advance(30)
    v = view(node_store)
    assert not v.host_up  # leak response cut power after 20 s
    sel = log_text(node_store, LogName.SEL)
    assert "Leak Manifold: Leak detected" in sel
    assert any("power off by leak response (Leak Manifold)" in m for m in sel)
    clk.advance(30)
    assert view(node_store).leaks["Leak Chassis Tray"] == "wet"
    try:
        act(node_store, actions.reset_system, ResetType.ON)
        raise AssertionError("power on should be blocked")
    except ActionError as e:
        assert "leak" in str(e)
    act(node_store, actions.hw, "replace", "MANIFOLD")
    act(node_store, actions.reset_system, ResetType.ON)
    clk.advance(60)
    v = view(node_store)
    assert v.host_up and not v.leak_wet
    assert "Leak Manifold: Leak cleared" in log_text(node_store, LogName.SEL)


def test_shorted_leak_cable_is_a_false_alarm(node_store, clk):
    inject(node_store, "leak_sensor_fault", "TRAY")
    clk.advance(5)
    v = view(node_store)
    assert v.leak_wet == ["Leak Chassis Tray"]
    assert v.reading("coolant_flow").status == "ok"  # loop is fine
    with session(node_store) as s:
        s.node.chassis.cooling.leak_response = "log-only"
    clk.advance(60)
    assert view(node_store).host_up
    act(node_store, actions.reset_system, ResetType.FORCE_OFF)
    act(node_store, actions.hw, "reseat", "LEAK_HARNESS")
    assert not view(node_store).leak_wet


def test_open_leak_cable_reads_sensor_failure(node_store, clk):
    inject(node_store, "leak_sensor_fault", "CPU0_PLATE", mode="open")
    clk.advance(5)
    v = view(node_store)
    assert v.leaks["Leak CPU0 Plate"] == "open" and v.host_up
    assert "Leak CPU0 Plate: Sensor failure (cable open)" in log_text(node_store, LogName.SEL)


# I2C


def test_dead_i2c_sensor(node_store, clk):
    inject(node_store, "i2c_device_dead", "3:0x48")
    clk.advance(10)
    v = view(node_store)
    assert v.reading("inlet_temp").status == "fail"
    assert v.reading("outlet_temp").available  # rest of the bus is fine
    assert v.failsafe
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
    assert v.reading("inlet_temp").status == "ok" and not v.failsafe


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


def test_memory_training_failure_stalls_next_boot(node_store, clk):
    inject(node_store, "mem_training_failure", "CPU1_MEM1")
    assert view(node_store).host_up  # running OS isn't affected
    act(node_store, actions.reset_system, ResetType.FORCE_RESTART)
    clk.advance(120)
    v = view(node_store)
    assert not v.host_up and v.post_stalled
    assert v.boot_progress is BootProgress.MEMORY_INIT
    assert v.post_code == POST_CODE_MEM_TRAINING_FAIL
    sel = log_text(node_store, LogName.SEL)
    assert "Memory: CPU1_MEM1 training failure, channel disabled" in sel
    # graceful shutdown can't work without an OS
    try:
        act(node_store, actions.reset_system, ResetType.GRACEFUL_SHUTDOWN)
        raise AssertionError("should have failed")
    except ActionError:
        pass
    act(node_store, actions.reset_system, ResetType.FORCE_OFF)
    act(node_store, actions.ac_cycle)  # soldered: nothing to reseat, retrain instead
    clk.advance(120)  # cords back in after a minute, then the BMC boots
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
    act(node_store, actions.hw, "replace", "CPU0_MODULE")
    with session(node_store) as s:
        assert any(c == "unsafe" for _, c, _ in s.tx.list_audit())
        assert s.node.system.power_state is PowerState.ON


def test_unknown_targets_rejected(node_store):
    for ftype, target in [
        ("coolant_flow_low", "FAN1"),
        ("coolant_leak", "LEAK_HARNESS"),
        ("leak_sensor_fault", "SLOT1"),
        ("pcie_link_degrade", "SLOT7"),
        ("i2c_device_dead", "3:0x77"),
        ("nope", "x"),
    ]:
        try:
            inject(node_store, ftype, target)
            raise AssertionError(f"{ftype} {target} accepted")
        except faults.FaultError:
            pass


def test_derive_does_not_touch_the_saved_node(node_store, clk):
    from triagelab.core.derive import derive

    with session(node_store) as s:
        faults.inject(s.node, "pcie_link_degrade", "SLOT2", s.now, {"width": 8})
        faults.inject(s.node, "mem_training_failure", "CPU0_MEM0", s.now)
        before = s.node.model_dump()
        clk.advance(600)
        v = derive(s.node, clk())
        assert any(d.status.value != "OK" for d in v.node.pcie.devices)
        assert s.node.model_dump() == before
