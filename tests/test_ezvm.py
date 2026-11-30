"""Offline tests. Run with: python -m unittest discover tests"""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ezvm import catalog, cli, core, gui  # noqa: F401  (cli, gui: at least they import)
from ezvm.catalog import CATALOG, Release, parse_sums, pick_latest
from ezvm.download import fetch
from ezvm.vbox import VBox

KALI_SUMS = "\n".join(f"{c * 64}  {n}" for c, n in [
    ("4", "kali-linux-2026.3-virtualbox-amd64.7z"),
    ("5", "kali-linux-2026.3-virtualbox-amd64.7z.torrent"),
    ("6", "kali-linux-2026.3-installer-amd64.iso"),
    ("7", "kali-linux-2026.3-installer-arm64.iso"),
    ("8", "kali-linux-2026.3-installer-netinst-arm64.iso"),
    ("9", "kali-linux-2025.10-virtualbox-amd64.7z"),
])
WIN_HASH_PAGE = """<p>Enterprise Eval x64 Eval EN-US DVD9 (SHA256)</p>
<p>BC3F24086EBADC94489066B5AD78089E2CF5C3491E90E790BB81A2B199C10E38</p>
<p>Enterprise Eval x64 Eval EN-GB DVD9 (SHA256)</p><p>1573A94603148E468FB0D8036376283265CD23F3681757895EB80D165B292040</p>"""


class CatalogTests(unittest.TestCase):
    def test_kali_picks_right_file_per_processor(self):
        sums = parse_sums(KALI_SUMS)
        x64, arm = CATALOG["kali"].source("x64"), CATALOG["kali"].source("arm64")
        # numeric versions: 2026.3 beats 2025.10; the .torrent is ignored
        self.assertEqual(pick_latest(sums, x64.pattern), ("2026.3", "kali-linux-2026.3-virtualbox-amd64.7z", "4" * 64))
        self.assertEqual(pick_latest(sums, arm.pattern)[1], "kali-linux-2026.3-installer-arm64.iso")

    def test_windows_link_and_hash_page(self):
        name = "26300.9457.260913-1737.26h2_ge_release_svc_refresh_CLIENTENTERPRISEEVAL_OEMRET_x64FRE_en-us.iso"
        final = "https://software-static.download.prss.microsoft.com/dbazure/" + name
        with mock.patch.object(catalog, "published_links", return_value={}), \
                mock.patch.object(catalog, "final_url", return_value=final), \
                mock.patch.object(catalog, "fetch_text", return_value=WIN_HASH_PAGE):
            release = catalog.resolve(CATALOG["windows"].source("x64"))
        self.assertEqual((release.filename, release.version), (name, "26300.9457"))
        self.assertEqual(release.sha256, "bc3f24086ebadc94489066b5ad78089e2cf5c3491e90e790bb81a2b199c10e38")

    def test_retired_windows_link_is_noticed(self):
        with mock.patch.object(catalog, "published_links", return_value={}), \
                mock.patch.object(catalog, "final_url", return_value="https://www.bing.com/?ref=go&linkid=1"):
            with self.assertRaisesRegex(LookupError, "no longer leads"):
                catalog.resolve(CATALOG["windows"].source("x64"))

    def test_links_file_overrides_only_with_microsoft_links(self):
        source = CATALOG["windows"].source("x64")
        new = {"link": "https://go.microsoft.com/fwlink/?LinkId=9", "hash_page": "https://go.microsoft.com/fwlink/?LinkId=10"}
        self.assertEqual(catalog.apply_links(source, {"windows-x64": new}).link, new["link"])
        bad = dict(new, link="https://example.com/windows.iso")
        self.assertEqual(catalog.apply_links(source, {"windows-x64": bad}), source)

    def test_repo_links_file_matches_built_in_fallback(self):
        links = json.loads((Path(__file__).resolve().parents[1] / "links.json").read_text())
        source = CATALOG["windows"].source("x64")
        self.assertEqual(catalog.apply_links(source, links), source)

    def test_missing_image_explains_why(self):
        with self.assertRaisesRegex(LookupError, "--iso"):
            CATALOG["windows"].source("arm64")

    def test_host_arch_is_known(self):
        self.assertIn(catalog.host_arch(), catalog.ARCHES)


class DefaultsTests(unittest.TestCase):
    def test_fits_to_small_host_but_keeps_windows_minimum(self):
        with mock.patch.object(core, "host_cpus", return_value=2), \
                mock.patch.object(core, "host_memory_mb", return_value=4096):
            self.assertEqual(core.suggested(CATALOG["kali"]), (1, 2048, 40))
            self.assertEqual(core.suggested(CATALOG["windows"]), (1, 4096, 64))

    def test_windows_iso_gets_bigger_disk(self):
        with mock.patch.object(core, "host_cpus", return_value=16), \
                mock.patch.object(core, "host_memory_mb", return_value=32768):
            self.assertEqual(core.suggested(None, "Windows11_64"), (2, 4096, 64))


def fake_resolve(source):
    name = {"iso": "fake.iso", "prebuilt": "fake.7z"}[source.kind]
    return Release(source, "1.0", name, "https://example.invalid/" + name, "0" * 64)


class DryRunTests(unittest.TestCase):
    def run_dry(self, spec, host="x64"):
        lines = []
        vbox = VBox(dry_run=True, log=lines.append)
        vbox.exe = None  # never touch a real VirtualBox
        with mock.patch.object(core, "resolve", fake_resolve), mock.patch.object(core, "host_arch", return_value=host), \
                tempfile.TemporaryDirectory() as cache:
            result = core.spin_up(spec, vbox, log=lines.append, cache=Path(cache))
        return result, [l.strip()[2:] for l in lines if l.strip().startswith("$")], lines

    def test_windows_unattended_install(self):
        result, cmds, _ = self.run_dry(core.Spec(image=CATALOG["windows"], cpus=4, memory_mb=8192,
                                                 password="s3cret", start="headless"))
        self.assertEqual(result.name, "windows")
        joined = "\n".join(cmds)
        for expected in ("createvm --name windows --ostype Windows11_64 --register",
                         "--cpus 4 --memory 8192", "--firmware efi", "--tpm-type 2.0", "--size 65536",
                         "unattended install windows", "--start-vm=headless", "--install-additions"):
            self.assertIn(expected, joined)
        self.assertNotIn("s3cret", joined)  # the password goes through a file, not the command line

    def test_kali_x64_clones_prebuilt_then_unregisters_template(self):
        result, cmds, _ = self.run_dry(core.Spec(image=CATALOG["kali"], start="none"))
        self.assertEqual([c.split()[1] for c in cmds], ["registervm", "clonevm", "unregistervm", "modifyvm"])
        self.assertEqual(result.login, ("kali", "kali"))

    def test_kali_arm_creates_arm_vm_with_installer(self):
        result, cmds, _ = self.run_dry(core.Spec(image=CATALOG["kali"], arch="arm64"), host="arm64")
        joined = "\n".join(cmds)
        self.assertIn("--ostype Debian_arm64 --platform-architecture=arm --default --register", joined)
        self.assertIn("--type dvddrive --medium", joined)
        self.assertNotIn("unattended", joined)
        self.assertIn("startvm kali --type gui", joined)
        self.assertIsNone(result.login)  # you make the account in the installer

    def test_other_processor_warns(self):
        _, _, lines = self.run_dry(core.Spec(image=CATALOG["kali"], arch="arm64"), host="x64")
        self.assertTrue(any("can't run" in l for l in lines))

    def test_windows_arm_refused(self):
        with self.assertRaises(LookupError):
            self.run_dry(core.Spec(image=CATALOG["windows"], arch="arm64"), host="arm64")


class NamingTests(unittest.TestCase):
    def test_free_name_skips_vms_and_leftover_folders(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "kali-2" / "Logs").mkdir(parents=True)  # left behind by a deleted VM
            vbox = mock.Mock(dry_run=False)
            vbox.vms.return_value = {"kali": "uuid"}
            vbox.machine_folder.return_value = Path(d)
            self.assertEqual(core.free_name(vbox, "kali"), "kali-3")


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

    def test_cached_copy_survives_missing_checksum(self):
        with tempfile.TemporaryDirectory() as d:
            dest = Path(d) / "img.iso"
            dest.write_bytes(b"data")
            dest.with_name("img.iso.ok").write_text(f"{'a' * 64} 4")
            logs = []
            fetch("file:///nonexistent", dest, None, log=logs.append)  # checksum page down: keep it
            self.assertEqual(logs, ["Using cached img.iso"])

    def test_fetch_without_checksum_warns(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "src.iso"
            src.write_bytes(b"data")
            logs = []
            fetch(src.as_uri(), Path(d) / "img.iso", None, log=logs.append)
            self.assertTrue(any("can't be verified" in l for l in logs))


class CacheTests(unittest.TestCase):
    KALI = CATALOG["kali"].source("x64")

    def make_cache(self, d, *names):
        downloads = Path(d) / "downloads"
        downloads.mkdir()
        for name in names:
            (downloads / name).write_bytes(b"x")
            (downloads / (name + ".ok")).write_text(f"{'0' * 64} 1")
        return downloads

    def test_windows_pattern_matches_real_file_name(self):
        name = "26300.9457.260913-1737.26h2_ge_release_svc_refresh_CLIENTENTERPRISEEVAL_OEMRET_x64FRE_en-us.iso"
        m = core._matches(CATALOG["windows"].source("x64"), name)
        self.assertEqual(m.group("ver"), "26300.9457")

    def test_offline_uses_newest_download(self):
        with tempfile.TemporaryDirectory() as d:
            downloads = self.make_cache(d, "kali-linux-2025.10-virtualbox-amd64.7z",
                                        "kali-linux-2026.3-virtualbox-amd64.7z", "kali-linux-2026.3-installer-arm64.iso")
            (downloads / "kali-linux-2026.4-virtualbox-amd64.7z.part").write_bytes(b"x")  # unfinished: not usable
            logs = []
            with mock.patch.object(core, "resolve", side_effect=OSError("no network")):
                path = core.get_image(self.KALI, log=logs.append, cache=Path(d))
            self.assertEqual(path.name, "kali-linux-2026.3-virtualbox-amd64.7z")
            self.assertIn("no network", logs[-1])

    def test_offline_without_download_explains(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(core, "resolve", side_effect=OSError("no network")):
            with self.assertRaisesRegex(Exception, "no earlier download"):
                core.get_image(self.KALI, log=lambda _: None, cache=Path(d))

    def test_new_release_deletes_older_ones_unless_in_use(self):
        old, older, new = ("kali-linux-2026.2-virtualbox-amd64.7z", "kali-linux-2025.10-virtualbox-amd64.7z",
                           "kali-linux-2026.3-virtualbox-amd64.7z")
        with tempfile.TemporaryDirectory() as d:
            downloads = self.make_cache(d, old, older, new, "kali-linux-2026.3-installer-arm64.iso")
            (downloads / "kali-linux-2026.1-virtualbox-amd64.7z.part").write_bytes(b"x")
            for name in (old, older):
                (Path(d) / "unpacked" / Path(name).stem / "vm").mkdir(parents=True)
            vbox = mock.Mock(exe="VBoxManage")
            vbox.media_paths.return_value = [Path(d) / "unpacked" / Path(older).stem / "vm" / "disk.vmdk"]
            release = Release(self.KALI, "2026.3", new, "https://example.invalid/" + new, "0" * 64)
            with mock.patch.object(core, "resolve", return_value=release), \
                    mock.patch.object(core, "fetch", return_value=downloads / new):
                core.get_image(self.KALI, log=lambda _: None, cache=Path(d), vbox=vbox)
            left = sorted(p.name for p in downloads.iterdir())
            self.assertEqual(left, sorted([older, older + ".ok", new, new + ".ok",  # older is still in use
                                           "kali-linux-2026.3-installer-arm64.iso",  # other processor: untouched
                                           "kali-linux-2026.3-installer-arm64.iso.ok"]))
            self.assertFalse((Path(d) / "unpacked" / Path(old).stem).exists())
            self.assertTrue((Path(d) / "unpacked" / Path(older).stem).exists())


if __name__ == "__main__":
    unittest.main()
