# Redfish

Most BMCs you'll touch these days talk Redfish: a REST API over HTTPS with JSON
bodies, standardized by the DMTF. Fleet tools, provisioning systems and
monitoring all go through it instead of ipmitool. The sandbox BMC has one too.

It runs on top of the same node as everything else. A degraded NIC shows up
in `lspci` and in `/redfish/v1/Systems/1/PCIeDevices/SLOT2`. A reset you POST shows up
in the SEL and on `lab console host`. The schemas and property names follow
the public DMTF Redfish schemas with no vendor (OEM) extensions, so what you
learn here carries over to a real BMC.

## Starting it

```bash
lab serve                      # http://127.0.0.1:8000, Ctrl+C to stop
lab serve --port 8080
lab serve --host 0.0.0.0       # reachable from other machines too
```

Leave it running in its own terminal and use curl from another one. On WSL you
can also open `http://localhost:8000/redfish/v1/` in your Windows browser.

Login is the BMC user table, same as `ipmitool user list`: **admin / admin**.

The real thing is HTTPS on port 443 with a self-signed cert, so on real
hardware you'd add `-k` to curl. This one is plain HTTP on 8000 so there's
nothing to set up.

`/docs` on the same port is an API browser that lists every route.

## A few habits that make curl nicer

```bash
export RF=http://localhost:8000/redfish/v1
rf() { curl -s -u admin:admin "$@" | python3 -m json.tool; }

rf $RF/Systems/1
```

`jq` is nicer than `python3 -m json.tool` if you have it (`sudo apt install jq`):

```bash
curl -s -u admin:admin $RF/Systems/1 | jq '.PowerState, .Status, .Boot'
```

All the examples below use `rf` and `$RF`.

## How it's laid out

```
/redfish/v1/                              service root (no login needed)
├── Systems/1                             the host: power, boot, health rollup
│   ├── Processors/CPU0, CPU1
│   ├── Memory/DIMM_A1 ... DIMM_B4         each with /MemoryMetrics (ECC counts)
│   ├── PCIeDevices/SLOT1..3, ...          link width and speed
│   │   └── PCIeFunctions/0                vendor/device ids, class
│   ├── Storage/1/Drives/0                 the NVMe drive
│   └── Actions/ComputerSystem.Reset       power on/off/restart
├── Chassis/1                             the box: health, sensors, power, cooling
│   ├── Sensors/<id>                       every analog sensor, with thresholds
│   ├── PowerSubsystem/PowerSupplies/PSU1, PSU2   (+ /Metrics)
│   └── ThermalSubsystem/LeakDetection/LeakDetectors/<id>
├── Managers/1                            the BMC itself
│   ├── NetworkProtocol, EthernetInterfaces/eth0
│   ├── LogServices/SEL/Entries            the System Event Log
│   ├── LogServices/Journal/Entries        BMC daemon events
│   └── Actions/Manager.Reset              reboot the BMC
├── SessionService/Sessions               log in with a token instead of a password
└── AccountService/Accounts               BMC users
```

Every resource has an `@odata.id` (its own path) and links to its children.
You can start at the root and click your way through. That's what Redfish
clients do: they don't hardcode paths, they follow links.

## Exercises

These work on a fresh node (`lab reset -y`) unless they say otherwise.

### 1. Find your way around

```bash
curl -s $RF/ | python3 -m json.tool     # no login needed for the root
rf $RF/Systems
rf $RF/Systems/1
```

Look at `PowerState`, `Status.Health`, `BootProgress.LastState` and
`MemorySummary`. `Status.Health` on Systems/1 is a rollup: if any DIMM, CPU
or PCIe device is unhappy it goes to Warning or Critical.

Try without the password:

```bash
curl -si $RF/Systems/1 | head -20
```

You get a 401 and a Redfish error body. Every error looks like that: an
`error.code` and a list of `@Message.ExtendedInfo` with a `MessageId` from
the Base registry, the message, and what to do about it.

### 2. Sensors and thresholds

```bash
rf $RF/Chassis/1/Sensors
rf $RF/Chassis/1/Sensors/inlet_temp
rf $RF/Chassis/1/Sensors/coolant_flow
```

`Thresholds` is the same thing `ipmitool sensor` shows as lnc/lcr/unc/ucr/unr,
just with Redfish names:

| ipmitool | Redfish |
|---|---|
| lnr / lcr / lnc | LowerFatal / LowerCritical / LowerCaution |
| unc / ucr / unr | UpperCaution / UpperCritical / UpperFatal |

Every sensor in one go:

```bash
for s in $(curl -s -u admin:admin $RF/Chassis/1/Sensors | jq -r '.Members[]."@odata.id"'); do
  curl -s -u admin:admin http://localhost:8000$s | jq -r '"\(.Id)\t\(.Reading) \(.ReadingUnits)\t\(.Status.Health)"'
done
```

### 3. The event log

```bash
rf $RF/Managers/1/LogServices/SEL
rf "$RF/Managers/1/LogServices/SEL/Entries?\$top=5"
rf "$RF/Managers/1/LogServices/SEL/Entries?\$skip=5"
```

Same entries as `ipmitool sel elist`. `Members@odata.count` is the total. If
there are more than you asked for, `Members@odata.nextLink` is the next page.
Note the `\$` so the shell leaves `$top` alone.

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
`Actions."#ComputerSystem.Reset"."ResetType@Redfish.AllowableValues"`.

Try something that can't work right now, like `ForceOff` twice. You get a 409
with the reason. Try `{"ResetType": "Sideways"}` for a 400.

Open `lab console host` after an `On` and you'll see it boot.

### 5. Boot override and the locator LED

Next boot from the network, once:

```bash
rf -X PATCH $RF/Systems/1 -H 'Content-Type: application/json' \
   -d '{"Boot": {"BootSourceOverrideTarget": "Pxe", "BootSourceOverrideEnabled": "Once"}}'
```

Same as `ipmitool chassis bootdev pxe`. Check with
`ipmitool chassis bootparam get 5` on the BMC console: it's the same setting.
`Continuous` makes it stick, `Disabled` clears it. `BiosSetup` stops in Setup
on the next boot.

`Boot.BootOrder` takes the UEFI entries as `["Boot0002", "Boot0000", ...]` and
is the same list `efibootmgr` edits on the host.

Light up the locator so someone can find the box in the rack:

```bash
rf -X PATCH $RF/Systems/1 -H 'Content-Type: application/json' \
   -d '{"LocationIndicatorActive": true}'
```

### 6. Tokens instead of passwords

Sending the password on every request is fine for curl. Real tools log in
once and use a session token:

```bash
curl -si -X POST $RF/SessionService/Sessions -H 'Content-Type: application/json' \
     -d '{"UserName": "admin", "Password": "admin"}' | grep -i -e x-auth-token -e location
```

Then send the token instead of `-u`:

```bash
TOKEN=...    # from X-Auth-Token
curl -s -H "X-Auth-Token: $TOKEN" $RF/Systems/1 | jq .PowerState
curl -s -X DELETE -H "X-Auth-Token: $TOKEN" http://localhost:8000/redfish/v1/SessionService/Sessions/<id>
```

Sessions live as long as `lab serve` does.

### 7. Users and roles

```bash
rf $RF/AccountService/Accounts
rf $RF/AccountService/Accounts/3
```

The IPMI privilege of each BMC user maps to a Redfish role:

| IPMI privilege | Redfish role | Can |
|---|---|---|
| ADMINISTRATOR | Administrator | everything |
| OPERATOR | Operator | read, power the host, change boot settings |
| USER | ReadOnly | read, change their own password |

Turn on the `operator` account and see what it can't do:

```bash
rf -X PATCH $RF/AccountService/Accounts/3 -H 'Content-Type: application/json' -d '{"Enabled": true}'
curl -s -u operator:operator1 -X POST $RF/Managers/1/Actions/Manager.Reset \
     -H 'Content-Type: application/json' -d '{}' | jq .error.message
```

### 8. Reboot the BMC

```bash
rf -X POST $RF/Managers/1/Actions/Manager.Reset -H 'Content-Type: application/json' \
   -d '{"ResetType": "GracefulRestart"}'
rf $RF/Systems/1
```

For the next 30 seconds or so you get 503 with a `Retry-After` header, the
same way a real BMC goes away while it reboots. The host keeps running.

## Using it on a ticket

Everything you read through Redfish counts as evidence for the grader, same as
the matching tool:

| Redfish GET | Counts as |
|---|---|
| `.../LogServices/SEL...` | `sel` (like `ipmitool sel elist`) |
| `.../LogServices/Journal...` | `journal` |
| `.../Sensors...`, `.../PowerSubsystem...`, `.../ThermalSubsystem...` | `sensors` |
| `.../PCIeDevices...` | `pcie` (like `lspci`) |
| `.../Storage...` | `firmware` (like `lsblk`) |
| `/redfish/v1/Systems/1`, `/redfish/v1/Chassis/1` | `chassis` (like `ipmitool chassis status`) |

And the rules cut both ways: POSTing `LogService.ClearLog` before you've read
the SEL costs you the same 15 points as `ipmitool sel clear`.

What to look at for the built-in scenarios (no spoilers on the cause):

| Scenario | Worth a look |
|---|---|
| nic-x8 | `Systems/1/PCIeDevices/SLOT2`: `PCIeInterface.LanesInUse` vs `MaxLanes` |
| leak-overnight, false-leak | `Chassis/1/ThermalSubsystem/LeakDetection/LeakDetectors`, the SEL |
| inlet-sensor, warm-cpu1 | `Chassis/1/Sensors`, check `Reading` against `Thresholds` |
| dimm-train, ecc-reboot | `Systems/1/Memory/<slot>` and `/MemoryMetrics` |
| psu-redundancy | `Chassis/1/PowerSubsystem/PowerSupplies/PSU1` and `PSU2`: `LineInputStatus` |
| nvme-readonly | `Systems/1/Storage/1/Drives/0` and `Systems/1/PCIeDevices/SLOT1/PCIeFunctions/0` |
| no-boot | `Systems/1`: `BootProgress`, `Boot.BootOrder` |

Hands-on work (`lab hw reseat`, `lab hw replace`) still happens at the rack,
in your normal terminal.

## What's not there

No HTTPS, no event subscriptions (`EventService`), no firmware update
(`UpdateService`), no virtual media, no OEM sections. One system, one chassis,
one manager, all with Id `1`.

## Errors you'll see

| Status | MessageId | When |
|---|---|---|
| 400 | `ActionParameterMissing`, `ActionParameterValueNotInList` | bad action body |
| 400 | `PropertyUnknown`, `PropertyNotWritable`, `PropertyValueNotInList` | bad PATCH |
| 400 | `MalformedJSON` | body isn't JSON |
| 401 | `NoValidSession` | no login, wrong password, expired token |
| 403 | `InsufficientPrivilege` | your role can't do that |
| 404 | `ResourceNotFound` | no such path or id |
| 409 | `OperationNotAllowed` | can't do that right now (already off, leak lockout...) |
| 503 | `ServiceTemporarilyUnavailable` | BMC rebooting, or no node yet (`lab init`) |
