"""The images ez-vm-spinup knows how to fetch, and how to find their latest release."""
from __future__ import annotations

import re
import urllib.request
from dataclasses import dataclass

USER_AGENT = "ez-vm-spinup (+https://github.com/ChamberZ1/ez-vm-spinup)"


@dataclass(frozen=True)
class Image:
    key: str
    title: str
    kind: str  # "iso": installed from an ISO, unattended. "prebuilt": a ready-made VirtualBox VM.
    base_url: str  # folder that holds the files and their checksum list
    pattern: str  # regex for the file name; the "ver" group is the version
    ostype: str  # VirtualBox guest OS type
    cpus: int = 2
    memory_mb: int = 2048
    disk_gb: int = 20
    sums_file: str = "SHA256SUMS"
    login: tuple[str, str] | None = None  # fixed login of a prebuilt image
    notes: str = ""


CATALOG: dict[str, Image] = {
    image.key: image
    for image in (
        Image(
            "ubuntu-desktop", "Ubuntu 24.04 LTS Desktop", "iso",
            "https://releases.ubuntu.com/24.04/",
            r"ubuntu-(?P<ver>24\.04(?:\.\d+)*)-desktop-amd64\.iso",
            "Ubuntu_64", memory_mb=4096, disk_gb=30,
            notes="about 6 GB to download",
        ),
        Image(
            "ubuntu-server", "Ubuntu 24.04 LTS Server", "iso",
            "https://releases.ubuntu.com/24.04/",
            r"ubuntu-(?P<ver>24\.04(?:\.\d+)*)-live-server-amd64\.iso",
            "Ubuntu_64", memory_mb=2048, disk_gb=20,
            notes="about 3 GB to download, no desktop",
        ),
        Image(
            "debian", "Debian stable (netinst)", "iso",
            "https://cdimage.debian.org/debian-cd/current/amd64/iso-cd/",
            r"debian-(?P<ver>\d+\.\d+\.\d+)-amd64-netinst\.iso",
            "Debian_64", memory_mb=2048, disk_gb=20,
            notes="under 1 GB to download; the rest comes from the internet during install",
        ),
        Image(
            "kali", "Kali Linux (prebuilt VirtualBox VM)", "prebuilt",
            "https://cdimage.kali.org/current/",
            r"kali-linux-(?P<ver>\d{4}\.\d+[a-z]?)-virtualbox-amd64\.7z",
            "Debian_64", memory_mb=4096, disk_gb=0, login=("kali", "kali"),
            notes="about 3 GB to download; ready to use, no install step",
        ),
    )
}


@dataclass(frozen=True)
class Release:
    image: Image
    version: str
    filename: str
    url: str
    sha256: str


def fetch_text(url: str, timeout: float = 30) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def parse_sums(text: str) -> dict[str, str]:
    """Parse a SHA256SUMS file ("<hash> *name" or "<hash>  name") into {name: hash}."""
    sums = {}
    for line in text.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            sums[parts[1].lstrip("*").strip()] = parts[0].lower()
    return sums


def _version_key(version: str) -> list[tuple[int, int | str]]:
    return [(0, int(p)) if p.isdigit() else (1, p) for p in re.findall(r"\d+|[a-z]+", version)]


def pick_latest(sums: dict[str, str], pattern: str) -> tuple[str, str, str]:
    """Return (version, filename, sha256) of the newest file matching pattern."""
    matches = []
    for name, sha in sums.items():
        m = re.fullmatch(pattern, name)
        if m:
            matches.append((_version_key(m.group("ver")), m.group("ver"), name, sha))
    if not matches:
        raise LookupError(f"no file matching {pattern!r} in the checksum list")
    _, version, name, sha = max(matches)
    return version, name, sha


def resolve(image: Image) -> Release:
    """Look up the newest release of an image and its published checksum."""
    sums = parse_sums(fetch_text(image.base_url + image.sums_file))
    version, filename, sha = pick_latest(sums, image.pattern)
    return Release(image, version, filename, image.base_url + filename, sha)
