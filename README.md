# ez-vm-spinup

One command (or a small window) to get a VM running for testing or security work. It downloads the latest official image for your processor type and checks it against the publisher's SHA-256. Then it creates a VirtualBox VM sized to fit your PC, installs the OS by itself where it can, and starts it.

![ezvm up kali: from the command to the Kali desktop (boot sped up)](docs/demo.gif)

## Requirements

- **VirtualBox 7.1 or newer**, from [virtualbox.org](https://www.virtualbox.org/wiki/Downloads). Linux distro repos often ship older versions (Ubuntu 24.04's is 7.0); use Oracle's `.deb` instead.
- **Python 3.9 or newer.** No extra Python packages needed.
- **A Windows, Linux or macOS PC.**
- **Disk space:** Windows needs about 8 GB to download plus up to 64 GB for the VM. Kali needs about 3 GB plus about 20 GB.

## Setup

Windows:

```
winget install Oracle.VirtualBox
git clone https://github.com/ChamberZ1/ez-vm-spinup
cd ez-vm-spinup
pip install -e .
```

Linux (Debian/Ubuntu shown). Install VirtualBox from virtualbox.org first; with Secure Boot on, it asks you to enrol a key at the next reboot.

```
sudo apt install python3-tk libarchive-tools pipx   # the window, unpacking Kali, installing ezvm
git clone https://github.com/ChamberZ1/ez-vm-spinup
cd ez-vm-spinup
pipx install -e . && pipx ensurepath                # or skip this and run: python3 -m ezvm
```

macOS (with [Homebrew](https://brew.sh)). Install VirtualBox from virtualbox.org first; on an Intel Mac, allow Oracle's extension under System Settings > Privacy & Security and restart. Apple Silicon Macs only run ARM VMs (see Images).

```
brew install python python-tk pipx git
git clone https://github.com/ChamberZ1/ez-vm-spinup
cd ez-vm-spinup
pipx install -e . && pipx ensurepath
```

## Use

```
ezvm gui                                # the window
ezvm list                               # images and the defaults for your PC
ezvm up kali                            # download, create, start
ezvm up windows                         # same; Windows then installs itself (15-30 min)
ezvm up <image> --cpus 4 --memory 8192 --name lab   # your own sizes; <image> is kali or windows
ezvm up <image> --headless              # no VM window
ezvm up windows --disk 100 --user lab --ask-password   # disk size and login: Windows and ISOs only
ezvm up --iso D:\isos\other.iso         # your own ISO
ezvm up kali --dry-run                  # show the steps without doing them
ezvm vms                                # your VMs and their names
ezvm destroy <name>                     # delete a VM and all its files (asks first)
```

`ezvm up --help` lists every option, including `--arch`, `--no-start` and `--time-zone`.

Each run checks for the latest release. Downloads are kept in `~/.cache/ez-vm-spinup` and resume if interrupted. Once a newer release is downloaded, older ones are deleted unless a VM still uses them. When offline, it uses the newest release already downloaded.

## Images

| | x86-64 (Intel/AMD) | ARM64 (Apple Silicon, Snapdragon) |
|---|---|---|
| `windows` | Windows 11 Enterprise 90-day evaluation; installs itself | not available |
| `kali` | Kali's ready-made VM; login `kali` / `kali` | Kali's installer; you click through it |

The processor type is detected automatically. You can override it with `--arch` or the Processor menu in the window.

For Windows, the user is `user` unless you set `--user`. If you don't give a password, one is generated, shown once, and saved in the VM's description in VirtualBox.

## Limitations

- **No macOS.** Apple doesn't publish macOS images, its licence only allows macOS VMs on Mac hardware, and VirtualBox can't run macOS guests. On a Mac, use [UTM](https://mac.getutm.app/) instead.
- **Windows is x64, English (US) only, and expires after 90 days.** For Windows on ARM, use your own ISO with `--iso`. Microsoft changes the download link with each yearly release. A monthly GitHub check opens an issue when that happens, and updating [`links.json`](links.json) fixes it for everyone without reinstalling.
- **VMs only run on a PC with the same processor type.** You can choose another type, but VirtualBox won't start that VM on this PC.
- **ARM VMs need you to click through the installer.** Kali for ARM and any ISO on ARM.
- **Tested on** Windows 11 and Kali Linux hosts with VirtualBox 7.2, x86-64 only. Not yet tried on a Mac, and ARM VMs haven't been started yet, only created.
- **Hyper-V, WSL2 or Memory Integrity on Windows makes VirtualBox slower** (a turtle icon in the VM window). A VM can also freeze on a black screen when it restarts itself, for example during Windows Setup. Close its window, choose *Power off*, then start it again in VirtualBox; Setup carries on.
