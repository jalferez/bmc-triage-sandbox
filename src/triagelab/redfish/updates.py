"""UpdateService, FirmwareInventory and TaskService resources.

Standard DMTF shapes: SimpleUpdate takes an ImageURI (the BMC pulls the image
itself) and Targets, answers 202 with a task, and you poll the task until it's
Completed or Exception. The firmware history is a LogService on the manager.
"""

from __future__ import annotations

from datetime import datetime

from triagelab.core import firmware
from triagelab.core.derive import View
from triagelab.core.models import FwTask, NodeState
from triagelab.redfish.resources import CHASSIS, MGR, SYS, V1, VENDOR, collection, link, status

UPDATE = f"{V1}/UpdateService"
INVENTORY = f"{UPDATE}/FirmwareInventory"
TASKS = f"{V1}/TaskService/Tasks"

_NAMES = {
    "BMC": "BMC Firmware",
    "BIOS": "System BIOS",
    "PSU1": "PSU1 Firmware",
    "PSU2": "PSU2 Firmware",
    "NIC": "NX-100 NIC Firmware (SLOT2)",
    "NVME": "NV-4 NVMe SSD Firmware (SLOT1)",
    "GPU": "SX-40 GPU Firmware (GPU0-GPU3)",
}
_RELATED = {
    "BMC": MGR,
    "BIOS": SYS,
    "PSU1": f"{CHASSIS}/PowerSubsystem/PowerSupplies/PSU1",
    "PSU2": f"{CHASSIS}/PowerSubsystem/PowerSupplies/PSU2",
    "NIC": f"{SYS}/PCIeDevices/SLOT2",
    "NVME": f"{SYS}/Storage/1/Drives/0",
    "GPU": [f"{SYS}/Processors/GPU{i}" for i in range(4)],
}
STAGED = "-Staged"


def _related(comp: str) -> list[str]:
    r = _RELATED[comp]
    return r if isinstance(r, list) else [r]


def _iso(ts: datetime | None) -> str | None:
    return ts.isoformat(timespec="seconds") if ts else None


def update_service(node: NodeState) -> dict:
    return {
        "@odata.id": UPDATE,
        "@odata.type": "#UpdateService.v1_11_0.UpdateService",
        "Id": "UpdateService",
        "Name": "Update Service",
        "ServiceEnabled": True,
        "Status": status(),
        "FirmwareInventory": link(INVENTORY),
        "Actions": {
            "#UpdateService.SimpleUpdate": {
                "target": f"{UPDATE}/Actions/UpdateService.SimpleUpdate",
                "TransferProtocol@Redfish.AllowableValues": ["HTTP", "HTTPS"],
            }
        },
    }


def inventory_ids(node: NodeState) -> list[str]:
    ids = list(firmware.COMPONENTS)
    return ids + [f"{c}{STAGED}" for c in node.updates.staged]


def firmware_inventory(node: NodeState) -> dict:
    return collection(
        INVENTORY,
        "SoftwareInventoryCollection.SoftwareInventoryCollection",
        "Firmware Inventory Collection",
        [f"{INVENTORY}/{i}" for i in inventory_ids(node)],
    )


def inventory_item(node: NodeState, view: View, item: str) -> dict | None:
    comp = item.removesuffix(STAGED)
    if comp not in firmware.COMPONENTS or item not in inventory_ids(node):
        return None
    fam = firmware.family(comp)
    staged = item.endswith(STAGED)
    version = node.updates.staged[comp] if staged else firmware.installed(node, comp)
    rel = fam.release(version)
    state = "Enabled"
    if staged:
        state = "StandbyOffline"
    elif firmware.busy(node, comp):
        state = "Updating"
    out = {
        "@odata.id": f"{INVENTORY}/{item}",
        "@odata.type": "#SoftwareInventory.v1_10_0.SoftwareInventory",
        "Id": item,
        "Name": _NAMES[comp] + (" (staged)" if staged else ""),
        "Manufacturer": VENDOR,
        "Version": version,
        "SoftwareId": fam.key,
        "ReleaseDate": f"{rel.date}T00:00:00+00:00" if rel else None,
        "Updateable": True,
        "Status": status(state, "OK"),
        "RelatedItem": [link(x) for x in _related(comp)],
    }
    if staged:
        out["Description"] = "Staged image, goes live at the next host reset"
    return out


# tasks

_TASK_STATUS = {"Running": "OK", "Completed": "OK", "Exception": "Critical"}


def task_service(node: NodeState, now: datetime) -> dict:
    return {
        "@odata.id": f"{V1}/TaskService",
        "@odata.type": "#TaskService.v1_2_0.TaskService",
        "Id": "TaskService",
        "Name": "Task Service",
        "ServiceEnabled": True,
        "DateTime": _iso(now),
        "CompletedTaskOverWritePolicy": "Oldest",
        "Status": status(),
        "Tasks": link(TASKS),
    }


def tasks(node: NodeState) -> dict:
    return collection(
        TASKS,
        "TaskCollection.TaskCollection",
        "Task Collection",
        [f"{TASKS}/{t.id}" for t in node.updates.tasks],
    )


def task(t: FwTask, now: datetime) -> dict:
    msgs = [
        {
            "@odata.type": "#Message.v1_1_1.Message",
            "MessageId": "Update.1.0.0.UpdateInProgress"
            if i < len(t.messages) - 1 or t.state == "Running"
            else ("Update.1.0.0.UpdateSuccessful" if t.state == "Completed"
                  else "Update.1.0.0.ApplyFailed"),
            "Message": m,
            "MessageSeverity": "OK" if t.state != "Exception" else "Critical",
        }
        for i, m in enumerate(t.messages)
    ]  # fmt: skip
    return {
        "@odata.id": f"{TASKS}/{t.id}",
        "@odata.type": "#Task.v1_7_0.Task",
        "Id": str(t.id),
        "Name": f"Firmware update: {t.component}" + (f" to {t.version}" if t.version else ""),
        "TaskState": t.state,
        "TaskStatus": _TASK_STATUS[t.state],
        "PercentComplete": firmware.percent(t, now),
        "StartTime": _iso(t.created),
        "EndTime": _iso(t.ended),
        "Payload": {
            "TargetUri": f"{UPDATE}/Actions/UpdateService.SimpleUpdate",
            "HttpOperation": "POST",
            "JsonBody": f'{{"ImageURI": "{t.image}", "Targets": ["{INVENTORY}/{t.component}"]}}',
        },
        "Messages": msgs,
    }
