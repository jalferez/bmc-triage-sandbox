"""SQLite storage for the node.

Using SQLite because the API server and the CLI tools run as separate
processes and both write to the same node.

    with store.transaction() as tx:
        node = tx.load()
        node.system.power_state = PowerState.OFF
        tx.save(node)
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from triagelab.core.models import LogEntry, LogName, NodeState

SCHEMA_VERSION = 1
# meta keys that survive lab reset and scenario starts: your history
KEEP_META = ("scores", "attempts", "tests", "test_active")

_DDL = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS state (
    subsystem TEXT PRIMARY KEY,
    doc       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS log_entries (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    log         TEXT NOT NULL,
    ts          TEXT NOT NULL,
    severity    TEXT NOT NULL,
    message     TEXT NOT NULL,
    sensor      TEXT,
    sensor_type TEXT,
    direction   TEXT,
    data        TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS ix_log_entries_log ON log_entries(log, id);
CREATE TABLE IF NOT EXISTS audit (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    channel TEXT NOT NULL,
    command TEXT NOT NULL
);
"""


class StoreNotInitialized(RuntimeError):
    pass


def default_db_path() -> Path:
    # $TRIAGELAB_DB, otherwise ~/.local/share/triagelab/node.db
    if env := os.environ.get("TRIAGELAB_DB"):
        return Path(env).expanduser()
    base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    return base / "triagelab" / "node.db"


class Tx:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._c = conn

    # meta

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self._c.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    def set_meta(self, key: str, value: str) -> None:
        self._c.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    # node state

    def load(self) -> NodeState:
        rows = dict(self._c.execute("SELECT subsystem, doc FROM state").fetchall())
        if "system" not in rows:
            raise StoreNotInitialized("No sandbox node found. Run `lab init` first.")
        doc: dict = {k: json.loads(v) for k, v in rows.items() if k != "_node"}
        doc.update(json.loads(rows.get("_node", "{}")))
        try:
            return NodeState.model_validate(doc)
        except ValidationError:
            raise StoreNotInitialized(
                "The saved node is from an older version of the lab. "
                "Run `lab reset -y` to rebuild it."
            ) from None

    def save(self, node: NodeState) -> None:
        dumped = node.model_dump(mode="json")
        for sub in NodeState.SUBSYSTEMS:
            self._c.execute(
                "INSERT INTO state(subsystem, doc) VALUES(?, ?) "
                "ON CONFLICT(subsystem) DO UPDATE SET doc = excluded.doc",
                (sub, json.dumps(dumped.pop(sub), sort_keys=True)),
            )
        # leftover top-level fields
        self._c.execute(
            "INSERT INTO state(subsystem, doc) VALUES('_node', ?) "
            "ON CONFLICT(subsystem) DO UPDATE SET doc = excluded.doc",
            (json.dumps(dumped, sort_keys=True),),
        )

    # logs

    def append_log(self, entry: LogEntry) -> int:
        cur = self._c.execute(
            "INSERT INTO log_entries(log, ts, severity, message, sensor, sensor_type, "
            "direction, data) VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
            (
                entry.log.value,
                entry.ts.isoformat(),
                entry.severity.value,
                entry.message,
                entry.sensor,
                entry.sensor_type,
                entry.direction,
                json.dumps(entry.data, sort_keys=True),
            ),
        )
        return int(cur.lastrowid)

    def list_log(self, log: LogName, limit: int | None = None) -> list[LogEntry]:
        sql = (
            "SELECT id, log, ts, severity, message, sensor, sensor_type, direction, data "
            "FROM log_entries WHERE log = ? ORDER BY id"
        )
        rows = self._c.execute(sql, (log.value,)).fetchall()
        if limit is not None:
            rows = rows[-limit:]
        return [
            LogEntry(
                id=r[0],
                log=LogName(r[1]),
                ts=datetime.fromisoformat(r[2]),
                severity=r[3],
                message=r[4],
                sensor=r[5],
                sensor_type=r[6],
                direction=r[7],
                data=json.loads(r[8]),
            )
            for r in rows
        ]

    def clear_log(self, log: LogName) -> int:
        cur = self._c.execute("DELETE FROM log_entries WHERE log = ?", (log.value,))
        return cur.rowcount

    def delete_log_entry(self, entry_id: int) -> bool:
        cur = self._c.execute("DELETE FROM log_entries WHERE id = ?", (entry_id,))
        return cur.rowcount > 0

    def count_log(self, log: LogName) -> int:
        return self._c.execute(
            "SELECT COUNT(*) FROM log_entries WHERE log = ?", (log.value,)
        ).fetchone()[0]

    # audit trail

    def audit(self, ts: datetime, channel: str, command: str) -> None:
        self._c.execute(
            "INSERT INTO audit(ts, channel, command) VALUES(?, ?, ?)",
            (ts.isoformat(), channel, command),
        )

    def list_audit(self) -> list[tuple[datetime, str, str]]:
        rows = self._c.execute("SELECT ts, channel, command FROM audit ORDER BY id").fetchall()
        return [(datetime.fromisoformat(t), ch, cmd) for t, ch, cmd in rows]

    # wipe

    def wipe(self) -> None:
        for table in ("state", "log_entries", "audit"):
            self._c.execute(f"DELETE FROM {table}")
        # scenario scores and progress survive a reset
        marks = ", ".join("?" * len(KEEP_META))
        self._c.execute(f"DELETE FROM meta WHERE key NOT IN ({marks})", KEEP_META)
        self._c.execute("DELETE FROM sqlite_sequence")


class Store:
    def __init__(self, path: Path) -> None:
        self.path = path

    @classmethod
    def open(cls, path: Path | str | None = None) -> Store:
        p = Path(path) if path else default_db_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        store = cls(p)
        with store._connect() as conn:
            conn.executescript(_DDL)
        return store

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    @contextmanager
    def transaction(self) -> Iterator[Tx]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield Tx(conn)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def is_initialized(self) -> bool:
        with self.transaction() as tx:
            return tx.get_meta("schema_version") is not None
