"""UEFI shell on the host console.

Runs while the host sits in its firmware. Covers the commands you actually use
on a real box: map, ls/cd/type, devtree, dh, drivers, pci, smbiosview, memmap,
dmpstore, bcfg, ifconfig, reset, exit, plus .nsh scripts and starting .efi
programs (the OS loader, or the diagnostics on the USB stick).

Every command that changes something (files, boot options) goes through a
session, so it's saved and the rest of the lab sees it.
"""

from __future__ import annotations

import os
import shlex
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from triagelab.core import actions, clock, uefi
from triagelab.core.actions import ResetType
from triagelab.core.models import BootOption, NodeState, PowerState
from triagelab.core.runtime import Session, session
from triagelab.core.store import Store

VERSION_LINES = [
    "UEFI Interactive Shell v2.2",
    "Sandbox Firmware {bios}",
    "UEFI v2.80 (Sandbox Systems, 0x00020301)",
]

SIGNED = {"shimx64.efi", "grubx64.efi", "bootx64.efi", "fbx64.efi", "mmx64.efi"}
OS_LOADERS = {"shimx64.efi", "grubx64.efi", "bootx64.efi", "fbx64.efi"}


class ShellError(Exception):
    pass


class Leave(Exception):
    """Stop the shell. `how` is what the console should do next."""

    def __init__(self, how: str) -> None:
        super().__init__(how)
        self.how = how


@dataclass
class Help:
    summary: str
    usage: str = ""
    notes: list[str] = field(default_factory=list)


HELP: dict[str, Help] = {
    "help": Help("list commands, or show help for one", "help [command]"),
    "map": Help(
        "show the mapping table (fsN: and blkN: names for devices)",
        "map [-r] [-v]",
        ["-r  rescan devices first", "-v  include media type and description"],
    ),
    "ls": Help("list a directory", "ls [path]", ["alias: dir"]),
    "cd": Help("change directory", "cd [path]", ["cd ..  goes up, cd \\  goes to the root"]),
    "type": Help("print a text file", "type <file>", ["alias: cat"]),
    "edit": Help(
        "write a text file (line mode: finish with a line holding just a dot)",
        "edit <file>",
    ),
    "echo": Help(
        "print text, or turn script echo on/off",
        "echo [-on|-off] [text]",
        ["echo hello > fs0:\\note.txt   writes a file, >> appends"],
    ),
    "cp": Help("copy a file", "cp <source> <destination>"),
    "mv": Help("move or rename a file", "mv <source> <destination>"),
    "rm": Help("delete a file or directory", "rm <path>", ["alias: del"]),
    "mkdir": Help("create a directory", "mkdir <path>", ["alias: md"]),
    "vol": Help("show the volume label of a file system", "vol [fsN:]"),
    "devtree": Help("show the device tree (controllers and what hangs off them)", "devtree"),
    "dh": Help(
        "dump handles and the protocols on them",
        "dh [handle] [-p protocol]",
        ["dh 4A          one handle", "dh -p BlockIo  every handle with BlockIo"],
    ),
    "drivers": Help("list loaded UEFI drivers", "drivers"),
    "devices": Help("list devices with the driver managing them", "devices"),
    "connect": Help("connect drivers to devices", "connect [-r]"),
    "pci": Help(
        "list PCI devices, or show one in detail",
        "pci [bus dev func] [-i]",
        ["pci 3b 00 00 -i   config header and link status for 3b:00.0"],
    ),
    "smbiosview": Help(
        "show SMBIOS tables",
        "smbiosview [-t type]",
        ["types: 0 BIOS, 1 system, 2 board, 3 chassis, 4 CPU, 9 slots, 17 memory, 38 IPMI"],
    ),
    "memmap": Help("show the UEFI memory map", "memmap"),
    "acpiview": Help("list ACPI tables", "acpiview -l"),
    "dmpstore": Help(
        "dump UEFI variables",
        "dmpstore [name]",
        ["dmpstore BootOrder", "dmpstore Boot0000"],
    ),
    "bcfg": Help(
        "manage boot options",
        'bcfg boot dump [-v] | add <pos> <file> "<desc>" | mv <from> <to> | rm <pos>',
        [
            "positions are indexes into BootOrder (bcfg boot dump shows them)",
            'bcfg boot add 0 fs0:\\EFI\\sandbox\\grubx64.efi "Linux (grub only)"',
        ],
    ),
    "ifconfig": Help("network interfaces", "ifconfig -l | ifconfig -s eth0 dhcp"),
    "ping": Help("ping a host", "ping <ip>"),
    "ver": Help("shell and firmware version", "ver"),
    "date": Help("show the date", "date"),
    "time": Help("show the time", "time"),
    "getmtc": Help("show the monotonic counter", "getmtc"),
    "stall": Help("wait for a number of microseconds", "stall <us>"),
    "set": Help("list or set shell variables", "set [name [value]] | set -d name"),
    "alias": Help("list command aliases", "alias"),
    "cls": Help("clear the screen", "cls"),
    "mode": Help("show console modes", "mode"),
    "reset": Help(
        "reset the system",
        "reset [-w | -c | -s | -fwui]",
        ["-w warm, -c cold, -s shut down, -fwui reboot into Setup"],
    ),
    "exit": Help("leave the shell and go back to the Boot Manager", "exit"),
}

ALIASES = {"dir": "ls", "cat": "type", "del": "rm", "md": "mkdir", "?": "help"}


def _fmt_size(n: int) -> str:
    return f"{n:,}"


class Shell:
    def __init__(
        self,
        store: Store,
        out: Callable[[str], None] = print,
        inp: Callable[[str], str] | None = None,
    ) -> None:
        self.store = store
        self.out = out
        self.inp = inp or (lambda prompt: input(prompt))
        self.fs: str | None = None
        self.cwd = {"fs0": "\\", "fs1": "\\"}
        self.vars: dict[str, str] = {"path": ".\\;fs0:\\efi\\tools\\;fs0:\\;fs1:\\"}
        self.echo_on = True
        self.lasterror = 0
        self.power_on_at = None

    # plumbing

    @contextmanager
    def _session(self, cmd: str) -> Iterator[Session]:
        # save first, then leave: Leave must not roll back what the command did
        pending: Leave | None = None
        with session(self.store) as s:  # the line itself was audited in execute()
            try:
                yield s
            except Leave as e:
                pending = e
        if pending:
            raise pending

    def _check(self, s: Session) -> None:
        sysm = s.node.system
        if sysm.power_state is not PowerState.ON or sysm.power_on_at != self.power_on_at:
            raise Leave("gone")

    @property
    def prompt(self) -> str:
        if self.fs is None:
            return "Shell> "
        return f"{self.fs.upper()}:{self.cwd[self.fs]}> "

    def resolve(self, arg: str) -> tuple[str, str]:
        """'fs1:\\diag\\x.efi', '\\EFI', 'sandbox\\grub.cfg', '..' -> (fs, absolute path)."""
        arg = arg.replace("/", "\\")
        fs = self.fs
        if ":" in arg:
            head, arg = arg.split(":", 1)
            fs = head.lower()
            if fs not in uefi.FS_VOLUME:
                raise ShellError(f"{head}: is not a valid mapping")
            if not arg:
                return fs, self.cwd[fs]
        if fs is None:
            raise ShellError("no file system selected, type fs0: or fs1: first")
        base = "\\" if arg.startswith("\\") else self.cwd[fs]
        parts = [p for p in (base + "\\" + arg).split("\\") if p and p != "."]
        stack: list[str] = []
        for p in parts:
            if p == "..":
                if stack:
                    stack.pop()
            else:
                stack.append(p)
        return fs, "\\" + "\\".join(stack)

    # running

    def banner(self, node: NodeState) -> list[str]:
        lines = [v.format(bios=node.system.bios_version) for v in VERSION_LINES]
        return lines + self.map_lines(node, verbose=False)

    def run(self) -> str:
        with session(self.store) as s:
            self.power_on_at = s.node.system.power_on_at
            for line in self.banner(s.node):
                self.out(line)
            startup = next(
                (fs for fs in ("fs0", "fs1") if uefi.file_exists(s.node, fs, "\\startup.nsh")),
                None,
            )
        try:
            if startup:
                self.out("Press ESC in 5 seconds to skip startup.nsh, any other key to continue.")
                if not os.environ.get("TRIAGELAB_FAST"):
                    time.sleep(1.0)
                self.execute(f"{startup}:\\startup.nsh")
            while True:
                try:
                    line = self.inp(self.prompt)
                except EOFError:
                    return "detach"
                self.execute(line)
        except Leave as e:
            return e.how

    def execute(self, line: str, args: list[str] | None = None) -> None:
        line = self._expand(line.strip(), args or [])
        if not line or line.startswith("#"):
            return
        with self.store.transaction() as tx:
            tx.audit(clock.now(), "host-fw", f"uefi> {line}")
        redirect = None
        for op in (">>", ">"):
            if f" {op} " in f" {line} ":
                left, right = line.rsplit(op, 1)
                line, redirect = left.strip(), (op, right.strip())
                break
        try:
            words = shlex.split(line, posix=False)
        except ValueError:
            words = line.split()
        words = [w[1:-1] if len(w) > 1 and w[0] == w[-1] == '"' else w for w in words]
        try:
            lines = self.dispatch(words)
            self.lasterror = 0
        except ShellError as e:
            lines = [str(e)]
            self.lasterror = 1
        if redirect:
            op, target = redirect
            fs, path = self.resolve(target)
            with self._session(f"{line} {op} {target}") as s:
                self._check(s)
                text = "".join(x + "\n" for x in lines)
                uefi.write_file(s.node, fs, path, text, append=op == ">>")
            return
        for x in lines:
            self.out(x)

    def _expand(self, line: str, args: list[str]) -> str:
        for i, a in enumerate(args):
            line = line.replace(f"%{i}", a)
        env = dict(self.vars)
        env["cwd"] = f"{self.fs}:{self.cwd[self.fs]}" if self.fs else ""
        env["lasterror"] = f"0x{self.lasterror:X}"
        env["uefishellversion"] = "2.2"
        for k, v in env.items():
            line = line.replace(f"%{k}%", v)
        return line

    def dispatch(self, words: list[str]) -> list[str]:
        cmd = words[0].lower()
        args = words[1:]
        if cmd.endswith(":") and cmd[:-1] in uefi.FS_VOLUME and not args:
            self.fs = cmd[:-1]
            return []
        cmd = ALIASES.get(cmd, cmd)
        fn = getattr(self, f"c_{cmd}", None)
        if fn is not None:
            return fn(args)
        return self.run_program(words[0], args)

    # programs and scripts

    def _find_program(self, s: Session, name: str) -> tuple[str, str] | None:
        candidates = [name] if "." in name.rsplit("\\", 1)[-1] else [name + ".nsh", name + ".efi"]
        for c in candidates:
            try:
                fs, path = self.resolve(c)
            except ShellError:
                continue
            if uefi.file_exists(s.node, fs, path):
                return fs, path
        if ":" not in name and "\\" not in name:
            for d in self.vars.get("path", "").split(";"):
                if not d or d == ".\\":
                    continue
                for c in candidates:
                    try:
                        fs, path = self.resolve(d + c)
                    except ShellError:
                        continue
                    if uefi.file_exists(s.node, fs, path):
                        return fs, path
        return None

    def run_program(self, name: str, args: list[str]) -> list[str]:
        with self._session(name) as s:
            self._check(s)
            found = self._find_program(s, name)
            if found is None:
                raise ShellError(f"'{name}' is not a shell command or a program on the path.")
            fs, path = found
            entry = uefi.lookup(s.node, fs, path)
            assert entry is not None
            if path.lower().endswith(".nsh"):
                script = entry.content or ""
            else:
                return self._run_efi(s, fs, path, entry)
        return self._run_script(script, [f"{fs}:{path}", *args])

    def _run_script(self, text: str, args: list[str]) -> list[str]:
        saved = self.echo_on
        skipping = False
        for raw in text.splitlines():
            line = raw.strip()
            low = line.lower()
            if low.startswith("if exist "):
                target = line[9:].split(" then")[0].strip()
                try:
                    fs, path = self.resolve(self._expand(target, args))
                    with session(self.store) as s:
                        skipping = uefi.lookup(s.node, fs, path) is None
                except ShellError:
                    skipping = True
                continue
            if low == "endif":
                skipping = False
                continue
            if low == "else":
                skipping = not skipping
                continue
            if skipping or not line or line.startswith("#"):
                continue
            quiet = line.startswith("@")
            line = line.lstrip("@")
            if line.lower().startswith("echo -off"):
                self.echo_on = False
                continue
            if line.lower().startswith("echo -on"):
                self.echo_on = True
                continue
            if self.echo_on and not quiet:
                self.out(f"{self.prompt}{line}")
            self.execute(line, args)
        self.echo_on = saved
        return []

    def _run_efi(self, s: Session, fs: str, path: str, entry: uefi.FileEntry) -> list[str]:
        name = entry.name.lower()
        fw = s.node.system.firmware
        if entry.content is not None:
            return ["Command Error Status: Load Error (not an EFI image)"]
        if fw.secure_boot and name not in SIGNED:
            return ["Command Error Status: Access Denied"]
        if name == "mmx64.efi":
            return ["MokManager: no pending key enrollment requests, nothing to do."]
        if name in OS_LOADERS:
            device = next((d for d, f in uefi.FS_DEVICE.items() if f == fs), "")
            opt = next(
                (
                    o
                    for o in fw.boot_options
                    if o.device == device and o.file.lower() == path.lower()
                ),
                None,
            )
            for line in ["", "Welcome to GRUB!", "", "Booting `Sandbox Linux 6.8.0-sbx'", ""]:
                self.out(line)
            actions.fw_start_os(s.tx, s.node, s.now, opt.num if opt else None)
            raise Leave("os")
        if name == "sbxdiag.efi":
            lines = diag_report(s)
            uefi.write_file(s.node, "fs1", "\\diag\\results.txt", "\n".join(lines) + "\n")
            return lines + ["", "Results saved to fs1:\\diag\\results.txt"]
        return ["Command Error Status: Unsupported"]

    # commands

    def c_help(self, args: list[str]) -> list[str]:
        if args:
            name = ALIASES.get(args[0].lower(), args[0].lower())
            h = HELP.get(name)
            if h is None:
                raise ShellError(f"help: no help for '{args[0]}'")
            out = [f"{name} - {h.summary}", "", f"  {h.usage}"]
            if h.notes:
                out.append("")
                out += [f"  {n}" for n in h.notes]
            return out
        out = ["Commands (help <command> for details):"]
        for name, h in sorted(HELP.items()):
            out.append(f"  {name:<11} {h.summary}")
        out += [
            "",
            "Switch file systems with fs0: / fs1:. Run a script or program by typing its name.",
        ]
        return out

    def map_lines(self, node: NodeState, verbose: bool) -> list[str]:
        out = ["Mapping table"]
        for b in uefi.mapping(node):
            aliases = f"{b.alias}:;" if b.alias else ""
            blk = ""
            if b.fs:
                match = next(
                    (x.name for x in uefi.mapping(node) if not x.fs and x.path == b.path), ""
                )
                blk = f"{match}:" if match else ""
            out.append(f"{b.name:>9}: Alias(s):{aliases}{blk}")
            out.append(f"          {b.path}")
            if verbose:
                out.append(f"          Media Type: {b.media}   {b.desc}")
        return out

    def c_map(self, args: list[str]) -> list[str]:
        with session(self.store) as s:
            return self.map_lines(s.node, verbose="-v" in args)

    def _dir_entries(self, args: list[str]) -> tuple[str, str, list[uefi.FileEntry]]:
        fs, path = self.resolve(args[0] if args else ".")
        with session(self.store) as s:
            e = uefi.lookup(s.node, fs, path)
            if e is None:
                raise ShellError(f"ls: File not found - '{args[0] if args else path}'")
            if not e.is_dir:
                return fs, path.rsplit("\\", 1)[0] or "\\", [e]
            return fs, path, uefi.list_dir(s.node, fs, path)

    def c_ls(self, args: list[str]) -> list[str]:
        fs, path, items = self._dir_entries(args)
        shown = path if path.endswith("\\") else path + "\\"
        out = [f"Directory of: {fs.upper()}:{shown}"]
        dirs = 2 if path != "\\" else 0
        if path != "\\":
            out.append(f"{uefi.IMAGE_DATE:%m/%d/%Y  %H:%M} <DIR>          0  .")
            out.append(f"{uefi.IMAGE_DATE:%m/%d/%Y  %H:%M} <DIR>          0  ..")
        total = files = 0
        for e in items:
            if e.is_dir:
                dirs += 1
                out.append(f"{e.date:%m/%d/%Y  %H:%M} <DIR>          0  {e.name}")
            else:
                files += 1
                total += e.size
                out.append(f"{e.date:%m/%d/%Y  %H:%M} {_fmt_size(e.size):>16}  {e.name}")
        out.append(f"{files:>10} File(s) {_fmt_size(total):>11} bytes")
        out.append(f"{dirs:>10} Dir(s)")
        return out

    def c_cd(self, args: list[str]) -> list[str]:
        if not args:
            return [f"{self.fs}:{self.cwd[self.fs]}" if self.fs else ""]
        fs, path = self.resolve(args[0])
        with session(self.store) as s:
            e = uefi.lookup(s.node, fs, path)
        if e is None or not e.is_dir:
            raise ShellError(f"cd: Invalid directory - '{args[0]}'")
        self.cwd[fs] = e.path if e.path != "" else "\\"
        self.fs = fs
        return []

    def c_vol(self, args: list[str]) -> list[str]:
        fs = args[0].rstrip(":").lower() if args else self.fs
        if fs not in uefi.FS_VOLUME:
            raise ShellError("vol: no file system selected")
        return [f"Volume {uefi.FS_VOLUME[fs]} (rw)", "  FAT32 file system"]

    def c_type(self, args: list[str]) -> list[str]:
        if not args:
            raise ShellError("type: Too few arguments")
        fs, path = self.resolve(args[0])
        with session(self.store) as s:
            e = uefi.lookup(s.node, fs, path)
        if e is None or e.is_dir:
            raise ShellError(f"type: File not found - '{args[0]}'")
        if e.content is None:
            return ["type: binary file, not shown"]
        return e.content.splitlines()

    def c_edit(self, args: list[str]) -> list[str]:
        if not args:
            raise ShellError("edit: Too few arguments")
        fs, path = self.resolve(args[0])
        with session(self.store) as s:
            e = uefi.lookup(s.node, fs, path)
        if e is not None and e.content is not None:
            self.out(f"--- {fs.upper()}:{path} (current contents) ---")
            for i, line in enumerate(e.content.splitlines(), 1):
                self.out(f"{i:3}  {line}")
        self.out(
            "Type the new contents. A line with just . saves, an empty file keeps the old one."
        )
        lines: list[str] = []
        while True:
            try:
                line = self.inp("")
            except EOFError:
                break
            if line.strip() == ".":
                break
            lines.append(line)
        if not lines:
            return ["edit: nothing written"]
        with self._session(f"edit {args[0]}") as s:
            self._check(s)
            uefi.write_file(s.node, fs, path, "\n".join(lines) + "\n")
        return [f"Saved {fs.upper()}:{path}"]

    def c_echo(self, args: list[str]) -> list[str]:
        if args and args[0].lower() in ("-on", "-off"):
            self.echo_on = args[0].lower() == "-on"
            return []
        return [" ".join(args)]

    def c_cp(self, args: list[str]) -> list[str]:
        if len(args) < 2:
            raise ShellError("cp: Too few arguments")
        sfs, spath = self.resolve(args[0])
        dfs, dpath = self.resolve(args[1])
        with self._session(f"cp {args[0]} {args[1]}") as s:
            self._check(s)
            src = uefi.lookup(s.node, sfs, spath)
            if src is None or src.is_dir:
                raise ShellError(f"cp: File not found - '{args[0]}'")
            dst = uefi.lookup(s.node, dfs, dpath)
            if dst is not None and dst.is_dir:
                dpath = dpath.rstrip("\\") + "\\" + src.name
            if src.content is None:
                uefi.write_binary(s.node, dfs, dpath, src.size)
            else:
                uefi.write_file(s.node, dfs, dpath, src.content)
        return [f"Copying {sfs.upper()}:{spath} -> {dfs.upper()}:{dpath}", "- [ok]"]

    def c_mv(self, args: list[str]) -> list[str]:
        out = self.c_cp(args)
        sfs, spath = self.resolve(args[0])
        with self._session(f"mv {args[0]}") as s:
            uefi.delete(s.node, sfs, spath)
        return out[:1]

    def c_rm(self, args: list[str]) -> list[str]:
        if not args:
            raise ShellError("rm: Too few arguments")
        fs, path = self.resolve(args[0])
        if path == "\\":
            raise ShellError("rm: refusing to delete the root directory")
        with self._session(f"rm {args[0]}") as s:
            self._check(s)
            if uefi.lookup(s.node, fs, path) is None:
                raise ShellError(f"rm: File not found - '{args[0]}'")
            uefi.delete(s.node, fs, path)
        return [f"Deleting '{fs.upper()}:{path}'", "Delete successful."]

    def c_mkdir(self, args: list[str]) -> list[str]:
        if not args:
            raise ShellError("mkdir: Too few arguments")
        fs, path = self.resolve(args[0])
        with self._session(f"mkdir {args[0]}") as s:
            self._check(s)
            uefi.make_dir(s.node, fs, path)
        return []

    def c_devtree(self, args: list[str]) -> list[str]:
        with session(self.store) as s:
            hs = uefi.handles(s.node)
        by = {h.num: h for h in hs}
        out = ["Device Tree"]

        def walk(h: uefi.Handle, depth: int) -> None:
            out.append(f"{'  ' * depth}Ctrl[{h.num:02X}] {h.name}")
            for c in h.children:
                walk(by[c], depth + 1)

        for h in hs:
            if h.parent is None:
                walk(h, 1)
        return out

    def c_dh(self, args: list[str]) -> list[str]:
        with session(self.store) as s:
            hs = uefi.handles(s.node)
        proto = None
        if "-p" in args:
            i = args.index("-p")
            proto = args[i + 1].lower() if i + 1 < len(args) else ""
            args = args[:i] + args[i + 2 :]
        if args:
            num = int(args[0], 16)
            h = next((x for x in hs if x.num == num), None)
            if h is None:
                raise ShellError(f"dh: Handle not found - '{args[0]}'")
            out = [f"Handle {h.num:02X} ({h.name})"]
            for p in h.protocols:
                out.append(f"  {p}" + (f": {h.path}" if p == "DevicePath" else ""))
            if h.parent is not None:
                out.append(f"  Parent controller: {h.parent:02X}")
            if h.children:
                out.append(f"  Child controllers: {' '.join(f'{c:02X}' for c in h.children)}")
            return out
        out = ["Handle dump"]
        for h in hs:
            if proto and proto not in (p.lower() for p in h.protocols):
                continue
            out.append(f"  {h.num:02X}: {' '.join(h.protocols)}  ({h.name})")
        return out

    def c_drivers(self, args: list[str]) -> list[str]:
        out = [
            "          T   D",
            "     VERSION  E  Y  DRIVER NAME",
            "     -------- -  -  -----------",
        ]
        for i, (ver, kind, name) in enumerate(uefi.DRIVERS):
            out.append(f"  {0x80 + i:02X} {ver} {kind}  X  {name}")
        return out

    def c_devices(self, args: list[str]) -> list[str]:
        with session(self.store) as s:
            hs = uefi.handles(s.node)
        out = [
            "     C  T  D",
            "     T  Y  C  I",
            "     R  P  F  A  DEVICE NAME",
            "     -- -  -  -  -----------",
        ]
        for h in hs:
            kind = "R" if h.parent is None else ("B" if h.children else "D")
            out.append(f"  {h.num:02X} {kind}  -  {len(h.children)}  {h.name}")
        return out

    def c_connect(self, args: list[str]) -> list[str]:
        with session(self.store) as s:
            hs = uefi.handles(s.node)
        return [f"Connect - Handle [{h.num:02X}] Result Success." for h in hs if h.parent is None]

    def c_pci(self, args: list[str]) -> list[str]:
        with session(self.store) as s:
            devs = s.view.node.pcie.devices
        info = "-i" in args
        args = [a for a in args if a != "-i"]
        if args:
            want = tuple(int(a, 16) for a in args[:3])
            for d in devs:
                b, dv, fn = int(d.bdf[5:7], 16), int(d.bdf[8:10], 16), int(d.bdf[11], 16)
                if (b, dv, fn)[: len(want)] == want:
                    return self._pci_detail(d, info)
            raise ShellError("pci: no device at that address")
        out = ["   Seg  Bus  Dev  Func", "   ---  ---  ---  ----"]
        from triagelab.tools.hosttools import _CLASS

        for d in devs:
            b, dv, fn = d.bdf[5:7], d.bdf[8:10], d.bdf[11]
            cls = _CLASS.get(d.class_code >> 8, "Device")
            out.append(f"    00   {b.upper()}   {dv.upper()}    0{fn} ==> {cls}")
            out.append(
                f"             Vendor {d.vendor_id:04X} Device {d.device_id:04X} "
                f"Prog Interface {d.class_code & 0xFF:X}"
            )
        return out

    def _pci_detail(self, d, info: bool) -> list[str]:
        out = [
            f"  PCI Segment 00 Bus {d.bdf[5:7].upper()} Device {d.bdf[8:10].upper()} "
            f"Func {d.bdf[11]}",
            f"  {d.name}",
            f"  Vendor ID:    {d.vendor_id:04X}",
            f"  Device ID:    {d.device_id:04X}",
            f"  Class Code:   {d.class_code:06X}",
            "  Header Type:  " + ("01 (PCI-PCI bridge)" if d.kind == "root_port" else "00"),
        ]
        if info and d.link:
            ln = d.link
            out += [
                "  PCI Express Capability:",
                f"    Link Capabilities: max speed {ln.cap_speed_gts:g} GT/s, "
                f"max width x{ln.cap_width}",
                f"    Link Status:       speed {ln.sta_speed_gts:g} GT/s, width x{ln.sta_width}"
                + (
                    "   <-- below capability"
                    if (ln.sta_speed_gts, ln.sta_width) < (ln.cap_speed_gts, ln.cap_width)
                    else ""
                ),
                f"    AER correctable errors logged: {d.aer.correctable}",
            ]
        return out

    def c_smbiosview(self, args: list[str]) -> list[str]:
        want = None
        if "-t" in args:
            i = args.index("-t")
            want = int(args[i + 1], 0) if i + 1 < len(args) else None
        with session(self.store) as s:
            recs = uefi.smbios(s.view.node)
        out = ["SMBIOS Entry Point Structure:", "  Version: 3.6", ""]
        for typ, handle, lines in recs:
            if want is not None and typ != want:
                continue
            out.append("=" * 52)
            out.append(f"Type={typ}, Handle=0x{handle:04X}")
            out += [f"  {x}" for x in lines]
        return out

    def c_memmap(self, args: list[str]) -> list[str]:
        with session(self.store) as s:
            total = sum(d.size_gb for d in s.view.node.system.memory if d.status.value == "OK")
        top = 0x100000000 + total * (1 << 30) - 0x80000000
        rows = [
            ("Available", 0x0, 0x9FFFF),
            ("Reserved", 0xA0000, 0xFFFFF),
            ("Available", 0x100000, 0x6EFFFFFF),
            ("BS_Code", 0x6F000000, 0x6F7FFFFF),
            ("BS_Data", 0x6F800000, 0x6FFFFFFF),
            ("ACPI_Recl", 0x70000000, 0x7003FFFF),
            ("ACPI_NVS", 0x70040000, 0x7FFFFFFF),
            ("MMIO", 0x80000000, 0xFEFFFFFF),
            ("Available", 0x100000000, top - 1),
        ]
        out = ["Type       Start            End              # Pages          Attributes"]
        sums: dict[str, int] = {}
        for typ, a, b in rows:
            pages = (b - a + 1) // 4096
            sums[typ] = sums.get(typ, 0) + pages
            out.append(f"{typ:<10} {a:016X}-{b:016X} {pages:016X} 000000000000000F")
        out.append("")
        for typ, pages in sums.items():
            out.append(f"  {typ:<10}: {pages:>10,} Pages ({pages * 4096 // (1 << 20):,} MB)")
        return out

    def c_acpiview(self, args: list[str]) -> list[str]:
        return [
            "Installed ACPI tables:",
            "  FACP  APIC  MCFG  SRAT  SLIT  HPET  SPCR  BERT  HEST  DSDT  SSDT",
        ]

    def c_dmpstore(self, args: list[str]) -> list[str]:
        with session(self.store) as s:
            lines = uefi.dmpstore_lines(s.node, args[0] if args else None)
        if not lines:
            raise ShellError(f"dmpstore: No matching variables found. Name - '{args[0]}'")
        return lines

    def c_bcfg(self, args: list[str]) -> list[str]:
        if len(args) < 2 or args[0].lower() != "boot":
            raise ShellError("bcfg: usage: bcfg boot dump|add|mv|rm ...  (help bcfg)")
        sub, rest = args[1].lower(), args[2:]
        with self._session("bcfg " + " ".join(args)) as s:
            self._check(s)
            fw = s.node.system.firmware
            order = list(fw.boot_order)
            if sub == "dump":
                out = []
                for i, num in enumerate(order):
                    opt = fw.option(num)
                    if opt is None:
                        continue
                    out += [
                        f"Option: {i:02X}. Variable: Boot{num:04X}",
                        f"  Desc    - {opt.desc}",
                        f"  DevPath - {uefi.option_path(s.node, opt)}",
                        f"  Optional- {'N' if opt.active else 'Y (inactive)'}",
                    ]
                return out
            if sub == "mv" and len(rest) >= 2:
                a, b = int(rest[0], 16), int(rest[1], 16)
                if not (0 <= a < len(order) and 0 <= b < len(order)):
                    raise ShellError("bcfg: Invalid argument - position out of range")
                order.insert(b, order.pop(a))
                fw.boot_order = order
                return [f"bcfg: Boot{order[b]:04X} moved to position {b}"]
            if sub == "rm" and rest:
                a = int(rest[0], 16)
                if not 0 <= a < len(order):
                    raise ShellError("bcfg: Invalid argument - position out of range")
                num = order.pop(a)
                fw.boot_order = order
                fw.boot_options = [o for o in fw.boot_options if o.num != num]
                return [f"bcfg: Boot{num:04X} deleted"]
            if sub == "add" and len(rest) >= 3:
                pos = int(rest[0], 16)
                fs, path = self.resolve(rest[1])
                if not uefi.file_exists(s.node, fs, path):
                    raise ShellError(f"bcfg: Invalid argument - '{rest[1]}'")
                used = {o.num for o in fw.boot_options}
                num = next(n for n in range(0x10000) if n not in used)
                opt = BootOption(
                    num=num,
                    desc=" ".join(rest[2:]),
                    kind="os",
                    device=uefi.DEVICE_FS[fs],
                    file=path,
                )
                fw.boot_options = [*fw.boot_options, opt]
                order.insert(min(pos, len(order)), num)
                fw.boot_order = order
                return [f"bcfg: Target = {num:04X}.", f"bcfg: Add Boot{num:04X} as {pos:02X}"]
        raise ShellError("bcfg: usage: bcfg boot dump|add|mv|rm ...  (help bcfg)")

    def c_ifconfig(self, args: list[str]) -> list[str]:
        with session(self.store) as s:
            fw = s.node.system.firmware
        if not fw.pxe_enabled:
            return ["ifconfig: no network interfaces (network boot is disabled in Setup)"]
        if "-s" in args:
            return [
                "Getting an address with DHCP on eth0 ...",
                "ifconfig: DHCP timed out, no offer",
            ]
        out = []
        for i in range(2):
            mac = uefi.nic_mac(i).lower()
            out += [
                "-" * 52,
                f"name         : eth{i}",
                "Media State  : Media present",
                "policy       : dhcp",
                f"mac addr     : {':'.join(mac[j : j + 2] for j in range(0, 12, 2))}",
                "ipv4 address : 0.0.0.0",
                "subnet mask  : 0.0.0.0",
                "default gateway: 0.0.0.0",
            ]
        return out

    def c_ping(self, args: list[str]) -> list[str]:
        if not args:
            raise ShellError("ping: Too few arguments")
        return [
            f"Ping {args[0]} 16 data bytes.",
            "Request timed out.",
            "4 packets transmitted, 0 received",
        ]

    def c_ver(self, args: list[str]) -> list[str]:
        with session(self.store) as s:
            return [v.format(bios=s.node.system.bios_version) for v in VERSION_LINES]

    def c_date(self, args: list[str]) -> list[str]:
        if args:
            raise ShellError(
                "date: the RTC is owned by the BMC in this sandbox, it can't be set here"
            )
        return [f"{clock.now():%m/%d/%Y}"]

    def c_time(self, args: list[str]) -> list[str]:
        if args:
            raise ShellError(
                "time: the RTC is owned by the BMC in this sandbox, it can't be set here"
            )
        return [f"{clock.now():%H:%M:%S} (UTC)"]

    def c_getmtc(self, args: list[str]) -> list[str]:
        return [f"{int(clock.now().timestamp() * 1000) & 0xFFFFFFFFFFFF:016X}"]

    def c_stall(self, args: list[str]) -> list[str]:
        if not args:
            raise ShellError("stall: Too few arguments")
        us = int(args[0], 0)
        if not os.environ.get("TRIAGELAB_FAST"):
            time.sleep(min(us / 1_000_000, 10))
        return []

    def c_set(self, args: list[str]) -> list[str]:
        if not args:
            return [f"  {k} = {v}" for k, v in sorted(self.vars.items())]
        if args[0] == "-d" and len(args) > 1:
            self.vars.pop(args[1].lower(), None)
            return []
        self.vars[args[0].lower()] = " ".join(args[1:])
        return []

    def c_alias(self, args: list[str]) -> list[str]:
        return [f"  {k} : {v}" for k, v in sorted(ALIASES.items())]

    def c_cls(self, args: list[str]) -> list[str]:
        return ["\033[2J\033[H"]

    def c_mode(self, args: list[str]) -> list[str]:
        return [
            "Available modes for console output device.",
            "  Col  80 Row  25  *",
            "  Col 100 Row  31",
        ]

    def c_reset(self, args: list[str]) -> list[str]:
        flag = args[0].lower() if args else "-w"
        with self._session("reset " + " ".join(args)) as s:
            self._check(s)
            if flag == "-s":
                actions.reset_system(s.tx, s.node, s.now, ResetType.FORCE_OFF)
                raise Leave("off")
            if flag == "-fwui":
                s.node.system.firmware.setup_on_next_boot = True
            actions.reset_system(s.tx, s.node, s.now, ResetType.FORCE_RESTART)
        raise Leave("reset")

    def c_exit(self, args: list[str]) -> list[str]:
        raise Leave("bootmgr")


def diag_report(s: Session) -> list[str]:
    v = s.view
    n = v.node
    warn = fail = 0
    out = ["SBX Hardware Check 1.4", ""]
    out.append("[Memory]")
    for d in n.system.memory:
        ok = d.status.value == "OK"
        fail += 0 if ok else 1
        out.append(
            f"  {d.loc:<9} {d.size_gb}GB LPDDR5X-{d.speed_mts} ... {'PASS' if ok else 'FAIL'}"
        )
    out.append("[PCIe]")
    for d in n.pcie.devices:
        if not (d.slot and d.link and d.bdf.endswith(".0")):
            continue
        ln = d.link
        degraded = (ln.sta_speed_gts, ln.sta_width) < (ln.cap_speed_gts, ln.cap_width)
        warn += degraded
        state = "WARN link below capability" if degraded else "PASS"
        out.append(
            f"  {d.slot:<6} {d.name.removeprefix('Sandbox '):<34} "
            f"{ln.sta_speed_gts:g} GT/s x{ln.sta_width} (capable {ln.cap_speed_gts:g} GT/s "
            f"x{ln.cap_width}) ... {state}"
        )
    out.append("[Cooling] (asked the BMC over KCS)")
    if not v.bmc_up:
        out.append("  BMC not responding ... FAIL")
        fail += 1
    else:
        flow = v.reading("coolant_flow")
        cin, cout = v.reading("coolant_in_temp"), v.reading("coolant_out_temp")
        if flow.value is None:
            out.append("  coolant loop monitor not reporting ... FAIL")
            fail += 1
        else:
            st = "PASS" if flow.status == "ok" else "WARN" if flow.status == "nc_low" else "FAIL"
            warn += st == "WARN"
            fail += st == "FAIL"
            out.append(
                f"  flow {flow.value:.2f} L/min, coolant in {cin.value:.0f} C, "
                f"out {cout.value:.0f} C ... {st}"
            )
        wet = v.leak_wet
        bad = [k for k, x in v.leaks.items() if x in ("open", "fail")]
        if wet:
            fail += 1
            out.append(f"  leak sensors wet: {', '.join(wet)} ... FAIL")
        elif bad:
            warn += 1
            out.append(f"  leak sensors not working: {', '.join(bad)} ... WARN")
        else:
            out.append("  leak sensors dry ... PASS")
    out.append("[BMC]")
    out.append(
        f"  KCS interface ... {'PASS' if v.bmc_up else 'FAIL'}"
        f"   firmware {n.manager.firmware_version}"
    )
    out += ["", f"Summary: {fail} failure(s), {warn} warning(s)"]
    return out
