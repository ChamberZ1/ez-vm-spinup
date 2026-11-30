"""Downloading (with resume and SHA-256 checks), caching and unpacking images."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional

from .catalog import USER_AGENT

CHUNK = 1 << 20
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# progress(label, done, total); total is 0 when unknown
Progress = Optional[Callable[[str, int, int], None]]
Log = Callable[[str], None]


class DownloadError(RuntimeError):
    pass


def cache_dir() -> Path:
    # Deliberately not under AppData on Windows: Microsoft Store apps (Store Python included) get a
    # private copy of AppData, and VirtualBox can't open files saved there.
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ez-vm-spinup"


def _hash_into(h, path: Path, progress: Progress, label: str) -> None:
    total = path.stat().st_size
    done = 0
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
            done += len(chunk)
            if progress:
                progress(label, done, total)


def fetch(url: str, dest: Path, sha256: str | None, progress: Progress = None, log: Log = print) -> Path:
    """Download url to dest unless a verified copy is already there.

    sha256=None downloads without checking (used only when the publisher's checksum can't be found)."""
    sha256 = sha256.lower() if sha256 else None
    marker = dest.with_name(dest.name + ".ok")
    if dest.exists():
        saved_sha, _, saved_size = (marker.read_text().strip() if marker.exists() else "").partition(" ")
        # No checksum this time (its page was unreachable): a complete earlier download still counts.
        if saved_size == str(dest.stat().st_size) and (saved_sha == sha256 or (sha256 is None and saved_sha)):
            log(f"Using cached {dest.name}")
            return dest
        if sha256:
            log(f"Checking existing {dest.name}")
            h = hashlib.sha256()
            _hash_into(h, dest, progress, "Checking")
            if h.hexdigest() == sha256:
                marker.write_text(f"{sha256} {dest.stat().st_size}")
                return dest
            log("Existing copy doesn't match its checksum; downloading again")
        dest.unlink()
    if not sha256:
        log("Warning: couldn't find the publisher's checksum, so this download can't be verified")

    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    h = hashlib.sha256()
    if have:
        log(f"Resuming download of {dest.name}")
        _hash_into(h, part, progress, "Checking partial download")

    headers = {"User-Agent": USER_AGENT}
    if have:
        headers["Range"] = f"bytes={have}-"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as resp:
            if have and resp.status == 206:
                m = re.search(r"/(\d+)$", resp.headers.get("Content-Range", ""))
                total = int(m.group(1)) if m else 0
                mode = "ab"
            else:
                have, h, mode = 0, hashlib.sha256(), "wb"
                total = int(resp.headers.get("Content-Length") or 0)
            if not have:
                log(f"Downloading {url}")
            label = f"Downloading {dest.name}"
            with open(part, mode) as f:
                while chunk := resp.read(CHUNK):
                    f.write(chunk)
                    h.update(chunk)
                    have += len(chunk)
                    if progress:
                        progress(label, have, total)
    except urllib.error.HTTPError as e:
        if e.code != 416:  # 416: the partial file is already complete
            raise DownloadError(f"download failed: HTTP {e.code} for {url}") from e
    except (urllib.error.URLError, OSError) as e:
        raise DownloadError(f"download interrupted ({e}); run again to resume") from e

    if sha256 and h.hexdigest() != sha256:
        part.unlink(missing_ok=True)
        raise DownloadError(f"{dest.name} doesn't match its published SHA-256; deleted it, try again")
    os.replace(part, dest)
    marker.write_text(f"{sha256 or 'unverified'} {dest.stat().st_size}")
    log(f"Downloaded {'and verified ' if sha256 else ''}{dest.name}")
    return dest


def _bsdtar() -> str | None:
    """A tar that can read .7z (bsdtar/libarchive). GNU tar can't."""
    if os.name == "nt":
        system_tar = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tar.exe"
        if system_tar.is_file():
            return str(system_tar)
    if sys.platform == "darwin" and shutil.which("tar"):
        return shutil.which("tar")
    return shutil.which("bsdtar")


def extract(archive: Path, dest: Path, log: Log = print) -> Path:
    """Unpack a .7z archive into dest (once; later calls reuse it)."""
    marker = dest / ".ezvm-extracted"
    if marker.exists() and marker.read_text() == archive.name:
        log(f"Using unpacked {archive.name}")
        return dest
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    log(f"Unpacking {archive.name} (this can take a few minutes)")
    if tar := _bsdtar():
        cmd = [tar, "-xf", str(archive), "-C", str(dest)]
    elif seven := (shutil.which("7z") or shutil.which("7zz") or shutil.which("7za")):  # 7zz: Ubuntu's 7zip
        cmd = [seven, "x", "-y", f"-o{dest}", str(archive)]
    else:
        cmd = None
    if cmd:
        proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace", creationflags=NO_WINDOW)
        if proc.returncode != 0:
            raise DownloadError(f"couldn't unpack {archive.name}: {(proc.stderr or proc.stdout).strip()}")
    else:
        try:
            import py7zr  # type: ignore
        except ImportError:
            raise DownloadError("unpacking .7z needs bsdtar, 7-Zip, or `pip install py7zr`") from None
        with py7zr.SevenZipFile(archive) as z:
            z.extractall(dest)
    marker.write_text(archive.name)
    return dest
