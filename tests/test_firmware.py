import shlex

import pytest

from triagelab.console import console as con
from triagelab.console import firmware
from triagelab.console.transcripts import host_boot_lines
from triagelab.console.uefishell import Shell
from triagelab.core import faults, uefi
from triagelab.core.models import BootProgress
from triagelab.core.runtime import session
from triagelab.tools.__main__ import run


@pytest.fixture
def sh(node_store, capsys, monkeypatch):
    monkeypatch.setenv("TRIAGELAB_FAST", "1")

    def _run(ctx, line):
        parts = shlex.split(line)
        code = run(ctx, parts[0], parts[1:], store=node_store)
        out = capsys.readouterr()
        return code, out.out + out.err

    return _run


def scripted(lines):
    """input() replacement that feeds lines, then EOF."""
    it = iter(lines)

    def _inp(prompt=""):
        try:
            return next(it)
        except StopIteration:
            raise EOFError from None

    return _inp


def into_firmware(sh, clk, how="bios"):
    if how == "bios":
        sh("bmc", "ipmitool chassis bootdev bios")
    sh("bmc", "ipmitool power cycle")
    clk.advance(20)  # past POST, sitting in the firmware


def shell_run(store, cmds):
    out = []
    sh = Shell(store, out.append, scripted(cmds))
    how = sh.run()
    return how, "\n".join(out)


# boot plan


def test_default_boot_uses_bootorder(node_store, sh, clk):
    sh("bmc", "ipmitool power cycle")
    clk.advance(40)
    with session(node_store) as s:
        assert s.view.host_up
        assert s.node.system.boot_entry == 0
        assert s.node.system.boot_attempts == [0]


def test_bootdev_bios_stops_in_setup(node_store, sh, clk):
    into_firmware(sh, clk)
    with session(node_store) as s:
        assert s.view.boot_progress is BootProgress.SETUP_ENTERED
        assert s.view.post_code == 0x7A
        assert s.view.fw_stop == "setup"
        lines, end = host_boot_lines(s.node)
    assert end == "setup"
    assert any("Entering Setup" in t for _, t in lines)
    assert sh("host", "lspci")[0] == 75  # no OS to talk to


def test_bootnext_from_linux_goes_to_shell(node_store, sh, clk):
    code, out = sh("host", "efibootmgr -n 0004")
    assert code == 0 and "BootNext: 0004" in out
    sh("host", "reboot")
    clk.advance(20)
    with session(node_store) as s:
        assert s.node.system.fw_stop == "shell"
        assert s.node.system.firmware.boot_next is None  # used up


def test_bootorder_with_pxe_first_falls_through(node_store, sh, clk):
    sh("host", "efibootmgr -o 0001,0002,0000")
    sh("host", "reboot")
    clk.advance(40)
    with session(node_store) as s:
        assert s.view.host_up
        assert s.node.system.boot_attempts == [1, 2, 0]
        text = "\n".join(t for _, t in host_boot_lines(s.node)[0])
    assert text.count("PXE-E16") == 2 and "Booting `Sandbox Linux'" in text


def test_deleting_the_loader_means_no_boot(node_store, sh, clk):
    into_firmware(sh, clk)
    how, out = shell_run(node_store, ["rm fs0:\\EFI\\sandbox\\shimx64.efi", "reset"])
    assert how == "reset" and "Delete successful" in out
    clk.advance(20)
    with session(node_store) as s:
        # Linux fails, PXE fails, the USB stick has no loader, then the shell
        assert s.node.system.fw_stop == "shell"
        assert s.node.system.boot_attempts == [0, 1, 2, 3, 4]
        s.node.system.firmware.boot_order = [0, 1]
    sh_ = Shell(node_store, lambda x: None, scripted(["reset"]))
    sh_.run()
    clk.advance(20)
    with session(node_store) as s:
        assert s.view.fw_stop == "noboot" and s.view.post_code == 0x7B


def test_systemctl_firmware_setup(node_store, sh, clk):
    code, out = sh("host", "systemctl reboot --firmware-setup")
    assert "stop in Setup" in out
    clk.advance(20)
    with session(node_store) as s:
        assert s.view.fw_stop == "setup"


# UEFI shell


def test_shell_map_ls_type(node_store, sh, clk):
    into_firmware(sh, clk)
    how, out = shell_run(
        node_store,
        ["map -v", "fs0:", "cd EFI\\sandbox", "ls", "type grub.cfg", "cd ..\\..", "cd"],
    )
    assert how == "detach"
    assert "FS0: Alias(s):HD0a0b:;BLK1:" in out
    assert "PciRoot(0x3)/Pci(0x0,0x0)/Pci(0x0,0x0)/NVMe(0x1," in out
    assert "Directory of: FS0:\\EFI\\sandbox\\" in out and "shimx64.efi" in out
    assert "menuentry 'Sandbox Linux 6.8.0-sbx'" in out
    assert out.rstrip().endswith("fs0:\\")


def test_shell_files_scripts_and_redirect(node_store, sh, clk):
    into_firmware(sh, clk)
    how, out = shell_run(
        node_store,
        [
            "fs0:",
            "echo first line > notes.txt",
            "echo second line >> notes.txt",
            "type notes.txt",
            "mkdir logs",
            "map > logs\\map.txt",
            "cp fs1:\\scripts\\hello.nsh fs0:\\",
            "hello",
            "set name sandbox",
            "echo hi %name%",
        ],
    )
    assert "first line\nsecond line" in out
    assert "Hello from the UEFI shell" in out
    assert "hi sandbox" in out
    with session(node_store) as s:
        assert uefi.file_exists(s.node, "fs0", "\\logs\\map.txt")
        assert "Mapping table" in uefi.lookup(s.node, "fs0", "\\logs\\map.txt").content


def test_shell_edit_and_startup_nsh(node_store, sh, clk):
    into_firmware(sh, clk)
    shell_run(node_store, ["edit fs0:\\startup.nsh", "echo -off", "echo started by startup", "."])
    how, out = shell_run(node_store, [])
    assert "Press ESC in 5 seconds to skip startup.nsh" in out
    assert "started by startup" in out


def test_shell_hardware_views(node_store, sh, clk):
    with session(node_store) as s:
        faults.inject(s.node, "pcie_link_degrade", "SLOT2", s.now, {})
    into_firmware(sh, clk)
    how, out = shell_run(
        node_store,
        [
            "devtree",
            "dh -p BlockIo",
            "drivers",
            "pci",
            "pci 3b 00 00 -i",
            "smbiosview -t 17",
            "memmap",
            "ifconfig -l",
            "ver",
        ],
    )
    assert "Ctrl[" in out and "SBX-TOOLS USB Flash Drive" in out
    assert "BlockIo" in out and "NVM Express Driver" in out
    assert "Vendor F1A0 Device 0101" in out
    assert "speed 8 GT/s, width x4   <-- below capability" in out
    assert "DeviceLocator: CPU1_MEM3" in out and "Size: 32 GB" in out
    assert "Available" in out and "MB)" in out
    assert "mac addr     : 02:00:5e:20:00:01" in out
    assert "UEFI Interactive Shell v2.2" in out


def test_bcfg_and_dmpstore(node_store, sh, clk):
    into_firmware(sh, clk)
    how, out = shell_run(
        node_store,
        [
            "dmpstore BootOrder",
            'bcfg boot add 1 fs0:\\EFI\\sandbox\\grubx64.efi "Linux (grub only)"',
            "bcfg boot mv 4 0",
            "bcfg boot rm 2",
            "bcfg boot dump",
        ],
    )
    assert "BootOrder' DataSize = 0x0A" in out
    assert "00 00 01 00 02 00 03 00-04 00" in out
    assert "bcfg: Add Boot0005 as 01" in out
    with session(node_store) as s:
        fw = s.node.system.firmware
        assert fw.boot_order == [3, 0, 1, 2, 4]
        assert fw.option(5) is None  # position 2 was the one we just added
    _, out = sh("bmc", "ipmitool power status")
    assert "on" in out


def test_secure_boot_blocks_unsigned_diag(node_store, sh, clk):
    into_firmware(sh, clk)
    _, out = shell_run(node_store, ["fs1:\\diag\\sbxdiag.efi"])
    assert "Access Denied" in out
    with session(node_store) as s:
        s.node.system.firmware.secure_boot = False
    _, out = shell_run(node_store, ["fs1:\\diag\\sbxdiag.efi", "type fs1:\\diag\\results.txt"])
    assert "SBX Hardware Check" in out and "Summary: 0 failure(s), 0 warning(s)" in out
    assert out.count("leak sensors dry ... PASS") == 2  # once printed, once from the file


def test_shell_boots_linux(node_store, sh, clk):
    into_firmware(sh, clk)
    how, out = shell_run(node_store, ["fs0:\\EFI\\sandbox\\shimx64.efi"])
    assert how == "os" and "Booting `Sandbox Linux" in out
    clk.advance(15)
    with session(node_store) as s:
        assert s.view.host_up
        assert s.node.system.boot_entry == 0
        assert s.node.system.os_delay_s > 0


def test_shell_exit_and_reset_fwui(node_store, sh, clk):
    into_firmware(sh, clk)
    assert shell_run(node_store, ["exit"])[0] == "bootmgr"
    assert shell_run(node_store, ["reset -fwui"])[0] == "reset"
    clk.advance(20)
    with session(node_store) as s:
        assert s.view.fw_stop == "setup"
    assert shell_run(node_store, ["reset -s"])[0] == "off"


# Setup and Boot Manager


def test_setup_disable_hyperthreading_and_save(node_store, sh, clk):
    into_firmware(sh, clk)
    out = []
    how = firmware.run(node_store, "setup", out.append, scripted(["2", "1", "0", "6", "2"]))
    assert how == "os"
    text = "\n".join(out)
    assert "Hyper-Threading        [Disabled]" in text
    clk.advance(15)
    _, dmesg = sh("host", "dmesg")
    assert "Brought up 2 nodes, 64 CPUs" in dmesg


def test_setup_discard_keeps_old_settings(node_store, sh, clk):
    into_firmware(sh, clk)
    out = []
    firmware.run(node_store, "setup", out.append, scripted(["5", "1", "0", "6", "3"]))
    assert "* you have unsaved changes" in "\n".join(out)
    with session(node_store) as s:
        assert s.node.system.firmware.secure_boot


def test_setup_leak_response_and_bootnext(node_store, sh, clk):
    into_firmware(sh, clk)
    firmware.run(
        node_store,
        "setup",
        lambda x: None,
        scripted(["3", "1", "0", "4", "5", "5", "0", "6", "1"]),
    )
    with session(node_store) as s:
        assert s.node.chassis.cooling.leak_response == "log-only"
    clk.advance(20)
    with session(node_store) as s:
        assert s.node.system.fw_stop == "shell"  # BootNext pointed at position 5


def test_boot_manager_pxe_then_linux(node_store, sh, clk):
    into_firmware(sh, clk)
    out = []
    how = firmware.run(node_store, "bootmgr", out.append, scripted(["2", "1"]))
    text = "\n".join(out)
    assert "PXE-E16" in text and "No bootable option was found" in text
    assert how == "os"


def test_console_enters_firmware_and_boots(node_store, sh, clk, capsys, monkeypatch):
    monkeypatch.setenv("TRIAGELAB_FAST", "1")
    monkeypatch.setenv("TRIAGELAB_AUTOLOGIN", "1")
    into_firmware(sh, clk)
    monkeypatch.setattr("builtins.input", scripted(["6", "7", "exit", "1"]))
    monkeypatch.setattr(con, "run_shell", lambda store, kind: 0)
    con.open_console(node_store, "host")
    out = capsys.readouterr().out
    assert "Entering Setup" in out and "SBX Setup Utility" in out
    assert "UEFI Interactive Shell" in out and "Boot Manager" in out
    assert "Loading Linux 6.8.0-sbx" in out


def test_guide_fix_loader_and_startup_boot(node_store, sh, clk):
    into_firmware(sh, clk)
    shell_run(node_store, ["rm fs0:\\EFI\\sandbox\\shimx64.efi"])
    how, out = shell_run(
        node_store,
        [
            "cp fs0:\\EFI\\BOOT\\BOOTX64.EFI fs0:\\EFI\\sandbox\\shimx64.efi",
            "edit fs0:\\startup.nsh",
            "echo -off",
            "echo booting Linux from startup.nsh",
            "fs0:\\EFI\\sandbox\\shimx64.efi",
            ".",
            "reset",
        ],
    )
    assert how == "reset"
    clk.advance(40)
    with session(node_store) as s:
        assert s.view.host_up and s.node.system.boot_attempts == [0]  # loader is back
    # with the shell first in line, startup.nsh boots Linux by itself
    sh("host", "efibootmgr -o 0004,0000")
    sh("host", "reboot")
    clk.advance(20)
    how, out = shell_run(node_store, [])
    assert how == "os" and "booting Linux from startup.nsh" in out
