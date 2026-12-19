from triagelab.core.baseline import load_baseline
from triagelab.core.models import BusOwner, PowerState


def test_baseline_validates_and_is_healthy():
    node = load_baseline()
    assert node.system.power_state is PowerState.ON
    assert node.faults == []
    assert len(node.system.memory) == 8
    assert node.chassis.cooling.type == "Direct liquid cooling"
    assert len(node.chassis.cooling.leak_sensors) == 6
    assert 20 <= len(node.chassis.sensors) <= 45


def test_sensor_ids_and_numbers_are_unique():
    node = load_baseline()
    ids = [s.id for s in node.chassis.sensors]
    nums = [s.number for s in node.chassis.sensors]
    assert len(ids) == len(set(ids))
    assert len(nums) == len(set(nums))


def test_cross_references_resolve():
    node = load_baseline()
    parts = {p.id for p in node.chassis.cooling.parts} | {"TRAY"}
    for ls in node.chassis.cooling.leak_sensors:
        assert ls.watches in parts
    for psu in node.chassis.psus:
        for sid in psu.sensors:
            assert node.sensor(sid).entity == psu.id
    for cpu in node.system.cpus:
        node.sensor(cpu.temp_sensor)


def test_i2c_sourced_sensors_point_at_real_bmc_devices():
    node = load_baseline()
    for s in node.chassis.sensors:
        if s.source is None:
            continue
        bus = node.i2c_bus(s.source.bus)
        assert bus.owner is BusOwner.BMC
        assert s.source.addr in {d.addr for d in bus.devices}, s.id


def test_i2c_addresses_unique_per_bus():
    node = load_baseline()
    for bus in node.i2c.buses:
        addrs = [d.addr for d in bus.devices]
        assert len(addrs) == len(set(addrs)), bus.name


def test_pcie_tree_is_consistent():
    node = load_baseline()
    bdfs = {d.bdf for d in node.pcie.devices}
    assert len(bdfs) == len(node.pcie.devices)
    for d in node.pcie.devices:
        if d.parent:
            assert d.parent in bdfs
        if d.link:
            assert d.link.sta_width <= d.link.cap_width
            assert d.link.sta_speed_gts <= d.link.cap_speed_gts


def test_pcie_lookup_by_slot_and_short_bdf():
    node = load_baseline()
    assert node.pcie_device("SLOT2").bdf == "0000:3b:00.0"
    assert node.pcie_device("5e:00.0").slot == "SLOT1"


def test_fictional_vendor_only():
    node = load_baseline()
    assert {d.vendor_id for d in node.pcie.devices} == {0xF1A0}
