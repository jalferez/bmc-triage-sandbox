"""Redfish event subscriptions and the monitoring box that receives them.

A subscription tells the BMC to push every Warning/Critical SEL entry to a
URL. There's one listener on the management network, mon01.lab
(192.0.2.50), at https://mon01.lab/redfish/events. What it got can be read
back with `curl http://mon01.lab/events`. Subscriptions to anywhere else
fail delivery, and the subscription says so.

Delivery runs at the end of every command (runtime.session), from a cursor
on the SEL, so events logged while the BMC was down go out once it's back.
"""

from __future__ import annotations

import json
from datetime import datetime
from urllib.parse import urlsplit

from triagelab.core.models import LogEntry, LogName, NodeState, Severity
from triagelab.core.store import Tx

SUBS = "redfish_subscriptions"
CURSOR = "redfish_event_cursor"
RECEIVED = "listener_events"
LISTENER_HOSTS = ("mon01.lab", "192.0.2.50")
LISTENER_PATH = "/redfish/events"
MAX_SUBS = 4
KEEP_EVENTS = 100


class SubscriptionError(ValueError):
    pass


def subscriptions(tx: Tx) -> dict[str, dict]:
    return json.loads(tx.get_meta(SUBS, "{}") or "{}")


def _save(tx: Tx, subs: dict[str, dict]) -> None:
    tx.set_meta(SUBS, json.dumps(subs))


def _last_sel_id(tx: Tx) -> int:
    entries = tx.list_log(LogName.SEL, limit=1)
    return entries[-1].id or 0 if entries else 0


def subscribe(tx: Tx, now: datetime, body: dict) -> tuple[str, dict]:
    dest = body.get("Destination")
    if not isinstance(dest, str):
        raise SubscriptionError("Destination is required.")
    if urlsplit(dest).scheme != "https":
        raise SubscriptionError("Destination must be an https:// URI.")
    proto = body.get("Protocol", "Redfish")
    if proto != "Redfish":
        raise SubscriptionError("Only Protocol Redfish is supported.")
    subs = subscriptions(tx)
    if len(subs) >= MAX_SUBS:
        raise SubscriptionError(f"This BMC takes at most {MAX_SUBS} subscriptions.")
    sid = str(max((int(k) for k in subs), default=0) + 1)
    subs[sid] = {
        "Destination": dest,
        "Context": str(body.get("Context", "")),
        "created": now.isoformat(),
        "failures": 0,
        "sent": 0,
    }
    _save(tx, subs)
    if tx.get_meta(CURSOR) is None:
        tx.set_meta(CURSOR, str(_last_sel_id(tx)))
    return sid, subs[sid]


def unsubscribe(tx: Tx, sid: str) -> bool:
    subs = subscriptions(tx)
    if sid not in subs:
        return False
    del subs[sid]
    _save(tx, subs)
    return True


def _reaches_listener(dest: str) -> bool:
    u = urlsplit(dest)
    return u.hostname in LISTENER_HOSTS and u.path.rstrip("/") == LISTENER_PATH


def _event(sub: dict, eid: int, now: datetime, items: list[dict]) -> dict:
    return {
        "@odata.type": "#Event.v1_7_0.Event",
        "Id": str(eid),
        "Name": "Event Array",
        "Context": sub["Context"],
        "Events": items,
    }


def _item(e: LogEntry, msg: str) -> dict:
    return {
        "EventType": "Alert",
        "EventId": str(e.id),
        "EventTimestamp": e.ts.isoformat(timespec="seconds"),
        "Severity": e.severity.value,
        "MessageId": "ResourceEvent.1.3.0.ResourceErrorsDetected",
        "Message": msg,
        "MessageArgs": [e.sensor or "", msg],
        "OriginOfCondition": {
            "@odata.id": f"/redfish/v1/Managers/1/LogServices/SEL/Entries/{e.id}"
        },
    }


def _deliver(tx: Tx, subs: dict[str, dict], now: datetime, items: list[dict]) -> None:
    got = json.loads(tx.get_meta(RECEIVED, "[]") or "[]")
    for sid, sub in subs.items():
        if not _reaches_listener(sub["Destination"]):
            sub["failures"] += len(items)
            continue
        sub["sent"] += len(items)
        n = len(got) + 1
        got.append({"received": now.isoformat(timespec="seconds"), "subscription": sid,
                    "event": _event(sub, n, now, items)})  # fmt: skip
    tx.set_meta(RECEIVED, json.dumps(got[-KEEP_EVENTS:]))
    _save(tx, subs)


def deliver_new(tx: Tx, node: NodeState, now: datetime) -> None:
    """Push Warning/Critical SEL entries logged since the last delivery."""
    subs = subscriptions(tx)
    if not subs:
        return
    from triagelab.redfish.resources import sel_message  # message text as Redfish shows it

    cursor = int(tx.get_meta(CURSOR, "0") or 0)
    new = [e for e in tx.list_log(LogName.SEL) if (e.id or 0) > cursor]
    if not new:
        return
    tx.set_meta(CURSOR, str(new[-1].id))
    items = [_item(e, sel_message(e)) for e in new if e.severity is not Severity.OK]
    if items:
        _deliver(tx, subs, now, items)


def submit_test_event(tx: Tx, now: datetime, body: dict) -> None:
    subs = subscriptions(tx)
    msg = str(body.get("Message", "Test event from the BMC"))
    item = {
        "EventType": "Alert",
        "EventId": "test",
        "EventTimestamp": now.isoformat(timespec="seconds"),
        "Severity": str(body.get("Severity", "OK")),
        "MessageId": str(body.get("MessageId", "Base.1.16.0.Success")),
        "Message": msg,
        "OriginOfCondition": {"@odata.id": "/redfish/v1/EventService"},
    }
    _deliver(tx, subs, now, [item])


def received(tx: Tx) -> list[dict]:
    return json.loads(tx.get_meta(RECEIVED, "[]") or "[]")


def listener_page(tx: Tx) -> str:
    """What `curl http://mon01.lab/events` shows: one JSON event per line, oldest first."""
    lines = [json.dumps(r, separators=(",", ":")) for r in received(tx)]
    return "\n".join(lines) + ("\n" if lines else "")
