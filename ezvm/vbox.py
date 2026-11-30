"""Thin wrapper around VBoxManage, VirtualBox's command-line tool."""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Callable

INSTALL_URL = "https://www.virtualbox.org/wiki/Downloads"
WINGET_ID = "Oracle.VirtualBox"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class VBoxError(RuntimeError):
    pass


def find_vboxmanage() -> str | None:
    if found := shutil.which("VBoxManage"):
        return found
    candidates = []
    for var in ("VBOX_MSI_INSTALL_PATH", "VBOX_INSTALL_PATH"):
        if os.environ.get(var):
            candidates.append(Path(os.environ[var]) / "VBoxManage.exe")
    if os.name == "nt":
        for var in ("ProgramFiles", "ProgramW6432"):
            if os.environ.get(var):
                candidates.append(Path(os.environ[var]) / "Oracle" / "VirtualBox" / "VBoxManage.exe")
    else:
        candidates += [
            Path("/usr/bin/VBoxManage"),
            Path("/usr/local/bin/VBoxManage"),
            Path("/Applications/VirtualBox.app/Contents/MacOS/VBoxManage"),
        ]
    return next((str(p) for p in candidates if p.is_file()), None)


def not_installed_message() -> str:
    msg = f"VirtualBox isn't installed (couldn't find VBoxManage). Get it from {INSTALL_URL}"
    if os.name == "nt":
        msg += " or run: ezvm install-virtualbox"
    return msg


def _quote(arg: str) -> str:
    return subprocess.list2cmdline([arg]) if os.name == "nt" else shlex.quote(arg)


def _key_values(text: str) -> dict[str, str]:
    """Parse VBoxManage --machinereadable output (key="value" lines)."""
    out = {}
    for line in text.splitlines():
        m = re.match(r'^"?([^"=]+)"?="?(.*?)"?$', line.strip())
        if m:
            out[m.group(1)] = m.group(2)
    return out


class VBox:
    def __init__(self, exe: str | None = None, dry_run: bool = False, log: Callable[[str], None] = print):
        self.exe = exe or find_vboxmanage()
        self.dry_run = dry_run
        self.log = log
        if not self.exe and not dry_run:
            raise VBoxError(not_installed_message())

    def run(self, *args: str, change: bool = True) -> str:
        """Run VBoxManage. In a dry run, commands that change anything are only printed."""
        if self.dry_run and change:
            self.log("  $ VBoxManage " + " ".join(_quote(a) for a in args))
            return ""
        if not self.exe:
            return ""
        proc = subprocess.run(
            [self.exe, *args], capture_output=True, text=True,
            encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()
            raise VBoxError(f"VBoxManage {args[0]} failed: {detail}")
        return proc.stdout

    def version(self) -> str:
        return self.run("--version", change=False).strip()

    def vms(self) -> dict[str, str]:
        """{name: uuid} of registered VMs."""
        out = self.run("list", "vms", change=False)
        return {m.group(1): m.group(2) for m in re.finditer(r'^"(.*)" \{([0-9a-fA-F-]+)\}\s*$', out, re.M)}

    def running_vms(self) -> set[str]:
        out = self.run("list", "runningvms", change=False)
        return set(re.findall(r'^"(.*)" \{', out, re.M))

    def vm_folder(self, name: str) -> Path:
        if self.dry_run:
            return Path("<VirtualBox VMs folder>") / name
        cfg = _key_values(self.run("showvminfo", name, "--machinereadable", change=False)).get("CfgFile")
        if not cfg:
            raise VBoxError(f"couldn't find the folder of VM {name!r}")
        return Path(cfg).parent

    def machine_folder(self) -> Path | None:
        """Where VirtualBox puts new VMs (None in a dry run or if unknown)."""
        out = self.run("list", "systemproperties", change=False)
        m = re.search(r"^Default machine folder:\s*(.+)$", out, re.M)
        return Path(m.group(1).strip()) if m else None

    def controllers(self, name: str) -> list[str]:
        """Names of a VM's storage controllers (empty in a dry run)."""
        if self.dry_run:
            return []
        info = _key_values(self.run("showvminfo", name, "--machinereadable", change=False))
        return [v for k, v in sorted(info.items()) if k.startswith("storagecontrollername")]

    def media_paths(self) -> list[Path]:
        """Disk and ISO files VirtualBox knows about (attached to a VM or listed in its media manager)."""
        paths = []
        for kind in ("dvds", "hdds"):
            out = self.run("list", kind, change=False)
            paths += [Path(m.group(1).strip()) for m in re.finditer(r"^Location:\s*(.+)$", out, re.M)]
        return paths

    def detect_iso(self, iso: Path) -> dict[str, str]:
        """What VirtualBox makes of an ISO: OSTypeId, OSVersion, IsInstallSupported..."""
        if not self.exe:
            return {}
        try:
            return _key_values(self.run("unattended", "detect", f"--iso={iso}", "--machine-readable", change=False))
        except VBoxError:  # an ISO VirtualBox doesn't recognise makes detect fail outright
            return {}

    def start(self, name: str, mode: str) -> None:
        self.run("startvm", name, "--type", mode)

    def delete_vm(self, name: str) -> Path | None:
        """Power off, unregister and delete a VM with its disks.

        Returns the VM's folder if files are left in it that couldn't be deleted (for example logs a
        stuck VirtualBox process still holds open)."""
        folder = None if self.dry_run else self.vm_folder(name)
        if not self.dry_run and name in self.running_vms():
            self.run("controlvm", name, "poweroff")
        for attempt in range(10):  # the VM's session can take a moment to unlock after power-off
            try:
                self.run("unregistervm", name, "--delete")
                break
            except VBoxError:
                if attempt == 9:
                    raise
                time.sleep(1)
        # VirtualBox leaves the folder behind if it can't delete everything (Logs, mostly). A new VM
        # with the same name would land in it and fail to start, so clear it while we can.
        for _ in range(5):
            if not folder or not folder.exists():
                return None
            shutil.rmtree(folder, ignore_errors=True)
            if folder.exists():
                time.sleep(1)
        return folder
