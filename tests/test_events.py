"""Redfish EventService: subscriptions, delivery to the monitoring box, test events."""

import json

import pytest

from tests.test_redfish import ADMIN, V1, Client
from triagelab.core import eventsvc
from triagelab.core.models import LogEntry, LogName, Severity
from triagelab.core.runtime import session

SUBS = f"{V1}/EventService/Subscriptions"
DEST = "https://mon01.lab/redfish/events"


@pytest.fixture
def rf(node_store):
    return Client(node_store)


def subscribe(rf, dest=DEST, **extra):
    return rf.post(SUBS, auth=ADMIN, json={"Destination": dest, "Protocol": "Redfish", **extra})


def test_event_service_root(rf):
    got = rf.get(f"{V1}/EventService", auth=ADMIN).json()
    assert got["ServiceEnabled"] is True
    assert got["Subscriptions"]["@odata.id"].endswith("/Subscriptions")


def test_subscribe_list_delete(rf):
    r = subscribe(rf, Context="noc")
    assert r.status_code == 201
    loc = r.headers["Location"]
    members = rf.get(SUBS, auth=ADMIN).json()["Members"]
    assert [m["@odata.id"] for m in members] == [loc]
    one = rf.get(loc, auth=ADMIN).json()
    assert one["Destination"] == DEST and one["Context"] == "noc"
    assert rf.delete(loc, auth=ADMIN).status_code in (200, 204)
    assert rf.get(loc, auth=ADMIN).status_code == 404
    assert rf.get(SUBS, auth=ADMIN).json()["Members"] == []


def test_subscribe_wants_https(rf):
    assert subscribe(rf, "http://mon01.lab/redfish/events").status_code == 400
    assert rf.post(SUBS, auth=ADMIN, json={}).status_code == 400


def test_subscription_limit(rf):
    for _ in range(eventsvc.MAX_SUBS):
        assert subscribe(rf).status_code == 201
    assert subscribe(rf).status_code == 400


def test_test_event_reaches_the_listener(rf, sh):
    subscribe(rf, Context="noc")
    r = rf.post(
        f"{V1}/EventService/Actions/EventService.SubmitTestEvent",
        auth=ADMIN,
        json={"Message": "hello from the lab", "Severity": "Warning"},
    )
    assert r.status_code in (200, 204)
    code, out = sh("bmc", "curl -s http://mon01.lab/events")
    assert code == 0
    ev = json.loads(out.splitlines()[-1])["event"]
    assert ev["Context"] == "noc" and ev["Events"][0]["Message"] == "hello from the lab"


def test_sel_warnings_get_pushed(rf, clk):
    subscribe(rf)
    with session(rf.store) as s:
        for sev, msg in ((Severity.OK, "all good"), (Severity.CRITICAL, "Lower Critical")):
            e = LogEntry(log=LogName.SEL, ts=s.now, severity=sev, message=msg, sensor="FAN3")
            s.tx.append_log(e)
    clk.advance(5)
    with session(rf.store) as s:
        got = eventsvc.received(s.tx)
    assert len(got) == 1
    items = got[0]["event"]["Events"]
    assert [i["Severity"] for i in items] == ["Critical"]
    # already sent, not sent twice
    clk.advance(5)
    with session(rf.store) as s:
        assert len(eventsvc.received(s.tx)) == 1


def test_wrong_destination_counts_failures(rf):
    subscribe(rf, "https://198.51.100.7/redfish/events")
    rf.post(f"{V1}/EventService/Actions/EventService.SubmitTestEvent", auth=ADMIN, json={})
    with session(rf.store) as s:
        sub = eventsvc.subscriptions(s.tx)["1"]
        assert sub["failures"] == 1 and sub["sent"] == 0
        assert eventsvc.received(s.tx) == []


def test_listener_verbose_shows_its_own_address(rf, sh):
    code, out = sh("bmc", "curl -v http://mon01.lab/events")
    assert code == 0 and "192.0.2.50" in out


def test_curl_output_file_has_a_progress_meter(rf, sh, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code, out = sh("bmc", "curl -o notes.txt http://fwrepo.lab/bmc/RELEASE-NOTES.txt")
    assert code == 0 and "% Total" in out
    assert (tmp_path / "notes.txt").read_text().strip()
    code, out = sh("bmc", "curl -s -o notes2.txt http://fwrepo.lab/bmc/RELEASE-NOTES.txt")
    assert code == 0 and "% Total" not in out
