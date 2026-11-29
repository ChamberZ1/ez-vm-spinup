"""Offline tests. Run with: python -m unittest discover tests"""
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ezvm import core
from ezvm.catalog import CATALOG, Release, parse_sums, pick_latest
from ezvm.download import fetch
from ezvm.vbox import VBox

UBUNTU_SUMS = """\
faab *ubuntu-24.04.3-desktop-amd64.iso
""".replace("faab", "a" * 64) + "\n".join(
    f"{c * 64} *{n}" for c, n in [
        ("b", "ubuntu-24.04.4-desktop-amd64.iso"),
        ("c", "ubuntu-24.04.5-live-server-amd64.iso"),
        ("d", "ubuntu-24.04.5.1-desktop-amd64.iso"),
        ("e", "ubuntu-24.04.10-live-server-amd64.iso"),
    ])
DEBIAN_SUMS = "\n".join(f"{c * 64}  {n}" for c, n in [
    ("1", "debian-13.8.0-amd64-netinst.iso"),
    ("2", "debian-edu-13.9.0-amd64-netinst.iso"),
    ("3", "debian-mac-13.9.0-amd64-netinst.iso"),
])
KALI_SUMS = "\n".join(f"{c * 64}  {n}" for c, n in [
    ("4", "kali-linux-2026.3-virtualbox-amd64.7z"),
    ("5", "kali-linux-2026.3-virtualbox-amd64.7z.torrent"),
    ("6", "kali-linux-2026.3-installer-amd64.iso"),
])


class CatalogTests(unittest.TestCase):
    def test_ubuntu_picks_newest_point_release(self):
        sums = parse_sums(UBUNTU_SUMS)
        self.assertEqual(pick_latest(sums, CATALOG["ubuntu-desktop"].pattern)[1], "ubuntu-24.04.5.1-desktop-amd64.iso")
        # numeric, not alphabetical: .10 beats .5
        self.assertEqual(pick_latest(sums, CATALOG["ubuntu-server"].pattern)[0], "24.04.10")

    def test_debian_ignores_edu_and_mac(self):
        self.assertEqual(pick_latest(parse_sums(DEBIAN_SUMS), CATALOG["debian"].pattern)[1],
                         "debian-13.8.0-amd64-netinst.iso")

    def test_kali_ignores_torrent(self):
        version, name, sha = pick_latest(parse_sums(KALI_SUMS), CATALOG["kali"].pattern)
        self.assertEqual((version, name, sha), ("2026.3", "kali-linux-2026.3-virtualbox-amd64.7z", "4" * 64))


class DefaultsTests(unittest.TestCase):
    def test_fits_to_small_host(self):
        with mock.patch.object(core, "host_cpus", return_value=2), \
                mock.patch.object(core, "host_memory_mb", return_value=4096):
            self.assertEqual(core.suggested(CATALOG["ubuntu-desktop"]), (1, 2048, 30))

    def test_windows_iso_gets_bigger_disk(self):
        with mock.patch.object(core, "host_cpus", return_value=16), \
                mock.patch.object(core, "host_memory_mb", return_value=32768):
            self.assertEqual(core.suggested(None, "Windows11_64"), (2, 4096, 64))


def fake_release(image):
    name = {"iso": "fake.iso", "prebuilt": "fake.7z"}[image.kind]
    return Release(image, "1.0", name, "https://example.invalid/" + name, "0" * 64)


class DryRunTests(unittest.TestCase):
    def run_dry(self, spec):
        lines = []
        vbox = VBox(dry_run=True, log=lines.append)
        vbox.exe = None  # never touch a real VirtualBox
        with mock.patch.object(core, "resolve", fake_release), tempfile.TemporaryDirectory() as cache:
            result = core.spin_up(spec, vbox, log=lines.append, cache=Path(cache))
        return result, [l for l in lines if l.strip().startswith("$")]

    def test_unattended_install_steps(self):
        result, cmds = self.run_dry(core.Spec(image=CATALOG["ubuntu-desktop"], cpus=3, memory_mb=3072,
                                              disk_gb=40, password="s3cret", start="headless"))
        self.assertEqual(result.name, "ubuntu-desktop")
        joined = "\n".join(cmds)
        for expected in ("createvm --name ubuntu-desktop --ostype Ubuntu_64 --register",
                         "--cpus 3 --memory 3072", "--size 40960", "unattended install ubuntu-desktop",
                         "--start-vm=headless", "--install-additions"):
            self.assertIn(expected, joined)
        self.assertNotIn("s3cret", joined)  # the password goes through a file, not the command line

    def test_prebuilt_clones_then_unregisters_template(self):
        result, cmds = self.run_dry(core.Spec(image=CATALOG["kali"], start="none"))
        verbs = [c.split()[2] for c in cmds]
        self.assertEqual(verbs, ["registervm", "clonevm", "unregistervm", "modifyvm"])
        self.assertEqual(result.login, ("kali", "kali"))


class DownloadTests(unittest.TestCase):
    def test_fetch_verifies_and_caches(self):
        data = b"hello image" * 1000
        sha = hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "src.iso"
            src.write_bytes(data)
            dest = Path(d) / "cache" / "img.iso"
            fetch(src.as_uri(), dest, sha, log=lambda _: None)
            self.assertEqual(dest.read_bytes(), data)
            logs = []
            fetch("file:///nonexistent", dest, sha, log=logs.append)  # cached: no download
            self.assertEqual(logs, ["Using cached img.iso"])

    def test_fetch_rejects_bad_checksum(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "src.iso"
            src.write_bytes(b"tampered")
            dest = Path(d) / "img.iso"
            with self.assertRaises(Exception):
                fetch(src.as_uri(), dest, "0" * 64, log=lambda _: None)
            self.assertFalse(dest.exists())
            self.assertFalse(dest.with_name("img.iso.part").exists())


if __name__ == "__main__":
    unittest.main()
