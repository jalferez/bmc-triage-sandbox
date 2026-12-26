"""Firmware: what's installed, what's on the repo, and updates over time.

An update is a task that moves through the same steps a real BMC goes
through: download the image, flash it, then either reboot the BMC, stage it
for the next host reset (BIOS, NIC, SSD) or bounce the PSU. The sim calls
advance() on every tick, so a BMC update really takes a couple of minutes and
the BMC really goes away while it reboots.

Every version change lands in the firmware history log, the SEL (Version
Change) and the BMC journal. Releases with a known issue inject it as a fault
when they're installed, and resolve it when they're replaced.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import cache
from importlib import resources
from urllib.parse import urlsplit

import yaml

from triagelab.core.bootlog import journal
from triagelab.core.models import (
    Firmware,
    FwTask,
    LogEntry,
    LogName,
    NodeState,
    Severity,
)
from triagelab.core.store import Tx

REPO_HOST = "fwrepo.lab"
DOWNLOAD_S = 15.0
FWUPD = ("sbx-fwupd", 377)

# FirmwareInventory id -> family in firmware.yaml
COMPONENTS = {
    "BMC": "bmc",
    "BIOS": "bios",
    "PSU1": "psu",
    "PSU2": "psu",
    "NIC": "nic",
    "NVME": "nvme",
    "GPU": "gpu",
}
# boot order Setup defaults give you: network first, the OS disk last
DEFAULT_BOOT_ORDER = [1, 2, 3, 4, 0]


class UpdateError(ValueError):
    """The update can't start. conflict=True means 'not now' rather than 'bad request'."""

    def __init__(self, msg: str, conflict: bool = False) -> None:
        super().__init__(msg)
        self.conflict = conflict


@dataclass(frozen=True)
class Release:
    version: str
    date: str
    image: str
    notes: str
    issue: dict | None = None
    loads_defaults: bool = False


@dataclass(frozen=True)
class Family:
    key: str
    name: str
    targets: list[str]
    apply: str  # bmc | host_reset | psu
    flash_s: float
    releases: list[Release] = field(default_factory=list)

    def release(self, version: str) -> Release | None:
        return next((r for r in self.releases if r.version == version), None)

    @property
    def latest(self) -> Release:
        return self.releases[-1]


@cache
def catalog() -> dict[str, Family]:
    text = resources.files("triagelab.data").joinpath("firmware.yaml").read_text()
    doc = yaml.safe_load(text)
    out = {}
    for key, f in doc["families"].items():
        rels = [
            Release(
                version=str(r["version"]),
                date=str(r["date"]),
                image=r["image"],
                notes=r["notes"],
                issue=r.get("issue"),
                loads_defaults=r.get("loads_defaults", False),
            )
            for r in f["releases"]
        ]
        out[key] = Family(key, f["name"], f["targets"], f["apply"], float(f["flash_s"]), rels)
    return out


def family(comp: str) -> Family:
    return catalog()[COMPONENTS[comp]]


def installed(node: NodeState, comp: str) -> str:
    if comp == "BMC":
        return node.manager.firmware_version
    if comp == "BIOS":
        return node.system.bios_version
    return node.updates.installed.get(comp, "")


def _set_installed(node: NodeState, comp: str, version: str) -> None:
    if comp == "BMC":
        node.manager.firmware_version = version
    elif comp == "BIOS":
        node.system.bios_version = version
    else:
        node.updates.installed = {**node.updates.installed, comp: version}


def image_url(fam: Family, rel: Release) -> str:
    return f"http://{REPO_HOST}/{fam.key}/{rel.image}"


def find_image(url: str) -> tuple[Family, Release] | None:
    parts = urlsplit(url)
    if parts.hostname != REPO_HOST:
        return None
    path = parts.path.strip("/").split("/")
    if len(path) != 2 or path[0] not in catalog():
        return None
    fam = catalog()[path[0]]
    rel = next((r for r in fam.releases if r.image == path[1]), None)
    return (fam, rel) if rel else None


# the repo, as curl sees it


def repo_get(path: str) -> tuple[int, str]:
    """(HTTP status, body) for a GET on the firmware repo."""
    parts = [p for p in path.split("/") if p]
    cat = catalog()
    if not parts or parts == ["index.txt"]:
        lines = ["Sandbox firmware repository", ""]
        for key, fam in cat.items():
            lines.append(f"  {'/' + key + '/':<8} {fam.name}, latest {fam.latest.version}")
        lines += ["", "Each folder has the images and a RELEASE-NOTES.txt.", ""]
        return 200, "\n".join(lines)
    fam = cat.get(parts[0])
    if fam is None:
        return 404, _not_found(path)
    if len(parts) == 1:
        lines = [f"Index of /{fam.key}/", ""]
        for r in fam.releases:
            lines.append(f"  {r.image:<26} {r.date}   {r.version}")
        lines += [f"  {'RELEASE-NOTES.txt':<26}", ""]
        return 200, "\n".join(lines)
    if len(parts) == 2 and parts[1] == "RELEASE-NOTES.txt":
        lines = [f"{fam.name}: release notes", "=" * (len(fam.name) + 15), ""]
        for r in reversed(fam.releases):
            lines += [f"{r.version}  ({r.date})", *r.notes.rstrip().splitlines(), ""]
        return 200, "\n".join(lines)
    rel = next((r for r in fam.releases if r.image == parts[1]), None) if len(parts) == 2 else None
    if rel is None:
        return 404, _not_found(path)
    return 200, f"SBXFW\x00{fam.key}\x00{rel.version}\x00" + "\x7f" * 48 + "\n"


def _not_found(path: str) -> str:
    return (
        "<html><head><title>404 Not Found</title></head><body>"
        f"<h1>Not Found</h1><p>{path} was not found on this server.</p></body></html>\n"
    )


# history log


def _history(tx: Tx, now: datetime, comp: str, old: str, new: str, how: str) -> None:
    tx.append_log(
        LogEntry(
            log=LogName.FWHISTORY,
            ts=now,
            message=f"{comp} firmware changed from {old} to {new} ({how})",
            data={"component": comp, "from": old, "to": new, "how": how},
        )
    )


def seed_history(now: datetime) -> list[LogEntry]:
    """Updates done before the lab starts, so the history isn't empty on day one."""
    t = now - timedelta(days=112, hours=3)
    rows = [
        ("BMC", "1.3.8-sandbox", "1.4.2-sandbox", 0),
        ("BIOS", "SBX-BIOS 2.2.0", "SBX-BIOS 2.3.1", 900),
    ]
    return [
        LogEntry(
            log=LogName.FWHISTORY,
            ts=t + timedelta(seconds=dt),
            message=f"{c} firmware changed from {a} to {b} (Redfish SimpleUpdate)",
            data={"component": c, "from": a, "to": b, "how": "Redfish SimpleUpdate"},
        )
        for c, a, b, dt in rows
    ]


def history(tx: Tx) -> list[LogEntry]:
    return tx.list_log(LogName.FWHISTORY)


def _sel_change(tx: Tx, now: datetime, comp: str) -> None:
    tx.append_log(
        LogEntry(
            log=LogName.SEL,
            ts=now,
            message="Firmware or software change success",
            severity=Severity.OK,
            sensor=f"{comp} FW",
            sensor_type="Version Change",
            direction="Asserted",
            data={"component": comp},
        )
    )


def _journal(tx: Tx, now: datetime, msg: str, sev: Severity = Severity.OK) -> None:
    tx.append_log(journal(now, *FWUPD, msg, sev))


# version changes


def load_setup_defaults(node: NodeState) -> None:
    """Setup back to defaults: boot order network first, every option at its default."""
    fw = node.system.firmware
    node.system.firmware = Firmware(
        boot_options=fw.boot_options,
        boot_order=[n for n in DEFAULT_BOOT_ORDER if fw.option(n)],
        esp_files=fw.esp_files,
    )


def set_version(
    tx: Tx, node: NodeState, now: datetime, comp: str, new: str, how: str, logged: bool = True
) -> None:
    """Make `new` the running version. logged=False is for how a box shipped."""
    from triagelab.core import faults  # faults -> models only, but keep imports light

    old = installed(node, comp)
    _set_installed(node, comp, new)
    for f in node.active_faults():
        if f"firmware:{comp}" in f.fixed_by:
            f.resolved = True
            f.resolved_at = now
    rel = family(comp).release(new)
    if rel and rel.issue:
        f = faults.inject(node, rel.issue["fault"], rel.issue["target"], now, rel.issue["params"])
        f.fixed_by = [f"firmware:{comp}"]
    if not logged:
        return
    _history(tx, now, comp, old, new, how)
    _sel_change(tx, now, comp)


def apply_staged(tx: Tx, node: NodeState, now: datetime) -> None:
    """Host power on / reset: staged images go live."""
    staged = node.updates.staged
    if not staged:
        return
    node.updates.staged = {}
    for comp, version in staged.items():
        _journal(tx, now, f"host reset: activating staged {comp} image {version}")
        set_version(tx, node, now, comp, version, "staged update, activated at host reset")
        rel = family(comp).release(version)
        if rel and rel.loads_defaults:
            load_setup_defaults(node)
            node.system.post_notice = f"{version}: first boot after update, Setup defaults loaded"


# tasks


def _target_id(t: str) -> str:
    # accept a FirmwareInventory URI or a bare id
    return t.rstrip("/").rsplit("/", 1)[-1]


def busy(node: NodeState, comp: str) -> bool:
    return any(t.component == comp and t.state == "Running" for t in node.updates.tasks)


def _guess_component(image_uri: str) -> str:
    """For an image that isn't there, go by the repo folder: .../nic/whatever.bin -> NIC."""
    parts = [p for p in urlsplit(image_uri).path.split("/") if p]
    fam = catalog().get(parts[0]) if parts else None
    return fam.targets[0] if fam else "BMC"


def start(
    tx: Tx,
    node: NodeState,
    now: datetime,
    image_uri: str,
    targets: list[str] | None = None,
    psu_ok: dict[str, bool] | None = None,
) -> FwTask:
    """Validate a SimpleUpdate and create its task. Raises UpdateError when it can't start.

    A download that fails still makes a task, in the Exception state, the way a
    BMC would report it.
    """
    found = find_image(image_uri)
    ids = [_target_id(t) for t in (targets or [])]
    for t in ids:
        if t not in COMPONENTS:
            raise UpdateError(f"Targets: no firmware inventory item {t!r}.")
    if found is None:
        comp = ids[0] if ids else _guess_component(image_uri)
        return _new_task(node, now, comp, "", image_uri, failed=_download_error(image_uri))
    fam, rel = found
    if not ids:
        if len(fam.targets) > 1:
            raise UpdateError(
                f"This image fits {', '.join(fam.targets)}. Say which one in Targets."
            )
        ids = list(fam.targets)
    if len(ids) > 1:
        raise UpdateError("One target per update.")
    comp = ids[0]
    if comp not in fam.targets:
        raise UpdateError(f"{rel.image} is {fam.name.lower()}, it can't be flashed to {comp}.")
    if busy(node, comp):
        raise UpdateError(f"{comp} already has an update running.", conflict=True)
    if fam.apply == "psu":
        other = next(p for p in fam.targets if p != comp)
        if busy(node, other):
            raise UpdateError(
                f"{other} is updating. PSUs update one at a time, or the host loses power.",
                conflict=True,
            )
        if psu_ok is not None and not psu_ok.get(other, True):
            raise UpdateError(
                f"{other} isn't providing power. Updating {comp} now would drop the host.",
                conflict=True,
            )
    if rel.version == installed(node, comp) and comp not in node.updates.staged:
        raise UpdateError(f"{comp} is already running {rel.version}.")
    task = _new_task(node, now, comp, rel.version, image_uri)
    _journal(tx, now, f"task {task.id}: {comp} update to {rel.version} from {image_uri}")
    return task


def _download_error(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return f"Unsupported transfer protocol in {url}."
    if parts.hostname != REPO_HOST:
        return f"Could not download {url}: could not resolve host {parts.hostname}."
    return f"Could not download {url}: HTTP 404 Not Found."


def _new_task(
    node: NodeState, now: datetime, comp: str, version: str, image: str, failed: str = ""
) -> FwTask:
    tid = max((t.id for t in node.updates.tasks), default=0) + 1
    task = FwTask(id=tid, component=comp, version=version, image=image, created=now)
    if failed:
        task.state, task.phase, task.ended = "Exception", "done", now
        task.messages = [failed]
    node.updates.tasks = [*node.updates.tasks[-19:], task]
    return task


def flash_window(task: FwTask) -> tuple[datetime, datetime]:
    start = task.created + timedelta(seconds=DOWNLOAD_S)
    return start, start + timedelta(seconds=family(task.component).flash_s)


def percent(task: FwTask, now: datetime) -> int:
    if task.state != "Running":
        return 100 if task.state == "Completed" else 0
    a, b = flash_window(task)
    if now < a:
        return int(20 * (now - task.created).total_seconds() / DOWNLOAD_S)
    if now < b:
        return 20 + int(75 * (now - a).total_seconds() / (b - a).total_seconds())
    return 95  # BMC rebooting into the new image


def psu_updating(node: NodeState, now: datetime) -> set[str]:
    """PSUs whose output is off right now because they're flashing."""
    out = set()
    for t in node.updates.tasks:
        if t.state == "Running" and family(t.component).apply == "psu":
            a, b = flash_window(t)
            if a <= now < b:
                out.add(t.component)
    return out


def advance(tx: Tx, node: NodeState, now: datetime) -> None:
    """Move running tasks along. Called by the sim on every step."""
    from triagelab.core import actions  # actions imports this module

    for t in node.updates.tasks:
        if t.state != "Running":
            continue
        fam = family(t.component)
        a, b = flash_window(t)
        if t.phase == "download" and now >= a:
            t.phase = "flash"
            t.messages = [*t.messages, "Image downloaded and verified."]
            _journal(tx, a, f"task {t.id}: image verified, signature OK, flashing {t.component}")
        if t.phase == "flash" and now >= b:
            if fam.apply == "bmc":
                t.phase = "reboot"
                _journal(tx, b, f"task {t.id}: BMC image written, rebooting into {t.version}")
                set_version(tx, node, b, "BMC", t.version, "Redfish SimpleUpdate")
                actions.reset_bmc(tx, node, b, force=True)
            elif fam.apply == "host_reset":
                node.updates.staged = {**node.updates.staged, t.component: t.version}
                t.phase, t.state, t.ended = "staged", "Completed", b
                t.messages = [
                    *t.messages,
                    f"{t.component} {t.version} staged. It goes live at the next host reset.",
                ]
                _journal(tx, b, f"task {t.id}: {t.component} {t.version} staged for next reset")
            else:  # psu
                set_version(tx, node, b, t.component, t.version, "Redfish SimpleUpdate")
                t.phase, t.state, t.ended = "done", "Completed", b
                t.messages = [*t.messages, f"{t.component} is running {t.version}."]
                _journal(tx, b, f"task {t.id}: {t.component} back online on {t.version}")
        if t.phase == "reboot" and node.manager.booted_at and now >= node.manager.booted_at:
            t.phase, t.state, t.ended = "done", "Completed", node.manager.booted_at
            t.messages = [*t.messages, f"BMC is running {t.version}."]
