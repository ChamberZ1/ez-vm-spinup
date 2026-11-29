"""The spin-up flow: get the image, create and configure the VM, start it."""
from __future__ import annotations

import ctypes
import os
import re
import secrets
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .catalog import Image, resolve
from .download import Progress, cache_dir, extract, fetch
from .vbox import VBox, VBoxError

START_MODES = ("gui", "headless", "none")


@dataclass
class Spec:
    """What to build. None means "pick a sensible default"."""
    image: Image | None = None  # a catalog image, or None with iso set
    iso: Path | None = None  # your own ISO file
    name: str | None = None
    cpus: int | None = None
    memory_mb: int | None = None
    disk_gb: int | None = None
    user: str = "user"
    password: str | None = None  # None: generate one
    full_name: str | None = None
    start: str = "gui"  # gui, headless or none
    locale: str = "en_US"
    time_zone: str = "UTC"
    guest_additions: bool = True


@dataclass
class Result:
    name: str
    login: tuple[str, str] | None  # None when you install the OS yourself
    password_generated: bool = False
    notes: list[str] = field(default_factory=list)


# ---- host resources and defaults -------------------------------------------

def host_cpus() -> int:
    return os.cpu_count() or 2


def host_memory_mb() -> int | None:
    try:
        if os.name == "nt":
            class MemoryStatus(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + [
                    (n, ctypes.c_ulonglong) for n in (
                        "ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile",
                        "ullTotalVirtual", "ullAvailVirtual", "ullAvailExtendedVirtual")
                ]
            status = MemoryStatus()
            status.dwLength = ctypes.sizeof(status)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
            return status.ullTotalPhys // 2**20
        if sys.platform == "darwin":
            return int(subprocess.check_output(["sysctl", "-n", "hw.memsize"])) // 2**20
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 2**20
    except Exception:
        return None


def base_defaults(image: Image | None, ostype: str | None = None) -> tuple[int, int, int]:
    """(cpus, memory MB, disk GB) an image wants, before fitting it to this PC."""
    if image:
        return image.cpus, image.memory_mb, image.disk_gb
    if ostype and ostype.startswith("Windows"):
        return 2, 4096, 64
    return 2, 2048, 25


def suggested(image: Image | None, ostype: str | None = None) -> tuple[int, int, int]:
    """Defaults fitted to this PC: at most half its CPUs and half its memory."""
    cpus, memory, disk = base_defaults(image, ostype)
    cpus = max(1, min(cpus, host_cpus() // 2))
    ram = host_memory_mb()
    if ram:
        memory = max(1024, min(memory, ram // 2 // 256 * 256))
    return cpus, memory, disk


def resource_warnings(cpus: int, memory_mb: int) -> list[str]:
    warnings = []
    if cpus > host_cpus():
        warnings.append(f"{cpus} CPUs is more than this PC has ({host_cpus()})")
    ram = host_memory_mb()
    if ram and memory_mb > ram - 2048:
        warnings.append(f"{memory_mb} MB leaves less than 2 GB of this PC's {ram} MB for Windows itself")
    return warnings


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "vm"


def free_name(vbox: VBox, base: str) -> str:
    taken = set(vbox.vms())
    name, n = base, 2
    while name in taken:
        name, n = f"{base}-{n}", n + 1
    return name


# ---- the flow ---------------------------------------------------------------

def spin_up(spec: Spec, vbox: VBox, log: Callable[[str], None] = print,
            progress: Progress = None, cache: Path | None = None) -> Result:
    if spec.start not in START_MODES:
        raise ValueError(f"start must be one of {START_MODES}")
    if not spec.image and not spec.iso:
        raise ValueError("pick an image or an ISO file")
    cache = cache or cache_dir()

    if spec.name and spec.name in vbox.vms():
        raise VBoxError(f"a VM named {spec.name!r} already exists")
    name = spec.name or free_name(vbox, spec.image.key if spec.image else slug(spec.iso.stem))

    if spec.image and spec.image.kind == "prebuilt":
        return _prebuilt(spec, name, vbox, log, progress, cache)
    return _from_iso(spec, name, vbox, log, progress, cache)


def get_image(image: Image, log=print, progress: Progress = None, cache: Path | None = None,
              dry_run: bool = False) -> Path:
    """Download the latest release of a catalog image (or reuse the cached copy)."""
    log(f"Looking up the latest {image.title}")
    release = resolve(image)
    dest = (cache or cache_dir()) / "downloads" / release.filename
    log(f"Latest is {release.version}: {release.filename}")
    if dry_run and not dest.exists():
        log(f"  would download {release.url} to {dest}")
        return dest
    return fetch(release.url, dest, release.sha256, progress, log)


def _fill(spec: Spec, ostype: str | None, log) -> tuple[int, int, int]:
    cpus, memory, disk = suggested(spec.image, ostype)
    cpus, memory, disk = spec.cpus or cpus, spec.memory_mb or memory, spec.disk_gb or disk
    for warning in resource_warnings(cpus, memory):
        log(f"Warning: {warning}")
    return cpus, memory, disk


def _from_iso(spec, name, vbox, log, progress, cache) -> Result:
    if spec.iso:
        iso = Path(spec.iso).expanduser().resolve()
        if not iso.is_file():
            raise FileNotFoundError(f"no ISO at {iso}")
        info = vbox.detect_iso(iso)
        ostype = info.get("OSTypeId") or "Other_64"
        unattended = info.get("IsInstallSupported", "on" if info.get("OSTypeId") else "off") == "on"
        log(f"VirtualBox sees this ISO as: {info.get('OSVersion') or ostype}")
    else:
        iso = get_image(spec.image, log, progress, cache, vbox.dry_run)
        ostype, unattended = spec.image.ostype, True

    cpus, memory, disk = _fill(spec, ostype, log)
    windows = ostype.startswith("Windows")
    log(f"Creating VM {name}: {cpus} CPUs, {memory} MB memory, {disk} GB disk")

    vbox.run("createvm", "--name", name, "--ostype", ostype, "--register")
    try:
        vbox.run(
            "modifyvm", name, "--cpus", str(cpus), "--memory", str(memory), "--vram", "128",
            "--graphicscontroller", "vboxsvga" if windows else "vmsvga", "--ioapic", "on",
            "--nic1", "nat", "--clipboard-mode", "bidirectional", "--drag-and-drop", "bidirectional",
        )
        if windows:
            vbox.run("modifyvm", name, "--firmware", "efi")
            if ostype.startswith("Windows11"):
                vbox.run("modifyvm", name, "--tpm-type", "2.0")
        disk_path = vbox.vm_folder(name) / f"{name}.vdi"
        vbox.run("createmedium", "disk", "--filename", str(disk_path), "--size", str(disk * 1024), "--format", "VDI")
        vbox.run("storagectl", name, "--name", "SATA", "--add", "sata", "--controller", "IntelAhci")
        vbox.run("storageattach", name, "--storagectl", "SATA", "--port", "0", "--device", "0",
                 "--type", "hdd", "--medium", str(disk_path))
        vbox.run("storagectl", name, "--name", "IDE", "--add", "ide", "--controller", "PIIX4")

        if not unattended:
            vbox.run("storageattach", name, "--storagectl", "IDE", "--port", "0", "--device", "0",
                     "--type", "dvddrive", "--medium", str(iso))
            if spec.start != "none":
                vbox.start(name, spec.start)
            return Result(name, None, notes=[
                "VirtualBox can't install this OS by itself: finish its installer in the VM window, "
                "then remove the ISO under Settings > Storage."])

        generated = spec.password is None
        password = spec.password if spec.password is not None else secrets.token_urlsafe(9)
        _unattended(vbox, name, iso, spec, password, log)
    except BaseException:
        if not vbox.dry_run:
            log(f"Something failed; removing the half-made VM {name}")
            try:
                vbox.delete_vm(name)
            except VBoxError:
                pass
        raise

    if generated and not vbox.dry_run:
        vbox.run("modifyvm", name, "--description", f"Created by ez-vm-spinup. Login: {spec.user} / {password}")
    notes = ["The OS installs by itself now; it can take 10-30 minutes and reboots when done."]
    if spec.start == "none":
        notes = ["The install begins the first time you start the VM."]
    return Result(name, (spec.user, password), generated, notes)


def _unattended(vbox: VBox, name: str, iso: Path, spec: Spec, password: str, log) -> None:
    fd, pw_file = tempfile.mkstemp(prefix="ezvm-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(password)
        args = [
            "unattended", "install", name, f"--iso={iso}", f"--user={spec.user}",
            f"--password-file={pw_file}", f"--full-user-name={spec.full_name or spec.user}",
            f"--locale={spec.locale}", f"--time-zone={spec.time_zone}",
        ]
        if spec.guest_additions:
            args.append("--install-additions")
        if spec.start != "none":
            args.append(f"--start-vm={spec.start}")
        log("Setting up the unattended install" + ("" if spec.start == "none" else " and starting the VM"))
        vbox.run(*args)
    finally:
        os.unlink(pw_file)


def read_vbox_identity(vbox_file: Path) -> tuple[str, str]:
    """(uuid, name) of the machine described by a .vbox file."""
    machine = next(e for e in ET.parse(vbox_file).getroot().iter() if e.tag.endswith("Machine"))
    return machine.get("uuid", "").strip("{}"), machine.get("name", "")


def _prebuilt(spec, name, vbox, log, progress, cache) -> Result:
    image = spec.image
    if spec.disk_gb:
        log("Note: a prebuilt image keeps its own disk size; ignoring the disk setting")
    if spec.password is not None:
        log(f"Note: a prebuilt image has a fixed login ({'/'.join(image.login)}); change it inside the VM")
    archive = get_image(image, log, progress, cache, vbox.dry_run)
    cpus, memory, _ = _fill(spec, image.ostype, log)

    if vbox.dry_run and not archive.exists():
        vbox_file, uuid = Path("<unpacked image>") / "image.vbox", "<image uuid>"
    else:
        folder = extract(archive, cache / "unpacked" / archive.stem, log)
        vbox_file = next(folder.rglob("*.vbox"), None)
        if not vbox_file:
            raise VBoxError(f"no .vbox file inside {archive.name}")
        uuid, _ = read_vbox_identity(vbox_file)

    log(f"Creating VM {name} from the image: {cpus} CPUs, {memory} MB memory")
    # Register the unpacked image as a template just long enough to clone it, so it can
    # be cloned again for the next VM.
    already = uuid in vbox.vms().values()
    if not already:
        vbox.run("registervm", str(vbox_file))
    try:
        vbox.run("clonevm", uuid, "--name", name, "--register")
    finally:
        if not already:
            vbox.run("unregistervm", uuid)
    vbox.run("modifyvm", name, "--cpus", str(cpus), "--memory", str(memory),
             "--description", f"Created by ez-vm-spinup. Login: {'/'.join(image.login)}")
    if spec.start != "none":
        vbox.start(name, spec.start)
    return Result(name, image.login, notes=["Change the default password after you log in: run passwd."])
