from datetime import UTC, datetime

import pytest

from triagelab.core import clock
from triagelab.core.store import Store

FIXED_NOW = datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def fixed_clock():
    clock.set_clock(lambda: FIXED_NOW)
    yield
    clock.reset_clock()


@pytest.fixture
def store(tmp_path, monkeypatch):
    db = tmp_path / "node.db"
    monkeypatch.setenv("TRIAGELAB_DB", str(db))
    return Store.open(db)
