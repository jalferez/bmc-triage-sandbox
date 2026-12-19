# Learning UEFI on the sandbox

The host in this lab has a UEFI firmware you can poke at: a Setup utility, a
Boot Manager and a UEFI shell. Everything is simulated and made up (names,
GUIDs, files), but it behaves the way the real thing does, so what you learn
here carries over.

Command reference is in [COMMANDS.md](COMMANDS.md#8-host-firmware). This page
is the walkthrough.

## The short version of how UEFI boots

1. Power on, POST runs (CPU, memory training, PCIe). That's what scrolls by
   on `lab console host`.
2. The firmware's boot manager reads the **boot options** (`Boot0000`,
   `Boot0001`, ...) and the **BootOrder** variable, and tries them in order.
   If **BootNext** is set it tries that one first, once.
3. A boot option points at a device and usually a file, like
   `\EFI\sandbox\shimx64.efi` on the **EFI System Partition** (ESP, a small
   FAT partition). The firmware loads that file and runs it.
4. That program (here shim, then grub) loads the kernel. From then on it's
   Linux.

If an option fails (PXE gets no DHCP offer, the file isn't there) it moves to
the next one. If nothing works you get "No bootable option".

Boot options and BootOrder are just **UEFI variables** stored in flash. Setup,
the shell (`bcfg`, `dmpstore`) and Linux (`efibootmgr`) all edit the same
variables. In this lab they really are the same data, so a change in one shows
up in the others.

## Getting in

Open the host console and watch POST:

```
lab console host
```

```
Press <F2> or <DEL> for Setup, <F11> for Boot Manager, <F12> for Network Boot
(no F-keys? s = Setup, b = Boot Manager, n = Network Boot)
```

No F-keys, or your terminal steals them (F11 is fullscreen in Windows
Terminal, Show Desktop on a Mac)? Press `s`, `b` or `n` instead.

You have until the PCIe list finishes (about 16 seconds) to press a key. If
the host is already up, reboot it first (`lab power restart`, or `reboot` on
the host shell) and open the console again.

If F-keys don't reach the terminal (some setups eat them), use one of these:

```
ipmitool chassis bootdev bios && ipmitool chassis power cycle    # from the BMC shell
systemctl reboot --firmware-setup                                # from the host shell
efibootmgr -n 0004 && reboot                                     # host shell: UEFI shell once
```

`ipmitool chassis status` and `lab status` show POST code `0x7A` while the
host is sitting in the firmware.

## Exercise 1: look around the shell

From Setup pick **Save & Exit > Launch UEFI shell**, or from the Boot Manager
pick **UEFI Internal Shell**.

```
Shell> map -v
Shell> fs0:
FS0:\> ls
FS0:\> cd EFI\sandbox
FS0:\EFI\sandbox\> ls
FS0:\EFI\sandbox\> type grub.cfg
FS0:\EFI\sandbox\> fs1:
FS1:\> type README.TXT
```

Things to notice:

- `fs0:` is the ESP on the NVMe drive, `fs1:` is the USB tools stick. `blk2`
  (the Linux root partition) has no file system mapping because the firmware
  has no ext4 driver. That's normal.
- The long strings under each mapping are **device paths**. Read one left to
  right: `PciRoot(0x3)/Pci(0x0,0x0)/Pci(0x0,0x0)/NVMe(0x1,...)/HD(1,GPT,...)`
  is root bridge 3, the root port, the NVMe controller, namespace 1,
  partition 1. Compare with `lspci -tv` on the host: the NVMe sits behind the
  root port at `5d:00.0`.

## Exercise 2: how the firmware sees the hardware

```
Shell> devtree
Shell> dh -p BlockIo
Shell> drivers
Shell> pci
Shell> smbiosview -t 17
Shell> memmap
```

`devtree` is the one to stare at: root bridges, then PCI devices, then what
the drivers built on top (namespace, partitions, file systems). `dh` shows
the protocols on each handle. `BlockIo` means "you can read sectors from
this", `SimpleFileSystem` means "you can read files from this".

## Exercise 3: boot options and variables

```
Shell> bcfg boot dump -v
Shell> dmpstore BootOrder
```

`BootOrder` comes back as `00 00 01 00 02 00 03 00 04 00`: five 16-bit
little-endian numbers, so `0000, 0001, 0002, 0003, 0004`. Each one names a
`Boot####` variable. Dump one:

```
Shell> dmpstore Boot0000
```

You'll see the description `Sandbox Linux` in UTF-16 (every other byte is 00)
followed by the device path.

Now change something, exit, and check it from Linux:

```
Shell> bcfg boot mv 4 0        # move the shell (position 4) to the front
Shell> reset
```

The next boot goes straight into the shell, because it's first in BootOrder.
Put it back with `bcfg boot mv 0 4`, then `fs0:\EFI\sandbox\shimx64.efi` to
boot Linux, and on the host:

```
efibootmgr -v
```

## Exercise 4: boot Linux by hand

From the shell:

```
Shell> fs0:\EFI\sandbox\shimx64.efi
```

That's all the boot manager does: find the file, run it. You can also run
`grubx64.efi` directly, or the fallback path `\EFI\BOOT\BOOTX64.EFI`, which
is what firmware uses for removable media and when the boot entries are gone.

## Exercise 5: break the boot, then fix it

This is a classic. In the shell:

```
Shell> rm fs0:\EFI\sandbox\shimx64.efi
Shell> reset
```

Watch the console. Boot0000 fails ("not found"), PXE fails twice, the USB
stick has no loader, and you land in the shell again (it's last in the
order). Take the shell out of the order (`bcfg boot rm 4`) and reset, and you
get "No bootable option" and POST code `0x7B`.

To fix it, put a loader back where Boot0000 points:

```
Shell> cp fs0:\EFI\BOOT\BOOTX64.EFI fs0:\EFI\sandbox\shimx64.efi
```

Or add a new boot option that points at grub directly:

```
Shell> bcfg boot add 0 fs0:\EFI\sandbox\grubx64.efi "Linux (grub)"
```

## Exercise 6: startup.nsh

The shell runs `startup.nsh` from fs0 or fs1 when it starts. Make one that
boots Linux:

```
Shell> edit fs0:\startup.nsh
echo -off
echo booting Linux from startup.nsh
fs0:\EFI\sandbox\shimx64.efi
.
```

(`edit` here is line based: type the lines, finish with a line holding only a
dot.) Now any time the boot ends up in the shell it boots Linux by itself.
Delete it with `rm fs0:\startup.nsh`.

Look at `fs1:\scripts\` for more examples. `if exist <file> then ... endif`,
`%1` arguments and `%lasterror%` work in scripts.

## Exercise 7: Secure Boot

```
Shell> fs1:\diag\sbxdiag.efi
Command Error Status: Access Denied
```

With Secure Boot on, the firmware only starts EFI programs signed by a key in
its `db`. The OS loader is signed, the diagnostics tool on the stick isn't.
Go to Setup > Security, turn Secure Boot off, Save & Exit, get back to the
shell and run it again. It checks the memory, the PCIe links, the coolant loop
(it asks the BMC over KCS) and writes `fs1:\diag\results.txt`.

Turn Secure Boot back on when you're done. Leaving it off on a real fleet is
how you end up in an audit.

## Exercise 8: find hardware problems from the firmware

Break a link, then look at it from the firmware side:

```
lab fault inject pcie_link_degrade SLOT2 -p width=8
lab power restart
```

- POST prints SLOT2 at the lower width.
- Setup > Advanced > PCIe slots shows capable vs current, with an arrow.
- In the shell: `pci 3b 00 00 -i` shows link status below capability.
- `sbxdiag.efi` flags it as WARN.

This is handy when the OS won't boot at all and the firmware is all you have.

## Exercise 9: settings that change what Linux sees

- Setup > Advanced > Hyper-Threading off, save, boot. `dmesg | grep smp`
  shows 64 CPUs instead of 128.
- Setup > Advanced > Network boot off. The PXE entries get skipped and
  `ifconfig -l` in the shell has nothing to show.
- Setup > Server Mgmt > Leak response: power off vs log only. Try it with
  `lab fault inject leak_sensor_fault TRAY` and see whether the host stays up.

## Exercise 10: BootNext and boot order from Linux

```
efibootmgr                       # what's there
efibootmgr -n 0001               # try PXE once on the next boot
reboot
```

Watch the console. PXE fails with `PXE-E16`, then Boot0000 boots Linux.
`BootNext` is gone afterwards: it only lasts one boot. `efibootmgr -o` changes
the order for good.

## Next: test yourself

Once you've done these, try `lab scenario start no-boot`. Something broke the
boot path and you have to work out what from the console and the UEFI shell,
then fix it so it survives a reboot. See [SCENARIOS.md](SCENARIOS.md).
