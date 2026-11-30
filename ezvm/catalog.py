"""The images ez-vm-spinup knows how to fetch, per processor type, and how to find their latest release."""
from __future__ import annotations

import ctypes
import functools
import json
import os
import platform
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, replace

USER_AGENT = "ez-vm-spinup (+https://github.com/ChamberZ1/ez-vm-spinup)"
# Download links that change over time (Microsoft's, yearly) are read from this file on the main branch,
# so fixing one there reaches everyone without reinstalling. The links below are the fallback.
LINKS_URL = "https://raw.githubusercontent.com/ChamberZ1/ez-vm-spinup/main/links.json"
MICROSOFT_LINK = "https://go.microsoft.com/fwlink/"

ARCHES = {"x64": "x86-64 (Intel/AMD)", "arm64": "ARM64 (Apple Silicon, Snapdragon)"}


def host_arch() -> str:
    """The processor type of this PC: "x64" or "arm64"."""
    if os.name == "nt":
        try:  # x64 Python on an ARM PC reports AMD64, so ask Windows for the real chip
            from ctypes import wintypes
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            k32.IsWow64Process2.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.USHORT),
                                            ctypes.POINTER(wintypes.USHORT)]
            process, native = wintypes.USHORT(), wintypes.USHORT()
            if k32.IsWow64Process2(k32.GetCurrentProcess(), ctypes.byref(process), ctypes.byref(native)):
                return "arm64" if native.value == 0xAA64 else "x64"
        except (AttributeError, OSError):
            pass
    if sys.platform == "darwin":
        try:  # Python running under Rosetta on Apple Silicon reports x86_64
            if subprocess.check_output(["sysctl", "-n", "sysctl.proc_translated"], text=True).strip() == "1":
                return "arm64"
        except (OSError, subprocess.CalledProcessError):
            pass
    return "arm64" if platform.machine().lower() in ("arm64", "aarch64", "armv8l") else "x64"


@dataclass(frozen=True)
class Source:
    """One downloadable image for one processor type."""
    kind: str  # "iso": install from an ISO. "prebuilt": a ready-made VirtualBox VM (.7z)
    ostype: str  # VirtualBox guest OS type
    notes: str = ""
    unattended: bool = True  # VirtualBox can run the installer by itself
    login: tuple[str, str] | None = None  # fixed login of a prebuilt image
    # Found through a published checksum list...
    # Regex for the file name; the "ver" group is the version. Also how older downloads in the cache
    # are recognised (for cleanup, and for working offline).
    pattern: str = ""
    base_url: str = ""
    sums_file: str = "SHA256SUMS"
    # ...or a fixed download link, plus the page where its SHA-256 is published
    link: str = ""
    hash_page: str = ""
    hash_pattern: str = ""
    links_key: str = ""  # entry in links.json that can replace link, hash_page and hash_pattern


@dataclass(frozen=True)
class Image:
    key: str
    title: str
    cpus: int
    memory_mb: int
    disk_gb: int
    min_memory_mb: int = 1024
    sources: dict[str, Source] = field(default_factory=dict)  # by processor type
    missing: dict[str, str] = field(default_factory=dict)  # processor type -> why there's no image

    def source(self, arch: str) -> Source:
        if arch in self.sources:
            return self.sources[arch]
        raise LookupError(self.missing.get(arch, f"{self.title} has no {ARCHES.get(arch, arch)} version"))


CATALOG: dict[str, Image] = {
    image.key: image
    for image in (
        Image(
            "windows", "Windows 11 Enterprise (90-day evaluation)", cpus=2, memory_mb=4096, disk_gb=64,
            min_memory_mb=4096,
            sources={"x64": Source(
                "iso", "Windows11_64", notes="about 8 GB; free for 90 days, then it asks for a licence",
                link="https://go.microsoft.com/fwlink/?LinkId=2382600&clcid=0x409&culture=en-us&country=us",
                hash_page="https://go.microsoft.com/fwlink/?LinkId=2382606",
                hash_pattern=r"EN-US DVD9 \(SHA256\)[\s\S]{0,300}?([0-9A-Fa-f]{64})",
                links_key="windows-x64",
                pattern=r"(?P<ver>\d+\.\d+)\.[\w.-]*_CLIENTENTERPRISEEVAL_OEMRET_x64FRE_en-us\.iso",
            )},
            missing={"arm64": "Microsoft has no free Windows 11 ARM image to download. "
                              "Get an ARM ISO yourself and use it as your own ISO (--iso FILE)."},
        ),
        Image(
            "kali", "Kali Linux", cpus=2, memory_mb=4096, disk_gb=40,
            sources={
                "x64": Source(
                    "prebuilt", "Debian_64", login=("kali", "kali"),
                    notes="about 3 GB; Kali's ready-made VirtualBox VM, no install step",
                    base_url="https://cdimage.kali.org/current/",
                    pattern=r"kali-linux-(?P<ver>\d{4}\.\d+[a-z]?)-virtualbox-amd64\.7z",
                ),
                "arm64": Source(
                    "iso", "Debian_arm64", unattended=False,
                    notes="about 4 GB; Kali's installer, which you click through yourself",
                    base_url="https://cdimage.kali.org/current/",
                    pattern=r"kali-linux-(?P<ver>\d{4}\.\d+[a-z]?)-installer-arm64\.iso",
                ),
            },
        ),
    )
}


@dataclass(frozen=True)
class Release:
    source: Source
    version: str
    filename: str
    url: str
    sha256: str | None  # None: the publisher's checksum couldn't be found


def _open(url: str, timeout: float = 30):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=timeout)


def fetch_text(url: str, timeout: float = 30) -> str:
    with _open(url, timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def final_url(url: str) -> str:
    """Where a redirecting download link ends up (without downloading the file)."""
    with _open(url) as response:
        return response.url


def parse_sums(text: str) -> dict[str, str]:
    """Parse a SHA256SUMS file ("<hash> *name" or "<hash>  name") into {name: hash}."""
    sums = {}
    for line in text.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            sums[parts[1].lstrip("*").strip()] = parts[0].lower()
    return sums


def version_key(version: str) -> list[tuple[int, int | str]]:
    return [(0, int(p)) if p.isdigit() else (1, p) for p in re.findall(r"\d+|[a-z]+", version)]


def pick_latest(sums: dict[str, str], pattern: str) -> tuple[str, str, str]:
    """Return (version, filename, sha256) of the newest file matching pattern."""
    matches = []
    for name, sha in sums.items():
        m = re.fullmatch(pattern, name)
        if m:
            matches.append((version_key(m.group("ver")), m.group("ver"), name, sha))
    if not matches:
        raise LookupError(f"no file matching {pattern!r} in the checksum list")
    _, version, name, sha = max(matches)
    return version, name, sha


@functools.lru_cache(maxsize=None)
def published_links() -> dict:
    """links.json from the main branch, or {} if it can't be read."""
    try:
        links = json.loads(fetch_text(LINKS_URL, timeout=5))
    except (OSError, ValueError):
        return {}
    return links if isinstance(links, dict) else {}


def apply_links(source: Source, links: dict) -> Source:
    """The source with its links.json entry applied. Only Microsoft's own redirect links are accepted."""
    entry = links.get(source.links_key) if source.links_key else None
    if not isinstance(entry, dict):
        return source
    link, page, pattern = entry.get("link"), entry.get("hash_page"), entry.get("hash_pattern")
    if not all(isinstance(u, str) and u.startswith(MICROSOFT_LINK) for u in (link, page)):
        return source
    return replace(source, link=link, hash_page=page,
                   hash_pattern=pattern if isinstance(pattern, str) and pattern else source.hash_pattern)


def resolve(source: Source) -> Release:
    """Look up the newest release of an image and its published checksum."""
    if source.link:
        source = apply_links(source, published_links())
        url = final_url(source.link)
        filename = urllib.parse.unquote(urllib.parse.urlparse(url).path.rsplit("/", 1)[-1])
        name_match = re.fullmatch(source.pattern, filename) if source.pattern else None
        if source.pattern and not name_match:  # retired links tend to redirect to some web page instead
            raise LookupError(f"the download link no longer leads to the expected file (it goes to {url})")
        try:
            hash_match = re.search(source.hash_pattern, fetch_text(source.hash_page))
            sha = hash_match.group(1).lower() if hash_match else None
        except OSError:
            sha = None
        return Release(source, name_match.group("ver") if name_match else filename, filename, url, sha)
    sums = parse_sums(fetch_text(source.base_url + source.sums_file))
    version, filename, sha = pick_latest(sums, source.pattern)
    return Release(source, version, filename, source.base_url + filename, sha)
