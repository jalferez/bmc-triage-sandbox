# POST codes

These codes are made up for this project. The BMC shows the current one in
`lab status` (and later in Redfish and `ipmitool`).

| Code | Stage | Notes |
|------|-------|-------|
| 0x10 | CPU init | first ~4 s after power on |
| 0x2A | Memory init | Memory detection and training |
| 0x2E | Memory training failed | POST stops here, check the SEL for which memory location |
| 0x3C | PCIe enumeration | links train, devices get resources |
| 0x5F | Handing off to the OS | kernel starts, dmesg begins |
| 0x7A | Waiting in firmware | sitting in Setup, the Boot Manager or the UEFI shell |
| 0x7B | No bootable device | every boot option failed, firmware drops to Setup |
| 0x00 | Boot complete | OS running |

If the code sits on one value and never moves, POST is hung at that stage.
