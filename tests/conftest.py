import shlex
from datetime import UTC, datetime, timedelta

import pytest

from triagelab.core import clock
from triagelab.core.baseline import initialize
from triagelab.core.store import Store
from triagelab.tools.__main__ import run

FIXED_NOW = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.t = start

    def __call__(self) -> datetime:
        return self.t

    def advance(self, seconds: float) -> datetime:
        self.t += timedelta(seconds=seconds)
        return self.t


@pytest.fixture(autouse=True)
def clk():
    c = FakeClock(FIXED_NOW)
    clock.set_clock(c)
    yield c
    clock.reset_clock()


@pytest.fixture
def store(tmp_path, monkeypatch):
    db = tmp_path / "node.db"
    monkeypatch.setenv("TRIAGELAB_DB", str(db))
    return Store.open(db)


@pytest.fixture
def node_store(store):
    initialize(store)
    return store


@pytest.fixture
def sh(store, capsys, monkeypatch):
    monkeypatch.setenv("TRIAGELAB_FAST", "1")

    def _run(ctx, line):
        parts = shlex.split(line)
        code = run(ctx, parts[0], parts[1:], store=store)
        out = capsys.readouterr()
        return code, out.out + out.err

    return _run
