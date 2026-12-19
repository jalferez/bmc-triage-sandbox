"""Open the node for one command: load, tick to now, audit, save."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

from triagelab.core import clock, eventsvc, sim
from triagelab.core.actions import Result
from triagelab.core.derive import View, derive
from triagelab.core.models import NodeState
from triagelab.core.store import Store, Tx


@dataclass
class Session:
    tx: Tx
    node: NodeState
    view: View
    now: datetime
    channel: str | None = None

    def refresh(self) -> View:
        # call after an action changed the node
        self.view = derive(self.node, self.now)
        return self.view

    def record(self, result: Result) -> Result:
        if result.unsafe and self.channel:
            self.tx.audit(self.now, "unsafe", result.message)
        self.refresh()
        return result


@contextmanager
def session(
    store: Store, channel: str | None = None, command: str | None = None
) -> Iterator[Session]:
    with store.transaction() as tx:
        node = tx.load()
        now = clock.now()
        view = sim.tick(tx, node, now)
        if channel and command:
            tx.audit(now, channel, command)
        yield Session(tx, node, view, now, channel)
        if derive(node, now).bmc_up:
            eventsvc.deliver_new(tx, node, now)
        tx.save(node)
