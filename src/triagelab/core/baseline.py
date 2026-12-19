"""Healthy baseline node + store initialization."""

from __future__ import annotations

from datetime import datetime, timedelta
from importlib import resources
from pathlib import Path

import yaml

from triagelab.core import bootlog, clock, firmware
from triagelab.core.derive import OS_BOOT_OFFSET_S, derive
from triagelab.core.models import NodeState
from triagelab.core.store import SCHEMA_VERSION, Store

BASELINE_RESOURCE = "baseline_node.yaml"


def load_baseline(path: Path | None = None) -> NodeState:
    if path is None:
        text = resources.files("triagelab.data").joinpath(BASELINE_RESOURCE).read_text()
    else:
        text = Path(path).read_text()
    return NodeState.model_validate(yaml.safe_load(text))


def initialize(
    store: Store, baseline: NodeState | None = None, now: datetime | None = None
) -> NodeState:
    # fake some history: BMC up 1h ago, host powered on 50 min ago
    node = (baseline or load_baseline()).model_copy(deep=True)
    now = now or clock.now()
    bmc_at = now - timedelta(hours=1)
    boot_at = now - timedelta(minutes=50)

    node.manager.booted_at = bmc_at
    node.system.power_on_at = boot_at
    node.system.host_boot_at = boot_at + timedelta(seconds=OS_BOOT_OFFSET_S)
    node.system.boot_entry = 0
    node.system.boot_attempts = [0]
    node.sim_last_tick = now
    # start with every sensor's current status so the first tick doesn't log anything
    view = derive(node, now)
    node.sim.sensor_status = {sid: r.status for sid, r in view.readings.items()}
    node.sim.leak_state = dict(view.leaks)

    with store.transaction() as tx:
        tx.wipe()
        tx.set_meta("schema_version", str(SCHEMA_VERSION))
        tx.set_meta("created_at", now.isoformat())
        tx.save(node)
        entries = (
            bootlog.bmc_start_entries(node, bmc_at)
            + bootlog.host_power_on_entries(boot_at)
            + bootlog.os_boot_dmesg(node, node.system.host_boot_at)
            + firmware.seed_history(now)
        )
        for e in sorted(entries, key=lambda e: e.ts):
            tx.append_log(e)
    return node
