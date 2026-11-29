# ez-vm-spinup

Automates spinning up VMs for testing and security work: it downloads an OS image, checks it, creates a VirtualBox VM with sensible settings, installs the OS unattended, and starts it. Use one command or a small window.

```
ezvm up ubuntu-desktop
```

That looks up the latest Ubuntu 24.04 release and downloads it, verifying it against the published SHA-256. It creates a VM sized to fit your PC, installs Ubuntu with a user account and VirtualBox Guest Additions without you clicking through the installer, then opens the VM window.

## Why VirtualBox

- **VirtualBox** is free, runs on Windows (including Home), macOS and Linux, and has a built-in *unattended install* mode, so an ISO becomes a finished OS with no clicking.
- **Docker** runs containers, not VMs: no Windows guests, no desktop, and on Windows it needs its own VM (WSL2) anyway.
- **Vagrant** still needs VirtualBox (or another hypervisor) underneath it, and its images are mostly headless servers.
- **Hyper-V** isn't available on Windows Home.

So the only requirement is VirtualBox and Python 3.9+. No Python packages are needed.

## Install

1. Install VirtualBox from https://www.virtualbox.org/wiki/Downloads. On Windows, `ezvm install-virtualbox` does this through winget.
2. Install ez-vm-spinup from this folder:

   ```
   pip install -e .
   ```

   This gives you the `ezvm` command and an `ezvm-gui` launcher. Without installing, `python -m ezvm` works from this folder.

## Use it

```
ezvm list                          # images, with the defaults that fit your PC
ezvm up ubuntu-desktop             # download, create, install, start
ezvm up kali --headless            # prebuilt Kali VM, started in the background
ezvm up debian --cpus 4 --memory 8192 --disk 60 --name lab-debian
ezvm up ubuntu-server --user charles --ask-password --time-zone America/New_York
ezvm up --iso D:\isos\Win11.iso    # your own ISO, Windows included
ezvm up ubuntu-desktop --dry-run   # show the VirtualBox commands without running them
ezvm download kali                 # only download and verify
ezvm vms                           # list your VMs
ezvm destroy lab-debian            # power off and delete a VM and its disks (asks first)
ezvm gui                           # the window version (or run ezvm-gui)
```

Run `ezvm up --help` for every option.

### Images

| Name | What | Login |
|---|---|---|
| `ubuntu-desktop` | Ubuntu 24.04 LTS Desktop, installed unattended | the user you choose |
| `ubuntu-server` | Ubuntu 24.04 LTS Server, installed unattended | the user you choose |
| `debian` | Debian stable netinst, installed unattended | the user you choose |
| `kali` | Kali Linux's official prebuilt VirtualBox VM, no install step | `kali` / `kali` |
| `--iso FILE` | Any ISO. VirtualBox detects the OS; if it can't install it unattended, the VM boots the installer for you to finish | the user you choose |

Each run looks up the latest release on the official mirror, so the catalog doesn't go stale with point releases. New images go in [ezvm/catalog.py](ezvm/catalog.py).

### Defaults

- **CPUs and memory:** what the image wants, capped at half of your PC's CPUs and memory. Warnings appear if you ask for more than is sensible.
- **Disk:** 30 GB for Ubuntu Desktop, 20 GB for the servers, 64 GB for Windows ISOs. Disks grow as used; they don't take the full size up front.
- **Network:** NAT (the VM reaches the internet; nothing reaches the VM). Shared clipboard and drag-and-drop are on.
- **User:** `user`. If you don't give a password, one is generated, printed once, and saved in the VM's description in VirtualBox so you can find it later. Give `--password` or `--ask-password` if you don't want it stored.

## Where things go

- **Downloads:** `%LOCALAPPDATA%\ez-vm-spinup\downloads` on Windows, `~/.cache/ez-vm-spinup` elsewhere. Change it with `--cache-dir`. They're reused for later VMs, and an interrupted download resumes.
- **VMs:** VirtualBox's usual VM folder, so they appear in the VirtualBox window like any other VM.

## Notes

- An unattended install takes about 10-30 minutes after the VM starts. Let it reboot on its own.
- On Windows, if Hyper-V, WSL2 or Memory Integrity (Core Isolation) is on, VirtualBox runs in a slower compatibility mode (a green turtle icon in the VM window). It still works.
- Downloads are checked against the checksums the distros publish over HTTPS. GPG signatures aren't checked yet.

## Development

```
python -m unittest discover tests
```

The tests run offline and never touch VirtualBox.
