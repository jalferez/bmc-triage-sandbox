import pytest

from triagelab.core.baseline import initialize
from triagelab.core.models import LogEntry, LogName, PowerState
from triagelab.core.store import StoreNotInitialized

from .conftest import FIXED_NOW


def test_load_before_init_raises(store):
    with pytest.raises(StoreNotInitialized), store.transaction() as tx:
        tx.load()


def test_initialize_roundtrip(store):
    node = initialize(store)
    with store.transaction() as tx:
        loaded = tx.load()
    assert loaded == node
    assert loaded.system.host_boot_at < FIXED_NOW


def test_initialize_seeds_logs(store):
    initialize(store)
    with store.transaction() as tx:
        sel = tx.list_log(LogName.SEL)
        dmesg = tx.list_log(LogName.DMESG)
    assert any("firmware started" in e.message for e in sel)
    assert any("power on" in e.message for e in sel)
    assert dmesg[0].message.startswith("Linux version")
    # dmesg reflects the PCIe tree from state
    assert any("0000:3b:00.0" in e.message and "x16" in e.message for e in dmesg)


def test_save_persists_mutation(store):
    initialize(store)
    with store.transaction() as tx:
        node = tx.load()
        node.system.power_state = PowerState.OFF
        tx.save(node)
    with store.transaction() as tx:
        assert tx.load().system.power_state is PowerState.OFF


def test_transaction_rolls_back_on_error(store):
    initialize(store)
    with pytest.raises(RuntimeError), store.transaction() as tx:
        node = tx.load()
        node.system.power_state = PowerState.OFF
        tx.save(node)
        raise RuntimeError("boom")
    with store.transaction() as tx:
        assert tx.load().system.power_state is PowerState.ON


def test_log_append_list_clear(store):
    initialize(store)
    with store.transaction() as tx:
        before = tx.count_log(LogName.SEL)
        new_id = tx.append_log(LogEntry(log=LogName.SEL, ts=FIXED_NOW, message="test event"))
        entries = tx.list_log(LogName.SEL)
        assert entries[-1].id == new_id and entries[-1].message == "test event"
        assert tx.count_log(LogName.SEL) == before + 1
        assert tx.clear_log(LogName.SEL) == before + 1
        assert tx.count_log(LogName.SEL) == 0
        assert tx.count_log(LogName.DMESG) > 0  # other logs untouched


def test_reinitialize_wipes_everything(store):
    initialize(store)
    with store.transaction() as tx:
        tx.audit(FIXED_NOW, "cli", "ipmitool sel list")
        tx.set_meta("active_scenario", "x")
    initialize(store)
    with store.transaction() as tx:
        assert tx.list_audit() == []
        assert tx.get_meta("active_scenario") is None
