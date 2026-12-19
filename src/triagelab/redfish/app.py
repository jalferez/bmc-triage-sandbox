"""The BMC's Redfish service. You reach it with curl from the BMC shell.

There's no web server: `curl` on the BMC hands the request straight to this
app (see client.py). Every request opens the node the same way the BMC tools
do: load, tick the sim to now, write an audit row on the "redfish" channel,
save. So the grader sees Redfish calls the same way it sees ipmitool.

Auth works like a real BMC: HTTP Basic with a BMC user, or a session token
from POST /redfish/v1/SessionService/Sessions sent back as X-Auth-Token.
Tokens are kept in the node database (each curl is its own process) and die
when the BMC reboots. The service root, /odata and $metadata are open,
everything else needs a login.
"""

from __future__ import annotations

import base64
import binascii
import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from triagelab.core import actions, eventsvc, firmware, runtime
from triagelab.core.actions import ActionError
from triagelab.core.models import IpmiUser, NodeState
from triagelab.core.runtime import Session
from triagelab.core.store import Store, StoreNotInitialized
from triagelab.redfish import resources as r
from triagelab.redfish import updates as u
from triagelab.redfish.errors import RedfishError, not_found, success
from triagelab.tools.ipmi.system import sel_sensor_number

CHANNEL = "redfish"

# Redfish roles in order; a privilege needs at least this role
_RANK = {"ReadOnly": 0, "Operator": 1, "Administrator": 2}
LOGIN = "ReadOnly"
CONFIGURE_COMPONENTS = "Operator"
CONFIGURE_MANAGER = "Administrator"


class PrettyJSON(JSONResponse):
    # BMCs send Redfish JSON indented, which is why curl output is readable as is
    def render(self, content: Any) -> bytes:
        return (json.dumps(content, indent=4, ensure_ascii=False) + "\n").encode()


@dataclass
class Caller:
    user: IpmiUser
    role: str
    session_id: str | None = None


# session tokens: {token: {"id": ..., "user": ..., "boot": ...}} in the meta table
TOKENS = "redfish_sessions"


def load_tokens(s: Session) -> dict[str, dict]:
    raw = json.loads(s.tx.get_meta(TOKENS, "{}") or "{}")
    boot = str(s.node.manager.booted_at)
    # a BMC reboot drops every session
    return {k: v for k, v in raw.items() if v.get("boot") == boot}


def save_tokens(s: Session, tokens: dict[str, dict]) -> None:
    s.tx.set_meta(TOKENS, json.dumps(tokens))


# auth


def _user(node: NodeState, name: str) -> IpmiUser | None:
    return next((u for u in node.manager.users if u.name == name and u.enabled), None)


def _check_password(node: NodeState, name: str, password: str) -> IpmiUser | None:
    u = _user(node, name)
    if u is None or not secrets.compare_digest(u.password, password):
        return None
    if u.privilege not in r.ROLE:
        return None  # CALLBACK / NO ACCESS can't use Redfish
    return u


def _no_session() -> RedfishError:
    return RedfishError(401, "NoValidSession")


def authenticate(request: Request, s: Session) -> Caller:
    node = s.node
    if token := request.headers.get("x-auth-token"):
        t = load_tokens(s).get(token)
        u = _user(node, t["user"]) if t else None
        if t is None or u is None or u.privilege not in r.ROLE:
            raise _no_session()
        return Caller(u, r.ROLE[u.privilege], t["id"])

    header = request.headers.get("authorization", "")
    scheme, _, blob = header.partition(" ")
    if scheme.lower() != "basic":
        raise _no_session()
    try:
        name, _, password = base64.b64decode(blob, validate=True).decode().partition(":")
    except (binascii.Error, UnicodeDecodeError):
        raise _no_session() from None
    u = _check_password(node, name, password)
    if u is None:
        raise _no_session()
    return Caller(u, r.ROLE[u.privilege])


def require(caller: Caller, role: str) -> None:
    if _RANK[caller.role] < _RANK[role]:
        raise RedfishError(403, "InsufficientPrivilege")


# one request = one session on the node


Handler = Callable[[Session, Caller | None], Any]


def run(request: Request, role: str | None, fn: Handler) -> Any:
    """Open the node, check the BMC is up and who's calling, then call fn.

    role None means no login needed. Errors raised by fn after the login still
    keep the audit row (the attempt happened), so they're held until the
    transaction is saved.
    """
    store: Store = request.app.state.store
    held: RedfishError | None = None
    try:
        with runtime.session(store, CHANNEL) as s:
            if not s.view.bmc_up:
                raise RedfishError(
                    503, "ServiceTemporarilyUnavailable", 30, detail="The BMC is rebooting."
                )
            caller = None
            if role is not None:
                caller = authenticate(request, s)
                require(caller, role)
            s.tx.audit(s.now, CHANNEL, f"{request.method} {request.url.path}")
            try:
                out = fn(s, caller)
            except RedfishError as e:
                held, out = e, None
            except ActionError as e:
                held, out = RedfishError(409, "OperationNotAllowed", detail=f"{e}."), None
    except StoreNotInitialized:
        raise RedfishError(
            503, "ServiceTemporarilyUnavailable", 30, detail="No node yet, run `lab init` first."
        ) from None
    if held:
        raise held
    return out


def _found(out: Any, kind: str, name: str) -> Any:
    if out is None:
        raise not_found(kind, name)
    return out


async def _body(request: Request) -> dict:
    raw = await request.body()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        raise RedfishError(400, "MalformedJSON") from None
    if not isinstance(data, dict):
        raise RedfishError(400, "MalformedJSON")
    return data


# writes


def _reset_system(s: Session, reset_type: str) -> dict:
    action = "ComputerSystem.Reset"
    if reset_type == "GracefulRestart":
        s.record(actions.reset_system(s.tx, s.node, s.now, "GracefulShutdown"))
        s.record(actions.reset_system(s.tx, s.node, s.now, "On"))
    else:
        if reset_type not in r.RESET_TYPES:
            raise RedfishError(
                400, "ActionParameterValueNotInList", reset_type, "ResetType", action
            )
        s.record(actions.reset_system(s.tx, s.node, s.now, reset_type))
    return success()


_BOOT_ENABLED = ("Disabled", "Once", "Continuous")
_SYSTEM_WRITABLE = {"Boot", "LocationIndicatorActive"}
_BOOT_WRITABLE = {
    "BootSourceOverrideTarget",
    "BootSourceOverrideEnabled",
    "BootSourceOverrideMode",
    "BootOrder",
    "BootNext",
}


def _boot_num(s: Session, prop: str, value: Any) -> int:
    fw = s.node.system.firmware
    num = None
    if isinstance(value, str) and value.startswith("Boot") and len(value) == 8:
        try:
            num = int(value[4:], 16)
        except ValueError:
            num = None
    if num is None or fw.option(num) is None:
        raise RedfishError(400, "PropertyValueNotInList", value, prop)
    return num


def patch_system(s: Session, body: dict) -> None:
    readable = r.system(s.node, s.view)
    for key in body:
        if key not in _SYSTEM_WRITABLE:
            msg = "PropertyNotWritable" if key in readable else "PropertyUnknown"
            raise RedfishError(400, msg, key)
    boot = body.get("Boot", {})
    if not isinstance(boot, dict):
        raise RedfishError(400, "PropertyValueTypeError", boot, "Boot")
    for key in boot:
        if key not in _BOOT_WRITABLE:
            raise RedfishError(400, "PropertyUnknown", f"Boot/{key}")

    # check everything first so a bad value changes nothing
    target = boot.get("BootSourceOverrideTarget")
    if target is not None and target not in r.BOOT_TARGETS:
        raise RedfishError(400, "PropertyValueNotInList", target, "BootSourceOverrideTarget")
    enabled = boot.get("BootSourceOverrideEnabled")
    if enabled is not None and enabled not in _BOOT_ENABLED:
        raise RedfishError(400, "PropertyValueNotInList", enabled, "BootSourceOverrideEnabled")
    mode = boot.get("BootSourceOverrideMode")
    if mode is not None and mode != "UEFI":
        raise RedfishError(400, "PropertyValueNotInList", mode, "BootSourceOverrideMode")
    order = boot.get("BootOrder")
    if order is not None:
        if not isinstance(order, list) or not order:
            raise RedfishError(400, "PropertyValueTypeError", order, "BootOrder")
        order = [_boot_num(s, "BootOrder", v) for v in order]
    nxt = boot.get("BootNext")
    if nxt is not None and nxt != "":
        nxt = _boot_num(s, "BootNext", nxt)
    led = body.get("LocationIndicatorActive")
    if led is not None and not isinstance(led, bool):
        raise RedfishError(400, "PropertyValueTypeError", led, "LocationIndicatorActive")

    sysm, fw = s.node.system, s.node.system.firmware
    if target is not None:
        sysm.boot_override = r.BOOT_TARGETS[target]
        if target != "None" and enabled is None and not sysm.boot_override_persistent:
            enabled = "Once"
    if enabled == "Disabled":
        sysm.boot_override = "none"
        sysm.boot_override_persistent = False
    elif enabled is not None:
        sysm.boot_override_persistent = enabled == "Continuous"
    if order is not None:
        fw.boot_order = order
    if nxt is not None:
        fw.boot_next = None if nxt == "" else nxt
    if led is not None:
        sysm.identify_forced, sysm.identify_until = led, None
    s.refresh()


def patch_account(s: Session, caller: Caller, uid: str, body: dict) -> dict:
    u = next((x for x in s.node.manager.users if str(x.id) == uid and x.name), None)
    if u is None:
        raise not_found("ManagerAccount", uid)
    own = u.id == caller.user.id
    if caller.role != "Administrator" and not (own and set(body) <= {"Password"}):
        raise RedfishError(403, "InsufficientPrivilege")
    for key, value in body.items():
        if key == "Password":
            if not isinstance(value, str) or not 1 <= len(value) <= 20:
                raise RedfishError(400, "PropertyValueTypeError", "******", "Password")
        elif key == "Enabled":
            if not isinstance(value, bool):
                raise RedfishError(400, "PropertyValueTypeError", value, "Enabled")
        elif key in {"UserName", "RoleId", "Locked"}:
            raise RedfishError(400, "PropertyNotWritable", key)
        else:
            raise RedfishError(400, "PropertyUnknown", key)
    if "Password" in body:
        u.password = body["Password"]
    if "Enabled" in body:
        u.enabled = body["Enabled"]
    return r.account(s.node, uid) or {}


# the app


def _collection(path: str, odata_type: str, name: str, ids: list[str]) -> dict:
    return r.collection(path, odata_type, name, [f"{path}/{i}" for i in ids])


def create_app(store: Store | None = None) -> FastAPI:
    app = FastAPI(
        title="triagelab Redfish",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
        default_response_class=PrettyJSON,
    )
    app.state.store = store or Store.open()

    @app.middleware("http")
    async def redfish_headers(request: Request, call_next):
        # /redfish/v1/Systems/ and /redfish/v1/Systems are the same resource
        path = request.scope["path"]
        if len(path) > 1 and path.endswith("/"):
            request.scope["path"] = path.rstrip("/")
        response = await call_next(request)
        response.headers["OData-Version"] = "4.0"
        return response

    @app.exception_handler(RedfishError)
    async def redfish_error(request: Request, exc: RedfishError):
        headers = {}
        if exc.http_status == 401:
            headers["WWW-Authenticate"] = 'Basic realm="triagelab"'
        if exc.http_status == 503:
            headers["Retry-After"] = "30"
        return PrettyJSON(exc.body(), status_code=exc.http_status, headers=headers)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        if exc.status_code == 405:
            err = RedfishError(405, "OperationNotAllowed")
        elif exc.status_code == 404:
            err = not_found("Resource", request.url.path)
        else:
            err = RedfishError(exc.status_code, "GeneralError")
        return PrettyJSON(err.body(), status_code=err.http_status)

    def get(path: str, role: str | None = LOGIN):
        """Register a GET whose handler takes (session, **path params)."""

        def wrap(fn):
            async def endpoint(request: Request):
                params = request.path_params
                return run(request, role, lambda s, _c: fn(s, **params))

            app.add_api_route(path, endpoint, methods=["GET"], name=fn.__name__)
            return fn

        return wrap

    # open

    @app.get("/redfish", include_in_schema=False)
    async def version():
        return {"v1": f"{r.V1}/"}

    @get(r.V1, role=None)
    def service_root(s):
        return r.service_root(s.node)

    @app.get(f"{r.V1}/odata")
    async def odata():
        return r.odata_doc()

    @app.get(f"{r.V1}/$metadata")
    async def metadata():
        return Response(r.metadata_xml(), media_type="application/xml")

    # systems

    @get(f"{r.V1}/Systems")
    def systems(s):
        return _collection(
            f"{r.V1}/Systems", "ComputerSystemCollection.ComputerSystemCollection",
            "Computer System Collection", ["1"],
        )  # fmt: skip

    @get(f"{r.V1}/Systems/{{sys_id}}")
    def system(s, sys_id):
        return _found(r.system(s.node, s.view) if sys_id == "1" else None, "System", sys_id)

    @get(f"{r.SYS}/Processors")
    def processors(s):
        return r.processors(s.node)

    @get(f"{r.SYS}/Processors/{{cpu_id}}")
    def processor(s, cpu_id):
        return _found(r.processor(s.node, s.view, cpu_id), "Processor", cpu_id)

    @get(f"{r.SYS}/Memory")
    def memory_collection(s):
        return r.memory_collection(s.node)

    @get(f"{r.SYS}/Memory/{{slot}}")
    def memory(s, slot):
        return _found(r.memory(s.node, s.view, slot), "Memory", slot)

    @get(f"{r.SYS}/Memory/{{slot}}/MemoryMetrics")
    def memory_metrics(s, slot):
        return _found(r.memory_metrics(s.node, s.view, slot), "MemoryMetrics", slot)

    @get(f"{r.SYS}/PCIeDevices")
    def pcie_devices(s):
        return r.pcie_devices(s.view)

    @get(f"{r.SYS}/PCIeDevices/{{dev_id}}")
    def pcie_device(s, dev_id):
        return _found(r.pcie_device(s.view, dev_id), "PCIeDevice", dev_id)

    @get(f"{r.SYS}/PCIeDevices/{{dev_id}}/PCIeFunctions")
    def pcie_functions(s, dev_id):
        return _found(r.pcie_functions(s.view, dev_id), "PCIeDevice", dev_id)

    @get(f"{r.SYS}/PCIeDevices/{{dev_id}}/PCIeFunctions/{{fn}}")
    def pcie_function(s, dev_id, fn):
        return _found(r.pcie_function(s.view, dev_id, fn), "PCIeFunction", fn)

    @get(f"{r.SYS}/Storage")
    def storage_collection(s):
        return r.storage_collection()

    @get(f"{r.SYS}/Storage/{{st_id}}")
    def storage(s, st_id):
        return _found(r.storage(s.view) if st_id == "1" else None, "Storage", st_id)

    @get(f"{r.SYS}/Storage/1/Drives/{{drive_id}}")
    def drive(s, drive_id):
        return _found(r.drive(s.view) if drive_id == "0" else None, "Drive", drive_id)

    @app.post(f"{r.SYS}/Actions/ComputerSystem.Reset")
    async def system_reset(request: Request):
        body = await _body(request)
        reset_type = body.get("ResetType")
        if reset_type is None:
            raise RedfishError(400, "ActionParameterMissing", "ComputerSystem.Reset", "ResetType")
        return run(request, CONFIGURE_COMPONENTS, lambda s, _c: _reset_system(s, reset_type))

    @app.patch(f"{r.V1}/Systems/{{sys_id}}")
    async def system_patch(request: Request, sys_id: str):
        body = await _body(request)

        def fn(s, _c):
            if sys_id != "1":
                raise not_found("System", sys_id)
            patch_system(s, body)
            return r.system(s.node, s.view)

        return run(request, CONFIGURE_COMPONENTS, fn)

    # chassis

    @get(f"{r.V1}/Chassis")
    def chassis_collection(s):
        return _collection(
            f"{r.V1}/Chassis", "ChassisCollection.ChassisCollection", "Chassis Collection", ["1"]
        )

    @get(f"{r.V1}/Chassis/{{ch_id}}")
    def chassis(s, ch_id):
        return _found(r.chassis(s.node, s.view) if ch_id == "1" else None, "Chassis", ch_id)

    @get(f"{r.CHASSIS}/Sensors")
    def sensors(s):
        return r.sensors(s.node)

    @get(f"{r.CHASSIS}/Sensors/{{sid}}")
    def sensor(s, sid):
        return _found(r.sensor(s.node, s.view, sid), "Sensor", sid)

    @get(f"{r.CHASSIS}/PowerSubsystem")
    def power_subsystem(s):
        return r.power_subsystem(s.node, s.view)

    @get(f"{r.CHASSIS}/PowerSubsystem/PowerSupplies")
    def power_supplies(s):
        return r.power_supplies(s.node)

    @get(f"{r.CHASSIS}/PowerSubsystem/PowerSupplies/{{psu_id}}")
    def power_supply(s, psu_id):
        return _found(r.power_supply(s.node, s.view, psu_id), "PowerSupply", psu_id)

    @get(f"{r.CHASSIS}/PowerSubsystem/PowerSupplies/{{psu_id}}/Metrics")
    def power_supply_metrics(s, psu_id):
        return _found(r.power_supply_metrics(s.node, s.view, psu_id), "PowerSupply", psu_id)

    @get(f"{r.CHASSIS}/ThermalSubsystem")
    def thermal_subsystem(s):
        return r.thermal_subsystem(s.view)

    @get(f"{r.CHASSIS}/ThermalSubsystem/LeakDetection")
    def leak_detection(s):
        return r.leak_detection(s.node, s.view)

    @get(f"{r.CHASSIS}/ThermalSubsystem/LeakDetection/LeakDetectors")
    def leak_detectors(s):
        return r.leak_detectors(s.node)

    @get(f"{r.CHASSIS}/ThermalSubsystem/LeakDetection/LeakDetectors/{{det_id}}")
    def leak_detector(s, det_id):
        return _found(r.leak_detector(s.node, s.view, det_id), "LeakDetector", det_id)

    # managers

    @get(f"{r.V1}/Managers")
    def managers(s):
        return _collection(
            f"{r.V1}/Managers", "ManagerCollection.ManagerCollection", "Manager Collection", ["1"]
        )

    @get(f"{r.V1}/Managers/{{mgr_id}}")
    def manager(s, mgr_id):
        return _found(r.manager(s.node, s.view) if mgr_id == "1" else None, "Manager", mgr_id)

    @get(f"{r.MGR}/NetworkProtocol")
    def network_protocol(s):
        return r.network_protocol(s.node)

    @get(f"{r.MGR}/EthernetInterfaces")
    def ethernet_interfaces(s):
        return r.ethernet_interfaces()

    @get(f"{r.MGR}/EthernetInterfaces/{{eth_id}}")
    def ethernet_interface(s, eth_id):
        found = r.ethernet_interface(s.node) if eth_id == "eth0" else None
        return _found(found, "EthernetInterface", eth_id)

    @get(f"{r.MGR}/LogServices")
    def log_services(s):
        return r.log_services()

    @get(f"{r.MGR}/LogServices/{{log_id}}")
    def log_service(s, log_id):
        return _found(r.log_service(s.node, s.view, log_id), "LogService", log_id)

    def _entries(s: Session, log_id: str):
        return s.tx.list_log(r.LOG_SOURCE[log_id])

    def _entry(s: Session, log_id: str, e) -> dict:
        num = sel_sensor_number(s.node, e) if log_id == "SEL" else None
        return r.log_entry(s.node, log_id, e, num)

    @app.get(f"{r.MGR}/LogServices/{{log_id}}/Entries")
    async def log_entries(request: Request, log_id: str):
        try:
            skip = int(request.query_params.get("$skip", 0))
            top = request.query_params.get("$top")
            top = int(top) if top is not None else None
        except ValueError:
            raise RedfishError(400, "GeneralError", detail="$skip and $top take numbers.") from None

        def fn(s, _c):
            if log_id not in r.LOGS:
                raise not_found("LogService", log_id)
            entries = _entries(s, log_id)
            page = entries[skip:] if top is None else entries[skip : skip + top]
            path = f"{r.MGR}/LogServices/{log_id}/Entries"
            out = {
                "@odata.id": path,
                "@odata.type": "#LogEntryCollection.LogEntryCollection",
                "Name": f"{r.LOGS[log_id][0]} Entries",
                "Members@odata.count": len(entries),
                "Members": [_entry(s, log_id, e) for e in page],
            }
            if skip + len(page) < len(entries):
                out["Members@odata.nextLink"] = f"{path}?$skip={skip + len(page)}"
            return out

        return run(request, LOGIN, fn)

    @get(f"{r.MGR}/LogServices/{{log_id}}/Entries/{{entry_id}}")
    def log_entry(s, log_id, entry_id):
        if log_id not in r.LOGS:
            raise not_found("LogService", log_id)
        e = next((x for x in _entries(s, log_id) if str(x.id) == entry_id), None)
        return _entry(s, log_id, _found(e, "LogEntry", entry_id))

    @app.post(f"{r.MGR}/LogServices/{{log_id}}/Actions/LogService.ClearLog")
    async def clear_log(request: Request, log_id: str):
        def fn(s, _c):
            if log_id != "SEL":
                raise RedfishError(400, "ActionNotSupported", "LogService.ClearLog")
            s.record(actions.clear_sel(s.tx, s.node, s.now))
            return success()

        return run(request, CONFIGURE_MANAGER, fn)

    @app.post(f"{r.MGR}/Actions/Manager.Reset")
    async def manager_reset(request: Request):
        body = await _body(request)
        reset_type = body.get("ResetType", "GracefulRestart")
        if reset_type not in ("GracefulRestart", "ForceRestart"):
            raise RedfishError(
                400, "ActionParameterValueNotInList", reset_type, "ResetType", "Manager.Reset"
            )

        def fn(s, _c):
            s.record(actions.reset_bmc(s.tx, s.node, s.now))
            return success()

        return run(request, CONFIGURE_MANAGER, fn)

    # firmware

    @get(u.UPDATE)
    def update_service(s):
        return u.update_service(s.node)

    @get(u.INVENTORY)
    def firmware_inventory(s):
        return u.firmware_inventory(s.node)

    @get(f"{u.INVENTORY}/{{item}}")
    def inventory_item(s, item):
        return _found(u.inventory_item(s.node, s.view, item), "SoftwareInventory", item)

    @app.post(f"{u.UPDATE}/Actions/UpdateService.SimpleUpdate")
    async def simple_update(request: Request):
        body = await _body(request)
        action = "UpdateService.SimpleUpdate"
        image = body.get("ImageURI")
        if not isinstance(image, str):
            raise RedfishError(400, "ActionParameterMissing", action, "ImageURI")
        targets = body.get("Targets", [])
        if not isinstance(targets, list) or not all(isinstance(t, str) for t in targets):
            raise RedfishError(400, "PropertyValueTypeError", targets, "Targets")
        proto = body.get("TransferProtocol")
        if proto is not None and proto not in ("HTTP", "HTTPS"):
            raise RedfishError(400, "ActionParameterValueNotInList", proto, "TransferProtocol",
                               action)  # fmt: skip

        def fn(s, _c):
            psu_ok = {p.id: p.id not in s.view.psu_off for p in s.node.chassis.psus}
            try:
                task = firmware.start(s.tx, s.node, s.now, image, targets, psu_ok)
            except firmware.UpdateError as e:
                code = 409 if e.conflict else 400
                raise RedfishError(code, "GeneralError", detail=str(e)) from None
            if task.state == "Running":
                s.tx.audit(s.now, "fw", f"firmware:{task.component}")
            return task

        task = run(request, CONFIGURE_MANAGER, fn)
        where = f"{u.TASKS}/{task.id}"
        return PrettyJSON(u.task(task, task.created), status_code=202, headers={"Location": where})

    @get(f"{r.V1}/TaskService")
    def task_service(s):
        return u.task_service(s.node, s.now)

    @get(u.TASKS)
    def tasks(s):
        return u.tasks(s.node)

    @get(f"{u.TASKS}/{{tid}}")
    def task(s, tid):
        t = next((x for x in s.node.updates.tasks if str(x.id) == tid), None)
        return u.task(_found(t, "Task", tid), s.now)

    # events

    @get(r.EVENTS)
    def event_service(s):
        return r.event_service()

    @get(f"{r.EVENTS}/Subscriptions")
    def subscriptions(s):
        return _collection(
            f"{r.EVENTS}/Subscriptions", "EventDestinationCollection.EventDestinationCollection",
            "Event Subscriptions", list(eventsvc.subscriptions(s.tx)),
        )  # fmt: skip

    @get(f"{r.EVENTS}/Subscriptions/{{sid}}")
    def subscription(s, sid):
        sub = eventsvc.subscriptions(s.tx).get(sid)
        return r.event_destination(sid, _found(sub, "EventDestination", sid))

    @app.post(f"{r.EVENTS}/Subscriptions")
    async def subscribe(request: Request):
        body = await _body(request)

        def fn(s, _c):
            try:
                return eventsvc.subscribe(s.tx, s.now, body)
            except eventsvc.SubscriptionError as e:
                raise RedfishError(400, "GeneralError", detail=str(e)) from None

        sid, sub = run(request, CONFIGURE_MANAGER, fn)
        return PrettyJSON(
            r.event_destination(sid, sub),
            status_code=201,
            headers={"Location": f"{r.EVENTS}/Subscriptions/{sid}"},
        )

    @app.delete(f"{r.EVENTS}/Subscriptions/{{sid}}")
    async def unsubscribe(request: Request, sid: str):
        def fn(s, _c):
            if not eventsvc.unsubscribe(s.tx, sid):
                raise not_found("EventDestination", sid)
            return success()

        return run(request, CONFIGURE_MANAGER, fn)

    @app.post(f"{r.EVENTS}/Actions/EventService.SubmitTestEvent")
    async def test_event(request: Request):
        body = await _body(request)

        def fn(s, _c):
            eventsvc.submit_test_event(s.tx, s.now, body)
            return success()

        return run(request, CONFIGURE_MANAGER, fn)

    # sessions

    @get(f"{r.V1}/SessionService")
    def session_service(s):
        return r.session_service()

    @get(f"{r.V1}/SessionService/Sessions")
    def sessions(s):
        ids = [t["id"] for t in load_tokens(s).values()]
        return _collection(
            f"{r.V1}/SessionService/Sessions", "SessionCollection.SessionCollection",
            "Session Collection", ids,
        )  # fmt: skip

    def _token_for(s: Session, sid: str) -> tuple[str, dict] | None:
        return next(((k, t) for k, t in load_tokens(s).items() if t["id"] == sid), None)

    @get(f"{r.V1}/SessionService/Sessions/{{sid}}")
    def session(s, sid):
        hit = _found(_token_for(s, sid), "Session", sid)
        return r.session_resource(sid, hit[1]["user"])

    @app.post(f"{r.V1}/SessionService/Sessions")
    async def login(request: Request):
        body = await _body(request)
        for key in ("UserName", "Password"):
            if not isinstance(body.get(key), str):
                raise RedfishError(400, "ActionParameterMissing", "Session create", key)

        def fn(s, _c):
            u = _check_password(s.node, body["UserName"], body["Password"])
            if u is None:
                raise RedfishError(
                    401, "ResourceAtUriUnauthorized", request.url.path, "bad user name or password"
                )
            sid = secrets.token_hex(8)
            token = secrets.token_hex(16)
            tokens = load_tokens(s)
            tokens[token] = {"id": sid, "user": u.name, "boot": str(s.node.manager.booted_at)}
            save_tokens(s, tokens)
            return sid, token, u.name

        sid, token, name = run(request, None, fn)
        where = f"{r.V1}/SessionService/Sessions/{sid}"
        return PrettyJSON(
            r.session_resource(sid, name),
            status_code=201,
            headers={"X-Auth-Token": token, "Location": where},
        )

    @app.delete(f"{r.V1}/SessionService/Sessions/{{sid}}")
    async def logout(request: Request, sid: str):
        def fn(s, caller):
            hit = _found(_token_for(s, sid), "Session", sid)
            if hit[1]["user"] != caller.user.name and caller.role != "Administrator":
                raise RedfishError(403, "InsufficientPrivilege")
            tokens = load_tokens(s)
            del tokens[hit[0]]
            save_tokens(s, tokens)
            return success()

        return run(request, LOGIN, fn)

    # accounts

    @get(f"{r.V1}/AccountService")
    def account_service(s):
        return r.account_service()

    @get(f"{r.V1}/AccountService/Accounts")
    def accounts(s):
        return r.accounts(s.node)

    @get(f"{r.V1}/AccountService/Accounts/{{uid}}")
    def account(s, uid):
        return _found(r.account(s.node, uid), "ManagerAccount", uid)

    @app.patch(f"{r.V1}/AccountService/Accounts/{{uid}}")
    async def account_patch(request: Request, uid: str):
        body = await _body(request)
        return run(request, LOGIN, lambda s, c: patch_account(s, c, uid, body))

    return app
