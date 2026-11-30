"""The spin-up flow: get the image, create and configure the VM, start it."""
from __future__ import annotations

import ctypes
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .catalog import ARCHES, Image, Source, host_arch, resolve, version_key
from .download import DownloadError, Progress, cache_dir, extract, fetch
from .vbox import VBox, VBoxError

START_MODES = ("gui", "headless", "none")


@dataclass
class Spec:
    """What to build. None means "pick a sensible default"."""
    image: Image | None = None  # a catalog image, or None with iso set
    iso: Path | None = None  # your own ISO file
    arch: str | None = None  # "x64" or "arm64"; None: this PC's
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


def suggested(image: Image | None, ostype: str | None = None) -> tuple[int, int, int]:
    """(cpus, memory MB, disk GB) fitted to this PC: at most half its CPUs and half its memory,
    but never below what the OS needs to install."""
    if image:
        cpus, memory, disk, floor = image.cpus, image.memory_mb, image.disk_gb, image.min_memory_mb
    elif ostype and ostype.startswith("Windows"):
        cpus, memory, disk, floor = 2, 4096, 64, 4096
    else:
        cpus, memory, disk, floor = 2, 2048, 25, 1024
    cpus = max(1, min(cpus, host_cpus() // 2))
    ram = host_memory_mb()
    if ram:
        memory = max(floor, min(memory, ram // 2 // 256 * 256))
    return cpus, memory, disk


def resource_warnings(cpus: int, memory_mb: int) -> list[str]:
    warnings = []
    if cpus > host_cpus():
        warnings.append(f"{cpus} CPUs is more than this PC has ({host_cpus()})")
    ram = host_memory_mb()
    if ram and memory_mb > ram - 2048:
        warnings.append(f"{memory_mb} MB leaves less than 2 GB of this PC's {ram} MB for itself")
    return warnings


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "vm"


def free_name(vbox: VBox, base: str) -> str:
    """base, or base-2, base-3... : not a registered VM, and no folder left over from a deleted one."""
    taken = set(vbox.vms())
    folder = None if vbox.dry_run else vbox.machine_folder()
    name, n = base, 2
    while name in taken or (folder and (folder / name).exists()):
        name, n = f"{base}-{n}", n + 1
    return name


# ---- the flow ---------------------------------------------------------------

def spin_up(spec: Spec, vbox: VBox, log: Callable[[str], None] = print,
            progress: Progress = None, cache: Path | None = None) -> Result:
    if spec.start not in START_MODES:
        raise ValueError(f"start must be one of {START_MODES}")
    if not spec.image and not spec.iso:
        raise ValueError("pick an image or an ISO file")
    arch = spec.arch or host_arch()
    if arch not in ARCHES:
        raise ValueError(f"processor type must be one of {', '.join(ARCHES)}")
    source = spec.image.source(arch) if spec.image else None  # LookupError if there's none
    if arch != host_arch():
        log(f"Warning: this PC is {ARCHES[host_arch()]}; VirtualBox can't run {ARCHES[arch]} VMs on it")
    cache = cache or cache_dir()

    if spec.name and spec.name in vbox.vms():
        raise VBoxError(f"a VM named {spec.name!r} already exists")
    folder = None if vbox.dry_run else vbox.machine_folder()
    if spec.name and folder and (folder / spec.name).exists():
        raise VBoxError(f"the folder {folder / spec.name} is left over from a deleted VM; "
                        "delete it or pick another name")
    name = spec.name or free_name(vbox, spec.image.key if spec.image else slug(spec.iso.stem))

    if source and source.kind == "prebuilt":
        return _prebuilt(spec, source, name, vbox, log, progress, cache)
    return _from_iso(spec, source, arch, name, vbox, log, progress, cache)


def get_image(source: Source, log=print, progress: Progress = None, cache: Path | None = None,
              dry_run: bool = False, vbox: VBox | None = None) -> Path:
    """Download the latest release of a catalog image (or reuse the cached copy).

    Offline, falls back to the newest copy already downloaded. Once the latest release is in,
    older downloads of the same image are deleted, unless VirtualBox still uses them (vbox)."""
    cache = cache or cache_dir()
    downloads = cache / "downloads"
    log("Looking up the latest release")
    try:
        release = resolve(source)
    except (OSError, LookupError) as e:
        reason = getattr(e, "reason", None) or e
        cached = cached_downloads(source, downloads)
        if not cached:
            raise DownloadError(f"couldn't look up the latest release ({reason}), "
                                "and there's no earlier download to use instead") from e
        log(f"Couldn't check for a newer release ({reason}); using the one already downloaded: {cached[0].name}")
        return cached[0]
    dest = downloads / release.filename
    log(f"Latest: {release.filename}")
    if dry_run and not dest.exists():
        log(f"  would download {release.url} to {dest}"
            + ("" if release.sha256 else " (no published checksum found to verify it)"))
    else:
        dest = fetch(release.url, dest, release.sha256, progress, log)
    remove_old_downloads(source, cache, dest, log, vbox, dry_run)
    return dest


def _matches(source: Source, filename: str) -> re.Match | None:
    return re.fullmatch(source.pattern, filename) if source.pattern else None


def cached_downloads(source: Source, downloads: Path) -> list[Path]:
    """Complete, checked downloads of this image in the cache, newest first."""
    found = []
    for marker in downloads.glob("*.ok"):
        path = marker.with_name(marker.name[:-3])
        if (m := _matches(source, path.name)) and path.is_file():
            found.append((version_key(m.group("ver")), path))
    return [path for _, path in sorted(found, reverse=True)]


def _same(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def remove_old_downloads(source: Source, cache: Path, keep: Path, log=print, vbox: VBox | None = None,
                         dry_run: bool = False) -> None:
    """Delete other releases of this image (with partial downloads and unpacked copies), keeping `keep`."""
    downloads = cache / "downloads"
    names = {re.sub(r"\.(ok|part)$", "", p.name) for p in downloads.glob("*")} if downloads.is_dir() else set()
    old = sorted(n for n in names if n != keep.name and _matches(source, n))
    if not old:
        return
    try:
        in_use = vbox.media_paths() if vbox and vbox.exe else []
    except VBoxError:
        in_use = []
    for name in old:
        file, unpacked = downloads / name, cache / "unpacked" / Path(name).stem
        used = [p for p in in_use if _same(p, file) or any(_same(parent, unpacked) for parent in p.parents)]
        if used:
            log(f"Keeping the older {name}: VirtualBox still uses it ({used[0]})")
            continue
        if dry_run:
            log(f"  would delete the older {name}")
            continue
        try:
            for p in (file, file.with_name(name + ".ok"), file.with_name(name + ".part")):
                p.unlink(missing_ok=True)
            if unpacked.is_dir():
                shutil.rmtree(unpacked)
            log(f"Deleted the older {name}")
        except OSError as e:
            log(f"Couldn't delete the older {name} ({e}); delete it from {downloads} yourself")


def _fill(spec: Spec, ostype: str | None, log) -> tuple[int, int, int]:
    cpus, memory, disk = suggested(spec.image, ostype)
    cpus, memory, disk = spec.cpus or cpus, spec.memory_mb or memory, spec.disk_gb or disk
    for warning in resource_warnings(cpus, memory):
        log(f"Warning: {warning}")
    return cpus, memory, disk


def _from_iso(spec, source, arch, name, vbox, log, progress, cache) -> Result:
    if spec.iso:
        iso = Path(spec.iso).expanduser().resolve()
        if not iso.is_file():
            raise FileNotFoundError(f"no ISO at {iso}")
        info = vbox.detect_iso(iso)
        ostype = info.get("OSTypeId") or ("Other_arm64" if arch == "arm64" else "Other_64")
        unattended = info.get("IsInstallSupported", "on" if info.get("OSTypeId") else "off") == "on"
        log(f"VirtualBox sees this ISO as: {info.get('OSVersion') or ostype}")
    else:
        iso = get_image(source, log, progress, cache, vbox.dry_run, vbox)
        ostype, unattended = source.ostype, source.unattended
    if arch == "arm64":
        unattended = False  # ARM VMs get a different VirtualBox layout; keep to the plain installer

    cpus, memory, disk = _fill(spec, ostype, log)
    log(f"Creating VM {name}: {plural(cpus, 'CPU')}, {memory} MB memory, {disk} GB disk")
    try:
        if arch == "arm64":
            _create_arm(vbox, name, ostype, cpus, memory, disk, iso)
        else:
            _create_x64(vbox, name, ostype, cpus, memory, disk, iso if not unattended else None)
        if not unattended:
            if spec.start != "none":
                vbox.start(name, spec.start)
            return Result(name, None, notes=[
                "Click through the OS installer in the VM window and create your account there. "
                "Afterwards, remove the ISO under Settings > Storage."])
        generated = spec.password is None
        password = spec.password if spec.password is not None else secrets.token_urlsafe(9)
        if generated:  # before the install starts the VM: a running VM's settings are locked
            vbox.run("modifyvm", name, "--description", f"Created by ez-vm-spinup. Login: {spec.user} / {password}")
        _unattended(vbox, name, iso, spec, password, log)
    except BaseException:
        if not vbox.dry_run:
            log(f"Something failed; removing the half-made VM {name}")
            try:
                vbox.delete_vm(name)
            except VBoxError:
                pass
        raise

    notes =["The OS installs by itself now; it can take 10-40 minutes and reboots along the way."]
    if spec.start == "none":
        notes = ["The install begins the first time you start the VM."]
    return Result(name, (spec.user, password), generated, notes)


def _create_x64(vbox: VBox, name, ostype, cpus, memory, disk, iso: Path | None) -> None:
    """An x86-64 VM with a SATA disk and an IDE DVD drive (iso: insert it, for a manual install)."""
    windows = ostype.startswith("Windows")
    vbox.run("createvm", "--name", name, "--ostype", ostype, "--register")
    vbox.run(
        "modifyvm", name, "--cpus", str(cpus), "--memory", str(memory), "--vram", "128",
        "--graphicscontroller", "vboxsvga" if windows else "vmsvga", "--ioapic", "on",
        "--nic1", "nat", "--clipboard-mode", "bidirectional", "--drag-and-drop", "bidirectional",
    )
    if windows:  # Windows 11 setup checks for UEFI and TPM 2.0
        vbox.run("modifyvm", name, "--firmware", "efi")
        if ostype.startswith("Windows11"):
            vbox.run("modifyvm", name, "--tpm-type", "2.0")
    disk_path = vbox.vm_folder(name) / f"{name}.vdi"
    vbox.run("createmedium", "disk", "--filename", str(disk_path), "--size", str(disk * 1024), "--format", "VDI")
    vbox.run("storagectl", name, "--name", "SATA", "--add", "sata", "--controller", "IntelAhci")
    vbox.run("storageattach", name, "--storagectl", "SATA", "--port", "0", "--device", "0",
             "--type", "hdd", "--medium", str(disk_path))
    vbox.run("storagectl", name, "--name", "IDE", "--add", "ide", "--controller", "PIIX4")
    if iso:
        vbox.run("storageattach", name, "--storagectl", "IDE", "--port", "0", "--device", "0",
                 "--type", "dvddrive", "--medium", str(iso))


def _create_arm(vbox: VBox, name, ostype, cpus, memory, disk, iso: Path) -> None:
    """An ARM VM: VirtualBox's own ARM defaults (EFI, USB keyboard and tablet, a VirtIO SCSI
    controller), plus a disk and the ISO in a DVD drive on that controller."""
    vbox.run("createvm", "--name", name, "--ostype", ostype, "--platform-architecture=arm",
             "--default", "--register")
    vbox.run("modifyvm", name, "--cpus", str(cpus), "--memory", str(memory), "--nic1", "nat",
             "--clipboard-mode", "bidirectional", "--drag-and-drop", "bidirectional")
    existing = vbox.controllers(name)
    controller = existing[0] if existing else "VirtioSCSI"
    if not existing:
        vbox.run("storagectl", name, "--name", controller, "--add", "virtio", "--controller", "VirtIO")
    disk_path = vbox.vm_folder(name) / f"{name}.vdi"
    vbox.run("createmedium", "disk", "--filename", str(disk_path), "--size", str(disk * 1024), "--format", "VDI")
    vbox.run("storageattach", name, "--storagectl", controller, "--port", "0", "--device", "0",
             "--type", "hdd", "--medium", str(disk_path))
    vbox.run("storageattach", name, "--storagectl", controller, "--port", "1", "--device", "0",
             "--type", "dvddrive", "--medium", str(iso))


def _unattended(vbox: VBox, name: str, iso: Path, spec: Spec, password: str, log) -> None:
    tmp = cache_dir() / "tmp"  # not %TEMP%, which sits under AppData (see cache_dir)
    tmp.mkdir(parents=True, exist_ok=True)
    fd, pw_file = tempfile.mkstemp(prefix="ezvm-", dir=tmp)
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


def _prebuilt(spec, source, name, vbox, log, progress, cache) -> Result:
    if spec.disk_gb:
        log("Note: a prebuilt image keeps its own disk size; ignoring the disk setting")
    if spec.password is not None:
        log(f"Note: a prebuilt image has a fixed login ({'/'.join(source.login)}); change it inside the VM")
    archive = get_image(source, log, progress, cache, vbox.dry_run, vbox)
    cpus, memory, _ = _fill(spec, source.ostype, log)

    if vbox.dry_run and not archive.exists():
        vbox_file, uuid = Path("<unpacked image>") / "image.vbox", "<image uuid>"
    else:
        folder = extract(archive, cache / "unpacked" / archive.stem, log)
        vbox_file = next(folder.rglob("*.vbox"), None)
        if not vbox_file:
            raise VBoxError(f"no .vbox file inside {archive.name}")
        uuid, _ = read_vbox_identity(vbox_file)

    log(f"Creating VM {name} from the image: {plural(cpus, 'CPU')}, {memory} MB memory")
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
             "--description", f"Created by ez-vm-spinup. Login: {'/'.join(source.login)}")
    if spec.start != "none":
        vbox.start(name, spec.start)
    return Result(name, source.login, notes=["Change the default password after you log in: run passwd."])
