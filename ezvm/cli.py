"""Command line: ezvm list | up | download | vms | destroy | gui | install-virtualbox"""
from __future__ import annotations

import argparse
import getpass
import os
import subprocess
import sys
import time
from pathlib import Path

from . import __version__
from .catalog import ARCHES, CATALOG, host_arch
from .core import Spec, get_image, host_cpus, host_memory_mb, plural, spin_up, suggested
from .download import DownloadError, cache_dir
from .vbox import INSTALL_URL, WINGET_ID, VBox, VBoxError, find_vboxmanage


def _size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return str(n)


class ConsoleProgress:
    """One self-updating progress line on stderr."""

    def __init__(self):
        self.label, self.shown, self.start, self.start_done = None, 0.0, 0.0, 0

    def __call__(self, label: str, done: int, total: int) -> None:
        now = time.monotonic()
        if label != self.label:
            self.label, self.start, self.start_done = label, now, done
        finished = total and done >= total
        if now - self.shown < 0.25 and not finished:
            return
        self.shown = now
        speed = (done - self.start_done) / max(now - self.start, 1e-6)
        text = f"{label}: {_size(done)}"
        if total:
            text = f"{label}: {done * 100 / total:5.1f}%  {_size(done)} / {_size(total)}"
        sys.stderr.write(f"\r{text}  {_size(speed)}/s   ")
        if finished:
            sys.stderr.write("\n")
        sys.stderr.flush()


def cmd_list(args) -> int:
    cpus, ram, arch = host_cpus(), host_memory_mb(), host_arch()
    print(f"This PC: {ARCHES[arch]}, {plural(cpus, 'CPU')}, {f'{ram} MB' if ram else 'unknown'} memory\n")
    for image in CATALOG.values():
        c, m, d = suggested(image)
        print(f"  {image.key:<10}{image.title}  (defaults here: {plural(c, 'CPU')}, {m} MB, {d} GB disk)")
        for a, label in ARCHES.items():
            if a in image.sources:
                src = image.sources[a]
                login = f"; login {'/'.join(src.login)}" if src.login else ""
                print(f"  {'':<10}  {label}: {src.notes}{login}")
            else:
                print(f"  {'':<10}  {label}: not available")
    print(f"\nOr bring your own ISO: ezvm up --iso {Path('isos', 'file.iso')}")
    return 0


def _spec(args) -> Spec:
    password = args.password
    if args.ask_password:
        password = getpass.getpass("Password for the VM user: ")
        if getpass.getpass("Again: ") != password:
            raise SystemExit("Passwords don't match")
    return Spec(
        image=CATALOG[args.image] if args.image else None,
        iso=Path(args.iso) if args.iso else None, arch=args.arch,
        name=args.name, cpus=args.cpus, memory_mb=args.memory, disk_gb=args.disk,
        user=args.user, password=password, full_name=args.full_name,
        start="none" if args.no_start else "headless" if args.headless else "gui",
        locale=args.locale, time_zone=args.time_zone, guest_additions=not args.no_guest_additions,
    )


def cmd_up(args) -> int:
    if bool(args.image) == bool(args.iso):
        raise SystemExit("Give either an image name (see `ezvm list`) or --iso PATH")
    spec = _spec(args)
    vbox = VBox(dry_run=args.dry_run)
    if args.dry_run:
        print("Dry run: nothing is downloaded or created; VirtualBox commands are shown instead.")
    result = spin_up(spec, vbox, progress=ConsoleProgress(), cache=args.cache_dir)
    if args.dry_run:
        return 0
    print(f"\nVM {result.name} is {'created' if spec.start == 'none' else 'starting'}.")
    if result.login:
        user, password = result.login
        print(f"  Login: {user} / {password}")
        if result.password_generated:
            print("  (Password was generated; it's also saved in the VM's description in VirtualBox.)")
    for note in result.notes:
        print(f"  {note}")
    return 0


def cmd_download(args) -> int:
    source = CATALOG[args.image].source(args.arch or host_arch())
    vbox = VBox() if find_vboxmanage() else None  # so cleanup keeps files VirtualBox still uses
    print(get_image(source, progress=ConsoleProgress(), cache=args.cache_dir, vbox=vbox))
    return 0


def cmd_vms(args) -> int:
    vbox = VBox()
    running = vbox.running_vms()
    vms = vbox.vms()
    if not vms:
        print("No VMs yet.")
    for name in vms:
        print(f"  {name}{'  (running)' if name in running else ''}")
    return 0


def cmd_destroy(args) -> int:
    vbox = VBox()
    if args.name not in vbox.vms():
        raise SystemExit(f"No VM named {args.name!r}")
    if not args.yes:
        answer = input(f"Delete VM {args.name!r} and its disks? This can't be undone. [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            print("Kept it.")
            return 1
    leftover = vbox.delete_vm(args.name)
    print(f"Deleted {args.name}")
    if leftover:
        print(f"Some files couldn't be deleted, probably because a VirtualBox process is stuck: {leftover}")
        print("  Delete that folder after restarting your PC; ezvm won't reuse it for new VMs meanwhile.")
    return 0


def cmd_install_virtualbox(args) -> int:
    if found := find_vboxmanage():
        print(f"VirtualBox is already installed: {found}")
        return 0
    if os.name != "nt":
        print(f"Install VirtualBox from {INSTALL_URL} or your package manager.")
        return 1
    print(f"Installing VirtualBox with winget (Windows will ask for permission)...")
    return subprocess.call(["winget", "install", "--id", WINGET_ID, "--exact"])


def cmd_gui(args) -> int:
    from .gui import main as gui_main
    gui_main()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ezvm", description="Download, set up and start a VirtualBox VM in one step.")
    p.add_argument("--version", action="version", version=f"ez-vm-spinup {__version__}")
    sub = p.add_subparsers(dest="command", metavar="command")

    sub.add_parser("list", help="show the images ezvm can fetch").set_defaults(func=cmd_list)

    up = sub.add_parser("up", help="get an image, create the VM and start it")
    up.add_argument("image", nargs="?", choices=list(CATALOG), metavar="IMAGE", help="image name from `ezvm list`")
    up.add_argument("--iso", help="use your own ISO file instead of a listed image")
    up.add_argument("--arch", choices=list(ARCHES), help="processor type (default: this PC's)")
    up.add_argument("--name", help="VM name (default: the image name, numbered if taken)")
    up.add_argument("--cpus", type=int, help="number of CPUs (default: fitted to this PC)")
    up.add_argument("--memory", type=int, metavar="MB", help="memory in MB (default: fitted to this PC)")
    up.add_argument("--disk", type=int, metavar="GB", help="disk size in GB")
    up.add_argument("--user", default="user", help="username to create (default: user)")
    up.add_argument("--password", help="password for that user (default: a generated one)")
    up.add_argument("--ask-password", action="store_true", help="type the password at a prompt")
    up.add_argument("--full-name", help="the user's full name")
    up.add_argument("--headless", action="store_true", help="start without a window")
    up.add_argument("--no-start", action="store_true", help="create the VM but don't start it")
    up.add_argument("--locale", default="en_US", help="guest locale (default: en_US)")
    up.add_argument("--time-zone", default="UTC", help="guest time zone, e.g. America/New_York (default: UTC)")
    up.add_argument("--no-guest-additions", action="store_true", help="skip VirtualBox Guest Additions")
    up.add_argument("--dry-run", action="store_true", help="show what would happen without doing it")
    up.add_argument("--cache-dir", type=Path, help=f"where downloads are kept (default: {cache_dir()})")
    up.set_defaults(func=cmd_up)

    dl = sub.add_parser("download", help="only download (and verify) an image")
    dl.add_argument("image", choices=list(CATALOG), metavar="IMAGE")
    dl.add_argument("--arch", choices=list(ARCHES), help="processor type (default: this PC's)")
    dl.add_argument("--cache-dir", type=Path)
    dl.set_defaults(func=cmd_download)

    sub.add_parser("vms", help="list your VirtualBox VMs").set_defaults(func=cmd_vms)

    rm = sub.add_parser("destroy", help="power off and delete a VM and its disks")
    rm.add_argument("name")
    rm.add_argument("-y", "--yes", action="store_true", help="don't ask first")
    rm.set_defaults(func=cmd_destroy)

    sub.add_parser("gui", help="open the window version").set_defaults(func=cmd_gui)
    sub.add_parser("install-virtualbox", help="install VirtualBox (Windows, via winget)").set_defaults(
        func=cmd_install_virtualbox)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    try:
        return args.func(args)
    except (VBoxError, DownloadError, FileNotFoundError, LookupError, ValueError) as e:
        print(f"\nError: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped. A partial download resumes next time.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
