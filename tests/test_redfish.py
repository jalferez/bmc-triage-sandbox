import base64
import json
import shlex
from urllib.parse import urlencode

import pytest
from typer.testing import CliRunner

from triagelab.cli.main import app
from triagelab.core import scenarios
from triagelab.core.runtime import session
from triagelab.redfish import client as rf
from triagelab.tools.__main__ import run

ADMIN = ("admin", "admin")
runner = CliRunner()
V1 = "/redfish/v1"


class Headers(dict):
    def __getitem__(self, key):
        return super().__getitem__(key.lower())

    def __contains__(self, key):
        return super().__contains__(key.lower())


class Reply:
    def __init__(self, res: rf.Response) -> None:
        self.status_code = res.status
        self.headers = Headers((k.lower(), v) for k, v in res.headers)
        self.text = res.body.decode()

    def json(self):
        return json.loads(self.text)


class Client:
    """Just enough of a requests-style client on top of redfish.client."""

    def __init__(self, store) -> None:
        self.store = store

    def request(self, method, path, auth=None, headers=None, json=None, params=None):
        hdrs = list((headers or {}).items())
        if auth:
            blob = base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
            hdrs.append(("Authorization", f"Basic {blob}"))
        body = b""
        if json is not None:
            body = _dumps(json).encode()
            hdrs.append(("Content-Type", "application/json"))
        if params:
            path += "?" + urlencode(params, safe="$")
        return Reply(rf.request(self.store, method, path, hdrs, body))

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, **kw):
        return self.request("POST", path, **kw)

    def patch(self, path, **kw):
        return self.request("PATCH", path, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)


_dumps = json.dumps


@pytest.fixture
def client(node_store):
    return Client(node_store)


def lab(*args):
    return runner.invoke(app, list(args))


def start(name):
    res = lab("scenario", "start", name, "-y")
    assert res.exit_code == 0, res.output


def submit(*extra):
    res = lab("scenario", "submit", *extra)
    assert res.exit_code == 0, res.output
    return " ".join(res.output.split())


def wait_for_os(clk, store, limit=120):
    for _ in range(limit // 5):
        clk.advance(5)
        with session(store) as s:
            if s.view.host_up:
                return
    raise AssertionError("host never came up")


def get(c, path, auth=ADMIN, **kw):
    return c.get(path, auth=auth, **kw)


def post(c, path, body=None, auth=ADMIN):
    return c.post(path, json=body or {}, auth=auth)


def members(c, path):
    return [m["@odata.id"] for m in get(c, path).json()["Members"]]


def walk(c):
    """Follow every @odata.id from the service root, return {path: status}."""
    seen: dict[str, int] = {}
    todo = [V1]
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        res = get(c, path)
        seen[path] = res.status_code
        if res.status_code != 200 or "json" not in res.headers["content-type"]:
            continue
        stack = [res.json()]
        while stack:
            o = stack.pop()
            if isinstance(o, dict):
                for k, v in o.items():
                    if k == "@odata.id" and isinstance(v, str):
                        todo.append(v.split("?")[0].rstrip("/"))
                    else:
                        stack.append(v)
            elif isinstance(o, list):
                stack.extend(o)
    return seen


def error_id(res) -> str:
    return res.json()["error"]["@Message.ExtendedInfo"][0]["MessageId"].split(".")[-1]


# the basics


def test_every_link_resolves(client):
    seen = walk(client)
    assert len(seen) > 100
    assert {p: s for p, s in seen.items() if s != 200} == {}


def test_service_root_is_open_and_the_rest_needs_login(client):
    res = client.get(f"{V1}/")
    assert res.status_code == 200
    assert res.headers["OData-Version"] == "4.0"
    assert res.json()["Systems"] == {"@odata.id": f"{V1}/Systems"}
    assert client.get("/redfish").json() == {"v1": f"{V1}/"}
    assert client.get(f"{V1}/odata").status_code == 200
    assert "edmx:Edmx" in client.get(f"{V1}/$metadata").text

    res = client.get(f"{V1}/Systems/1")
    assert res.status_code == 401
    assert "WWW-Authenticate" in res.headers
    assert error_id(res) == "NoValidSession"
    assert get(client, f"{V1}/Systems/1", auth=("admin", "nope")).status_code == 401
    # the disabled operator account can't log in either
    assert get(client, f"{V1}/Systems/1", auth=("operator", "operator1")).status_code == 401


def test_trailing_slash_and_404(client):
    assert get(client, f"{V1}/Systems/").json()["Members@odata.count"] == 1
    res = get(client, f"{V1}/Systems/2")
    assert res.status_code == 404
    assert error_id(res) == "ResourceNotFound"
    assert get(client, f"{V1}/NotAThing").status_code == 404


def test_session_login_and_logout(client):
    bad = client.post(f"{V1}/SessionService/Sessions", json={"UserName": "admin", "Password": "x"})
    assert bad.status_code == 401
    res = client.post(
        f"{V1}/SessionService/Sessions", json={"UserName": "admin", "Password": "admin"}
    )
    assert res.status_code == 201
    token, where = res.headers["X-Auth-Token"], res.headers["Location"]
    hdr = {"X-Auth-Token": token}
    assert client.get(f"{V1}/Systems/1", headers=hdr).status_code == 200
    assert where in [m["@odata.id"] for m in client.get(
        f"{V1}/SessionService/Sessions", headers=hdr).json()["Members"]]  # fmt: skip
    assert client.delete(where, headers=hdr).status_code == 200
    assert client.get(f"{V1}/Systems/1", headers=hdr).status_code == 401


def test_read_only_user_can_look_but_not_touch(client, node_store):
    with session(node_store) as s:
        u = next(x for x in s.node.manager.users if x.name == "operator")
        u.enabled, u.privilege = True, "USER"
    viewer = ("operator", "operator1")
    assert get(client, f"{V1}/Systems/1", auth=viewer).status_code == 200
    res = post(client, f"{V1}/Systems/1/Actions/ComputerSystem.Reset", {"ResetType": "On"}, viewer)
    assert res.status_code == 403
    assert error_id(res) == "InsufficientPrivilege"
    # but they can change their own password
    res = client.patch(f"{V1}/AccountService/Accounts/{u.id}", json={"Password": "new1"},
                       auth=viewer)  # fmt: skip
    assert res.status_code == 200
    assert get(client, f"{V1}/Systems/1", auth=("operator", "new1")).status_code == 200


# what it shows


def test_system_and_chassis_look_healthy_on_a_fresh_node(client):
    sys1 = get(client, f"{V1}/Systems/1").json()
    assert sys1["PowerState"] == "On"
    assert sys1["Status"]["Health"] == "OK"
    assert sys1["Boot"]["BootOrder"][0] == "Boot0000"
    assert get(client, f"{V1}/Chassis/1").json()["Status"]["Health"] == "OK"
    sensors = members(client, f"{V1}/Chassis/1/Sensors")
    one = get(client, sensors[0]).json()
    assert {"Reading", "ReadingUnits", "Status"} <= set(one)


def test_nic_x8_shows_in_pcie_devices(client):
    start("nic-x8")
    nic = get(client, f"{V1}/Systems/1/PCIeDevices/SLOT2").json()
    assert nic["PCIeInterface"]["LanesInUse"] == 8
    assert nic["PCIeInterface"]["MaxLanes"] == 16
    assert nic["Status"]["Health"] == "Warning"


def test_psu_lost_input(client):
    start("psu-redundancy")
    psu = get(client, f"{V1}/Chassis/1/PowerSubsystem/PowerSupplies/PSU2").json()
    assert psu["LineInputStatus"] == "LossOfInput"
    assert psu["Status"]["Health"] == "Critical"
    ok = get(client, f"{V1}/Chassis/1/PowerSubsystem/PowerSupplies/PSU1").json()
    assert ok["LineInputStatus"] == "Normal"


def test_nvme_drop_shows_in_drive_and_function(client):
    start("nvme-readonly")
    drv = get(client, f"{V1}/Systems/1/Storage/1/Drives/0").json()
    assert drv["Status"] == {"State": "UnavailableOffline", "Health": "Critical"}
    fn = get(client, f"{V1}/Systems/1/PCIeDevices/SLOT1/PCIeFunctions/0").json()
    assert fn["VendorId"] == "0xffff"


def test_sel_entries_and_paging(client):
    path = f"{V1}/Managers/1/LogServices/SEL/Entries"
    full = get(client, path).json()
    n = full["Members@odata.count"]
    assert n == len(full["Members"]) > 2
    page = get(client, path, params={"$top": 2}).json()
    assert len(page["Members"]) == 2
    assert page["Members@odata.nextLink"].endswith("$skip=2")
    rest = get(client, path, params={"$skip": 2}).json()["Members"]
    assert [m["Id"] for m in page["Members"] + rest] == [m["Id"] for m in full["Members"]]
    one = full["Members"][0]
    assert get(client, one["@odata.id"]).json() == one
    assert "SensorNumber" in one


# what it does


def test_reset_actions(client, clk):
    path = f"{V1}/Systems/1/Actions/ComputerSystem.Reset"
    res = post(client, path, {"ResetType": "Sideways"})
    assert res.status_code == 400
    assert error_id(res) == "ActionParameterValueNotInList"
    assert error_id(post(client, path, {})) == "ActionParameterMissing"

    assert post(client, path, {"ResetType": "ForceOff"}).status_code == 200
    assert get(client, f"{V1}/Systems/1").json()["PowerState"] == "Off"
    res = post(client, path, {"ResetType": "ForceOff"})
    assert res.status_code == 409
    assert "already powered off" in res.json()["error"]["message"]
    assert post(client, path, {"ResetType": "On"}).status_code == 200
    assert get(client, f"{V1}/Systems/1").json()["PowerState"] == "On"


def test_patch_boot_override_and_led(client, node_store):
    res = client.patch(f"{V1}/Systems/1", auth=ADMIN, json={
        "Boot": {"BootSourceOverrideTarget": "Pxe"}, "LocationIndicatorActive": True})  # fmt: skip
    assert res.status_code == 200
    assert res.json()["Boot"]["BootSourceOverrideEnabled"] == "Once"
    assert res.json()["LocationIndicatorActive"] is True
    with session(node_store) as s:
        assert s.node.system.boot_override == "pxe"
        assert not s.node.system.boot_override_persistent

    res = client.patch(f"{V1}/Systems/1", auth=ADMIN, json={"Boot": {"BootOrder": ["Boot0009"]}})
    assert res.status_code == 400
    res = client.patch(f"{V1}/Systems/1", auth=ADMIN, json={"PowerState": "Off"})
    assert error_id(res) == "PropertyNotWritable"
    res = client.patch(f"{V1}/Systems/1", auth=ADMIN, json={"Turbo": 1})
    assert error_id(res) == "PropertyUnknown"

    res = client.patch(
        f"{V1}/Systems/1", auth=ADMIN, json={"Boot": {"BootSourceOverrideEnabled": "Disabled"}}
    )
    assert res.json()["Boot"]["BootSourceOverrideTarget"] == "None"


def test_clear_sel(client):
    res = post(client, f"{V1}/Managers/1/LogServices/SEL/Actions/LogService.ClearLog")
    assert res.status_code == 200
    entries = get(client, f"{V1}/Managers/1/LogServices/SEL/Entries").json()["Members"]
    assert len(entries) == 1
    assert "cleared" in entries[0]["Message"]


def test_bmc_reset_makes_the_service_go_away_for_a_bit(client, clk):
    assert post(client, f"{V1}/Managers/1/Actions/Manager.Reset").status_code == 200
    res = get(client, f"{V1}/Systems/1")
    assert res.status_code == 503
    assert res.headers["Retry-After"] == "30"
    clk.advance(300)
    assert get(client, f"{V1}/Systems/1").status_code == 200


def test_not_initialized(store):
    c = Client(store)
    res = c.get(f"{V1}/")
    assert res.status_code == 503
    assert "lab init" in res.json()["error"]["message"]


# grading sees it


def test_redfish_evidence():
    ev = scenarios.evidence_of
    assert ev("redfish", f"GET {V1}/Managers/1/LogServices/SEL/Entries") == {"sel"}
    assert ev("redfish", f"GET {V1}/Chassis/1/Sensors/inlet_temp") == {"sensors"}
    assert ev("redfish", f"GET {V1}/Systems/1/PCIeDevices/SLOT2") == {"pcie"}
    assert ev("redfish", f"GET {V1}/Systems/1") == {"chassis"}
    assert ev("redfish", f"POST {V1}/Systems/1/Actions/ComputerSystem.Reset") == set()
    clear = f"POST {V1}/Managers/1/LogServices/SEL/Actions/LogService.ClearLog"
    assert scenarios.is_sel_clear("redfish", clear)
    assert not scenarios.is_sel_clear("redfish", f"GET {V1}/Managers/1/LogServices/SEL")


def test_nic_ticket_worked_over_redfish_only(client, node_store, clk):
    start("nic-x8")
    get(client, f"{V1}/Managers/1/LogServices/SEL/Entries")
    get(client, f"{V1}/Chassis/1/Sensors")
    get(client, f"{V1}/Systems/1")
    assert get(client, f"{V1}/Systems/1/PCIeDevices/SLOT2").json()["PCIeInterface"][
        "LanesInUse"] == 8  # fmt: skip
    path = f"{V1}/Systems/1/Actions/ComputerSystem.Reset"
    assert post(client, path, {"ResetType": "GracefulShutdown"}).status_code == 200
    clk.advance(30)
    assert "Reseated SLOT2" in lab("hw", "reseat", "SLOT2").output
    assert post(client, path, {"ResetType": "On"}).status_code == 200
    wait_for_os(clk, node_store)
    nic = get(client, f"{V1}/Systems/1/PCIeDevices/SLOT2").json()
    assert nic["PCIeInterface"]["LanesInUse"] == 16
    assert "Clean fix: 100/100" in submit("--cause", "2")


# curl on the BMC


@pytest.fixture
def bmc(node_store, capsys, monkeypatch):
    monkeypatch.setenv("TRIAGELAB_FAST", "1")

    def _run(line):
        parts = shlex.split(line)
        code = run("bmc", parts[0], parts[1:], store=node_store)
        out = capsys.readouterr()
        return code, out.out, out.err

    return _run


URL = "https://localhost/redfish/v1"


def test_curl_needs_k_for_the_self_signed_cert(bmc):
    code, out, err = bmc(f"curl -u admin:admin {URL}/Systems/1")
    assert code == 60
    assert "self-signed certificate" in err
    code, out, err = bmc(f"curl -s -u admin:admin {URL}/Systems/1")
    assert (code, out, err) == (60, "", "")


def test_curl_reads_pretty_json(bmc):
    code, out, err = bmc(f"curl -k -u admin:admin {URL}/Systems/1")
    assert code == 0
    assert '\n    "PowerState": "On",' in out  # indented like a BMC sends it
    assert json.loads(out)["Status"]["Health"] == "OK"
    # bundled flags and the BMC's own IP work too
    code, out, _ = bmc("curl -sku admin:admin https://192.0.2.10/redfish/v1/Chassis/1")
    assert json.loads(out)["Id"] == "1"


def test_curl_post_patch_and_headers(bmc, node_store):
    reset = f"{URL}/Systems/1/Actions/ComputerSystem.Reset"
    code, out, _ = bmc(
        f"curl -sk -u admin:admin -X POST {reset} "
        "-H 'Content-Type: application/json' -d '{\"ResetType\": \"ForceOff\"}'"
    )
    assert "Base.1.16.0.Success" in out
    with session(node_store) as s:
        assert s.node.system.power_state.value == "Off"
    code, out, _ = bmc(
        f"curl -ski -u admin:admin -X PATCH {URL}/Systems/1 "
        '--json \'{"Boot": {"BootSourceOverrideTarget": "BiosSetup"}}\''
    )
    assert out.startswith("HTTP/1.1 200 OK\r\n")
    assert "OData-Version: 4.0" in out
    with session(node_store) as s:
        assert s.node.system.boot_override == "bios"


def test_curl_errors_and_fail_flag(bmc):
    code, out, _ = bmc(f"curl -sk {URL}/Systems/1")
    assert code == 0 and "NoValidSession" in out
    code, out, err = bmc(f"curl -skf {URL}/Systems/1")
    assert (code, out) == (22, "")
    code, _, err = bmc("curl -k http://localhost/redfish/v1")
    assert code == 7 and "port 80" in err
    code, _, err = bmc("curl -k https://example.com/")
    assert code == 6
    code, _, err = bmc(f"curl --bogus {URL}")
    assert code == 1 and "is unknown" in err


def test_curl_token_survives_between_commands(bmc, clk):
    login = (
        f"curl -sk -i -X POST {URL}/SessionService/Sessions -H 'Content-Type: application/json' "
        '-d \'{"UserName": "admin", "Password": "admin"}\''
    )
    code, out, _ = bmc(login)
    token = next(ln.split(": ")[1] for ln in out.split("\r\n") if ln.startswith("X-Auth-Token"))
    code, out, _ = bmc(f"curl -sk -H 'X-Auth-Token: {token}' {URL}/Systems/1")
    assert json.loads(out)["Id"] == "1"
    # a BMC reboot drops every session
    bmc(f"curl -sk -u admin:admin -X POST {URL}/Managers/1/Actions/Manager.Reset -d '{{}}'")
    clk.advance(300)
    code, out, _ = bmc(f"curl -sk -H 'X-Auth-Token: {token}' {URL}/Systems/1")
    assert "NoValidSession" in out


def test_curl_counts_as_evidence(bmc, node_store):
    bmc(f"curl -sk -u admin:admin {URL}/Managers/1/LogServices/SEL/Entries")
    with node_store.transaction() as tx:
        audit = tx.list_audit()
    assert ("redfish", "GET /redfish/v1/Managers/1/LogServices/SEL/Entries") in [
        (ch, cmd) for _, ch, cmd in audit
    ]
