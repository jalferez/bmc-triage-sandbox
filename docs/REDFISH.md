# Redfish

Redfish is the BMC's REST API: JSON over HTTPS, standardized by the DMTF. On
the job you log into the BMC and curl it. GET to read something, POST to do
something (reset, clear a log), PATCH to change a setting. What comes back
tells you what the thing is (name, model, firmware version), how healthy it
is, and how it rolls up into the overall health of the system.

The sandbox BMC works the same way. Log in, then curl `https://localhost`:

```
$ lab console bmc
sbx-bmc login: admin
Password: admin
root@sbx-bmc:~# curl -k -u admin:admin https://localhost/redfish/v1/Systems/1
{
    "@odata.id": "/redfish/v1/Systems/1",
    "@odata.type": "#ComputerSystem.v1_20_0.ComputerSystem",
    "Id": "1",
    "Name": "node01",
    ...
    "BiosVersion": "...",
    "PowerState": "On",
    "Status": {
        "State": "Enabled",
        "Health": "OK"
    },
    ...
```

It runs on the same node as everything else. A NIC stuck at x8 shows up in
`lspci` on the host and in `/redfish/v1/Systems/1/PCIeDevices/SLOT2` here. A
reset you POST lands in the SEL and you'll see the host reboot on its
console. Schemas and property names follow the public DMTF Redfish schemas
(no vendor OEM sections), so the same calls work on a real BMC.

## The curl flags you'll use

| Flag | Why |
|---|---|
| `-k` | The BMC has a self-signed cert. Without `-k` curl refuses: `curl: (60) SSL certificate problem: self-signed certificate` |
| `-u admin:admin` | BMC user and password (same user table as `ipmitool user list`). `-u admin` alone prompts for the password |
| `-s` | Hide the progress meter and errors |
| `-X POST` / `-X PATCH` / `-X DELETE` | The method. Default is GET (or POST when you pass `-d`) |
| `-H 'Content-Type: application/json'` | Tell the BMC the body is JSON. Use it with every POST/PATCH |
| `-d '{...}'` | The request body. `-d @file.json` reads it from a file |
| `-i` | Show the response headers too (status code, `X-Auth-Token`, `Location`) |
| `-v` | Show the whole conversation, request and response headers |
| `-f` | Print nothing and exit 22 on an HTTP error (handy in scripts) |

Flags bundle like real curl: `-sku admin:admin` is `-s -k -u admin:admin`.

Where it answers: `https://localhost`, `https://127.0.0.1`, or the BMC's own IP
(`https://192.0.2.10`, see `ipmitool lan print 1`). Port 80 (`http://`) is
closed, like most BMCs.

From the host console (`lab console host`) the BMC is across the management
network, so use its IP: `curl -k -u admin:admin https://192.0.2.10/redfish/v1/Systems/1`.
`localhost` there is the host itself, which has no Redfish service.

Put the URL in single quotes when it has a `$` in it (`'...?$top=5'`),
otherwise bash eats `$top`.

Save some typing:

```bash
RF=https://localhost/redfish/v1
alias rf='curl -sk -u admin:admin'
rf $RF/Systems/1
```

The examples below use those two.

## How it's laid out

```
/redfish/v1/                              service root (no login needed)
├── Systems/1                             the host: power, boot, overall health
│   ├── Processors/CPU0, CPU1, GPU0..3     GPUs: clocks, throttling, firmware
│   ├── Memory/CPU0_MEM0 ... CPU1_MEM3     soldered LPDDR5X, each with /MemoryMetrics
│   ├── Memory/GPU0_HBM ... GPU3_HBM       HBM3 on each GPU, /MemoryMetrics has row remapping
│   ├── PCIeDevices/SLOT1..3, ...          link width and speed
│   │   └── PCIeFunctions/0                vendor/device ids, class
│   ├── Storage/1/Drives/0                 the NVMe drive
│   └── Actions/ComputerSystem.Reset       POST: power on/off/restart
├── Chassis/1                             the box: health, sensors, power, cooling
│   ├── Sensors/<id>                       every analog sensor, with thresholds
│   ├── PowerSubsystem/PowerSupplies/PSU1, PSU2   (+ /Metrics)
│   └── ThermalSubsystem/LeakDetection/LeakDetectors/<id>
├── Managers/1                            the BMC itself: firmware version, network
│   ├── NetworkProtocol, EthernetInterfaces/eth0
│   ├── LogServices/SEL/Entries            the System Event Log
│   ├── LogServices/Journal/Entries        BMC daemon events
│   ├── LogServices/UpdateHistory/Entries  every firmware change, oldest first
│   └── Actions/Manager.Reset              POST: reboot the BMC
├── UpdateService                         firmware
│   ├── FirmwareInventory/BMC, BIOS, PSU1, PSU2, NIC, NVME
│   └── Actions/UpdateService.SimpleUpdate POST: flash an image
├── TaskService/Tasks/<id>                 progress of a running update
├── EventService/Subscriptions            push alerts to a monitoring box
├── SessionService/Sessions               log in once, get a token
└── AccountService/Accounts               BMC users
```

Every resource has an `@odata.id` (its own path) and links to its children,
so you can start at the root and follow the links down. Collections list
their children under `Members`.

## Reading the output

Most resources carry the same few things:

| Property | What it tells you |
|---|---|
| `Id`, `Name` | What it is |
| `Manufacturer`, `Model`, `SerialNumber`, `PartNumber` | The part, for the RMA |
| `FirmwareVersion` / `BiosVersion` | Firmware it runs |
| `Status.State` | `Enabled`, `Absent` (not there), `StandbyOffline`, `UnavailableOffline` (there but not answering) |
| `Status.Health` | This part alone: `OK`, `Warning`, `Critical` |
| `Status.HealthRollup` | This part and everything under it |

`Systems/1` and `Chassis/1` health is the rollup for the whole box, so that's
the first thing to check. If it says Warning or Critical, walk down the tree
until you find the part that says so.

The output is long. `grep` the bits you want:

```bash
rf $RF/Systems/1 | grep -E '"(Name|PowerState|Health|HealthRollup|BiosVersion)"'
rf $RF/Managers/1 | grep -E '"(Name|Model|FirmwareVersion|Health)"'
```

## Exercises

These work on a fresh node (`lab reset -y`) unless they say otherwise. All of
them run inside `lab console bmc`.

### 1. Find your way around

```bash
curl -k https://localhost/redfish/v1/          # the root needs no login
rf $RF/Systems
rf $RF/Systems/1
rf $RF/Managers/1
```

On Systems/1 look at `PowerState`, `Status`, `BootProgress.LastState` and
`MemorySummary`. On Managers/1, `FirmwareVersion` is the BMC firmware.

Now leave out the password, and then the `-k`:

```bash
curl -k https://localhost/redfish/v1/Systems/1
curl https://localhost/redfish/v1/Systems/1
```

The first gets a Redfish error back. Every error looks like that: an
`error.code`, and an `@Message.ExtendedInfo` list with a `MessageId` from the
Base registry, the message, and a `Resolution`. The second never reaches the
BMC: curl stops at the certificate.

Add `-i` to see the HTTP status (`401 Unauthorized`) and the headers.

### 2. Sensors and thresholds

```bash
rf $RF/Chassis/1/Sensors
rf $RF/Chassis/1/Sensors/inlet_temp
rf $RF/Chassis/1/Sensors/coolant_flow
```

`Thresholds` is the same thing `ipmitool sensor` shows as lnc/lcr/unc/ucr/unr,
with Redfish names:

| ipmitool | Redfish |
|---|---|
| lnr / lcr / lnc | LowerFatal / LowerCritical / LowerCaution |
| unc / ucr / unr | UpperCaution / UpperCritical / UpperFatal |

Every sensor in one go (top-level properties are indented 4 spaces, which
keeps the threshold `Reading`s out):

```bash
for s in $(rf $RF/Chassis/1/Sensors | grep -o '/redfish/v1/Chassis/1/Sensors/[a-z0-9_]*'); do
  rf https://localhost$s | grep -E '^    "(Id|Reading)"|"Health"' | tr -d '\n '; echo
done
```

### 3. The event log

```bash
rf $RF/Managers/1/LogServices/SEL
rf "$RF/Managers/1/LogServices/SEL/Entries?\$top=5"
rf "$RF/Managers/1/LogServices/SEL/Entries?\$skip=5"
rf $RF/Managers/1/LogServices/SEL/Entries/12
```

Same entries as `ipmitool sel elist`. `Members@odata.count` is the total. If
there are more than you asked for, `Members@odata.nextLink` is the next page.

### 4. Power

```bash
rf -X POST $RF/Systems/1/Actions/ComputerSystem.Reset \
   -H 'Content-Type: application/json' -d '{"ResetType": "GracefulShutdown"}'
rf $RF/Systems/1 | grep PowerState
rf -X POST $RF/Systems/1/Actions/ComputerSystem.Reset \
   -H 'Content-Type: application/json' -d '{"ResetType": "On"}'
```

`ResetType` can be `On`, `ForceOff`, `GracefulShutdown`, `GracefulRestart`,
`ForceRestart` or `PowerCycle`. Systems/1 lists them under
`"ResetType@Redfish.AllowableValues"`, which is where you look on a BMC you
don't know.

Try `ForceOff` twice: the second one gets a 409 with the reason. Try
`{"ResetType": "Sideways"}` for a 400.

Then `ipmitool sel elist | tail` shows the power events from your POSTs.

### 5. Boot override and the locator LED

Next boot from the network, once:

```bash
rf -X PATCH $RF/Systems/1 -H 'Content-Type: application/json' \
   -d '{"Boot": {"BootSourceOverrideTarget": "Pxe", "BootSourceOverrideEnabled": "Once"}}'
ipmitool chassis bootparam get 5
```

Same setting `ipmitool chassis bootdev pxe` changes. `Continuous` makes it
stick, `Disabled` clears it. `BiosSetup` stops in Setup on the next boot.

`Boot.BootOrder` takes UEFI entries, `["Boot0002", "Boot0000", ...]`, and is
the same list `efibootmgr` edits on the host.

Light the locator so someone can find the box in the rack:

```bash
rf -X PATCH $RF/Systems/1 -H 'Content-Type: application/json' \
   -d '{"LocationIndicatorActive": true}'
```

### 6. Session tokens

Tools that make a lot of calls log in once and use a token instead of sending
the password every time:

```bash
curl -sk -i -X POST $RF/SessionService/Sessions -H 'Content-Type: application/json' \
     -d '{"UserName": "admin", "Password": "admin"}'
```

Grab `X-Auth-Token` and `Location` from the headers, then:

```bash
TOKEN=...
curl -sk -H "X-Auth-Token: $TOKEN" $RF/Systems/1 | grep PowerState
curl -sk -H "X-Auth-Token: $TOKEN" $RF/SessionService/Sessions
curl -sk -H "X-Auth-Token: $TOKEN" -X DELETE https://localhost/redfish/v1/SessionService/Sessions/<id>
```

A BMC reboot drops every session, same as the real thing.

### 7. Users and roles

```bash
rf $RF/AccountService/Accounts
rf $RF/AccountService/Accounts/3
```

The IPMI privilege of each user maps to a Redfish role:

| IPMI privilege | Redfish role | Can |
|---|---|---|
| ADMINISTRATOR | Administrator | everything |
| OPERATOR | Operator | read, power the host, change boot settings |
| USER | ReadOnly | read, change their own password |

Turn on the `operator` account and see what it can't do:

```bash
rf -X PATCH $RF/AccountService/Accounts/3 -H 'Content-Type: application/json' -d '{"Enabled": true}'
curl -sk -u operator:operator1 -X POST $RF/Managers/1/Actions/Manager.Reset \
     -H 'Content-Type: application/json' -d '{}'
```

### 8. Reboot the BMC

```bash
rf -X POST $RF/Managers/1/Actions/Manager.Reset -H 'Content-Type: application/json' \
   -d '{"ResetType": "GracefulRestart"}'
```

You're on the BMC you just rebooted, so your session drops with it. Wait
about 30 seconds and `lab console bmc` again. The host keeps running the whole
time.

### 9. Firmware: what's running, what's out there, update one

There's a firmware repo on the management network at `fwrepo.lab`. It's
plain http, the same as most internal mirrors:

```bash
curl http://fwrepo.lab/                       # every family and its latest release
curl http://fwrepo.lab/nic/                   # images for one family
curl http://fwrepo.lab/nic/RELEASE-NOTES.txt  # read these before you flash anything
```

What the box is running, and what was flashed before you got there:

```bash
rf $RF/UpdateService/FirmwareInventory
rf $RF/UpdateService/FirmwareInventory/BIOS
rf $RF/Managers/1/LogServices/UpdateHistory/Entries
```

Flash one. The BMC pulls the image from the repo itself:

```bash
rf -i -X POST $RF/UpdateService/Actions/UpdateService.SimpleUpdate \
   -H 'Content-Type: application/json' \
   -d '{"ImageURI": "http://fwrepo.lab/nic/nx100-22.36.1.bin"}'
```

```
HTTP/1.1 202 Accepted
Location: /redfish/v1/TaskService/Tasks/1
...
    "Name": "Firmware update: NIC to 22.36.1",
    "TaskState": "Running",
    "PercentComplete": 0,
```

Then watch the task: `rf $RF/TaskService/Tasks/1`. It downloads, flashes,
and then it depends on the part:

| Part | After the flash |
|---|---|
| BMC | The BMC reboots on its own (your console drops), then it's running the new version |
| BIOS, NIC, NVME | Staged. The inventory shows a `-Staged` item until the host reboots |
| PSU1, PSU2 | Applied right away. Pass `Targets` to say which one, and only one at a time |

A PSU image needs `"Targets": ["/redfish/v1/UpdateService/FirmwareInventory/PSU1"]`.
The BMC refuses to update a PSU while the other one isn't carrying the load
(409), since the host would lose power. Every change lands in UpdateHistory
and in the SEL as a `Version Change` event, so the next person can see what
you did.

A newer release isn't always better. Read the notes.

### 10. Push alerts to the monitoring box

`mon01.lab` (192.0.2.50) collects Redfish events. Subscribe it, and every
Warning or Critical SEL entry gets pushed to it:

```bash
rf -i -X POST $RF/EventService/Subscriptions -H 'Content-Type: application/json' \
   -d '{"Destination": "https://mon01.lab/redfish/events", "Context": "noc"}'
rf -X POST $RF/EventService/Actions/EventService.SubmitTestEvent \
   -H 'Content-Type: application/json' -d '{"Message": "hello from the lab"}'
curl http://mon01.lab/events       # what the monitoring box got, one event per line
```

`rf $RF/EventService/Subscriptions` lists them and `rf -X DELETE` on one
removes it. A Destination that isn't the monitoring box is accepted, but
nothing arrives there, the same as a typo in a real subscription. The BMC
takes four subscriptions at most.

## Using it on a ticket

Everything you read through Redfish counts as evidence for the grader, the
same as the matching tool:

| Redfish GET | Counts as |
|---|---|
| `.../LogServices/SEL...` | `sel` (like `ipmitool sel elist`) |
| `.../LogServices/Journal...` | `journal` |
| `.../Sensors...`, `.../PowerSubsystem...`, `.../ThermalSubsystem...` | `sensors` |
| `.../PCIeDevices...` | `pcie` (like `lspci`) |
| `.../Storage...` | `firmware` (like `lsblk`) |
| `/redfish/v1/Systems/1`, `/redfish/v1/Chassis/1` | `chassis` (like `ipmitool chassis status`) |
| `UpdateService...`, `TaskService...`, `.../LogServices/UpdateHistory...` | `updates` (like `ipmitool mc info`) |
| `.../EthernetInterfaces...` | `lan` (like `ipmitool lan print`) |

It cuts both ways: POSTing `LogService.ClearLog` before you've read the SEL
costs the same 15 points as `ipmitool sel clear`.

Where to look for the built-in scenarios (no spoilers on the cause):

| Scenario | Worth a look |
|---|---|
| nic-x8 | `Systems/1/PCIeDevices/SLOT2`: `PCIeInterface.LanesInUse` vs `MaxLanes` |
| leak-overnight, false-leak | `Chassis/1/ThermalSubsystem/LeakDetection/LeakDetectors`, the SEL |
| inlet-sensor, warm-cpu1 | `Chassis/1/Sensors`, `Reading` against `Thresholds` |
| mem-train, ecc-reboot | `Systems/1/Memory/<location>` and its `/MemoryMetrics` |
| psu-redundancy | `Chassis/1/PowerSubsystem/PowerSupplies/PSU1` and `PSU2`: `LineInputStatus` |
| nvme-readonly | `Systems/1/Storage/1/Drives/0` and `Systems/1/PCIeDevices/SLOT1/PCIeFunctions/0` |
| no-boot | `Systems/1`: `BootProgress`, `Boot.BootOrder` |
| bmc-fw-regression, nvme-fw, bios-update-defaults | `UpdateService/FirmwareInventory`, `LogServices/UpdateHistory/Entries`, then the release notes |
| bmc-vlan | `Managers/1/EthernetInterfaces/eth0` (if you can reach it at all) |
| psu-output | `Chassis/1/PowerSubsystem/PowerSupplies/PSU2` and its `/Metrics` |
| gpu-slow, gpu-missing | `Systems/1/Processors/GPU0` ... `GPU3`: `Status`, `Throttled`, `OperatingSpeedMHz` |
| hbm-remap, hbm-remap-fail | `Systems/1/Memory/GPUn_HBM/MemoryMetrics`: `Oem.Sandbox.RowRemapping` |
| gpu-fw-gen4 | `UpdateService/FirmwareInventory/GPU`, the update history, `PCIeDevices/GPU0` |

Hands-on work (`lab hw reseat`, `lab hw replace`) still happens at the rack,
in your normal terminal.

## What's not there

No virtual media, no OEM sections, no multipart firmware push (images come
from the repo over `ImageURI`). One system, one chassis,
one manager, all with Id `1`.

## Errors you'll see

| Status | MessageId | When |
|---|---|---|
| 400 | `ActionParameterMissing`, `ActionParameterValueNotInList` | bad action body |
| 400 | `PropertyUnknown`, `PropertyNotWritable`, `PropertyValueNotInList` | bad PATCH |
| 400 | `MalformedJSON` | body isn't JSON |
| 401 | `NoValidSession` | no login, wrong password, dead token |
| 403 | `InsufficientPrivilege` | your role can't do that |
| 404 | `ResourceNotFound` | no such path or id |
| 409 | `OperationNotAllowed` | can't do that right now (already off, leak lockout, update already running...) |

And from curl itself, before the BMC sees anything:

| curl error | Means |
|---|---|
| `(60) SSL certificate problem: self-signed certificate` | add `-k` |
| `(7) Failed to connect to localhost port 80` | use `https://`, not `http://` |
| `(6) Could not resolve host` | typo in the host, use `localhost` |
| `(22) The requested URL returned error: 404` | you used `-f` and the call failed |
