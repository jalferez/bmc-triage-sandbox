"""Healthy baseline node + store initialization."""

from __future__ import annotations

from datetime import timedelta
from importlib import resources
from pathlib import Path

import yaml

from triagelab.core import bootlog, clock
from triagelab.core.models import NodeState
from triagelab.core.store import SCHEMA_VERSION, Store

BASELINE_RESOURCE = "baseline_node.yaml"


def load_baseline(path: Path | None = None) -> NodeState:
    if path is None:
        text = resources.files("triagelab.data").joinpath(BASELINE_RESOURCE).read_text()
    else:
        text = Path(path).read_text()
    return NodeState.model_validate(yaml.safe_load(text))


def initialize(store: Store, baseline: NodeState | None = None) -> NodeState:
    # fake some history: BMC up 1h ago, host powered on 50 min ago
    node = (baseline or load_baseline()).model_copy(deep=True)
    now = clock.now()
    bmc_at = now - timedelta(hours=1)
    boot_at = now - timedelta(minutes=50)

    node.manager.booted_at = bmc_at
    node.system.host_boot_at = boot_at + timedelta(seconds=20)  # after POST
    node.sim_last_tick = now

    with store.transaction() as tx:
        tx.wipe()
        tx.set_meta("schema_version", str(SCHEMA_VERSION))
        tx.set_meta("created_at", now.isoformat())
        tx.save(node)
        entries = (
            bootlog.bmc_start_entries(node, bmc_at)
            + bootlog.host_power_on_entries(boot_at)
            + bootlog.os_boot_dmesg(node, node.system.host_boot_at)
        )
        for e in sorted(entries, key=lambda e: e.ts):
            tx.append_log(e)
    return node
