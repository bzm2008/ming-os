"""No real mounts, filesystem writes exclusively in a disposable tree."""

from dataclasses import replace
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

SPEC = importlib.util.spec_from_file_location(
    "ming_files_storage_test", Path(__file__).resolve().parents[1] / "assets/ming-files.py")
UI = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(UI)
S, M = UI.STORAGE, UI.MODEL
GIB = 1024 * S.MIB


class StorageTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="ming-storage27-")
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.home, self.second, self.outside = [self.base / name for name in ("primary", "secondary", "usb")]
        for path in (self.home, self.second, self.outside):
            path.mkdir()
        self.data = self.home / ".local/share"
        self.data.mkdir(parents=True)
        self.config = self.base / "config"
        self.ssd = replace(S.inspect_root(self.home, self.home, {}), eligible=True, fast=True,
                           total=40 * GIB, available=5 * GIB)
        self.hdd = replace(S.inspect_root(self.second, self.second, {}), eligible=True,
                           total=100 * GIB, available=50 * GIB)
        self.inv = S.Inventory((self.ssd, self.hdd), frozenset())
        self.model = M.LocationModel(M.LocalFileBackend(), S.HOME, S, self.data)

    def test_unverified_home_and_unjoined_media_do_not_inflate_capacity(self):
        with mock.patch.object(S, "mounts", return_value={self.outside: ("8:1", "/", "ext4", ["rw"])}):
            inventory = S.discover(self.home, self.config)
        self.assertEqual(0, inventory.total)
        self.assertEqual([self.home], [item.path for item in inventory.roots])
        with self.assertRaisesRegex(ValueError, "自动分配"):
            inventory.destination("notes", 500)

    def test_system_readonly_bind_unsupported_and_removable_never_become_targets(self):
        dev = self.home.stat().st_dev
        number = "%d:%d" % (os.major(dev), os.minor(dev))
        ordinary = (number, "/", "ext4", ["rw"])
        with mock.patch.object(S, "fixed_disk", return_value=True):
            self.assertTrue(S.inspect_root(self.home, self.home, {self.home: ordinary}).eligible)
            for table in ({self.home: ordinary, Path("/"): ordinary},
                          {self.home: ordinary, Path("/boot"): ordinary},
                          {self.home: (number, "/", "ext4", ["ro"])},
                          {self.home: (number, "/subdir", "ext4", ["rw"])},
                          {self.home: (number, "/", "ntfs", ["rw"])}):
                self.assertFalse(S.inspect_root(self.home, self.home, table).eligible)
        with mock.patch.object(S, "fixed_disk", return_value=None):
            self.assertFalse(S.inspect_root(self.home, self.home, {self.home: ordinary}).eligible)

    def test_mountinfo_decodes_spaces_and_usb_bridge_is_not_fixed(self):
        self.config.write_text(r"33 22 8:1 / /media/a\040b rw - ext4 /dev/sda1 rw" + "\n")
        self.assertIn(Path("/media/a b"), S.mounts(self.config))
        for name in ("ata", "usb2"):
            disk = self.base / name / "sda"
            (disk / "queue").mkdir(parents=True)
            (disk / "queue/rotational").write_text("0")
            (disk / "removable").write_text("0")
            self.assertIs(True if name == "ata" else None, S.fixed_disk(name + "/sda", self.base))

    def test_joined_uuid_must_be_present_and_filesystems_deduplicate(self):
        uuid = "e0b48873-605a-46ce-9218-839c4ed330b4"
        self.config.write_text(json.dumps({"joined": [uuid, uuid]}))
        with mock.patch.object(S, "mounts", return_value={}):
            inventory = S.discover(self.home, self.config)
            self.assertEqual(1, inventory.offline)
            with self.assertRaisesRegex(ValueError, "离线"):
                inventory.destination("photo", 50)
        point = Path("/mnt/ming-storage") / uuid
        with mock.patch.object(S, "mounts", return_value={point: ("8:3", "/", "ext4", ["rw"])}), \
                mock.patch.object(S, "inspect_root", side_effect=[self.ssd, self.hdd]):
            self.assertEqual(self.ssd.total, S.discover(self.home, self.config).total)
        self.config.write_text('{"joined":["../../escape"]}')
        self.assertTrue(S.discover(self.home, self.config).invalid)

    def test_single_file_placement_reserves_space_and_refuses_conflicts(self):
        self.assertIs(self.ssd, self.inv.destination("small", 80 * S.MIB))
        self.assertIs(self.hdd, self.inv.destination("large", GIB))
        self.assertIs(self.hdd, replace(self.inv, roots=(replace(self.ssd, available=GIB), self.hdd))
                      .destination("small", 50))
        with self.assertRaisesRegex(ValueError, "单个"):
            self.inv.destination("too big", 46 * GIB)
        with self.assertRaises(ValueError):
            self.inv.destination("../name", 123)
        (self.second / "existing").symlink_to(self.outside / "not-present")
        with self.assertRaises(FileExistsError):
            self.inv.destination("existing", 500)

    def test_unified_search_no_nested_mount_symlink_or_hidden_traversal(self):
        a, b = self.home / "合同.PDF", self.second / "合同.PDF"
        for path in (a, b, self.data / "合同.pdf", self.outside / "合同.pdf"):
            path.write_text("document")
        (self.home / "linked").symlink_to(self.outside, target_is_directory=True)
        boundary = self.home / "nested"
        boundary.mkdir()
        (boundary / "合同.pdf").write_text("external")
        with mock.patch.object(S, "discover", return_value=replace(self.inv, boundaries={boundary})):
            self.model.load()
            found = self.model.search("合同")
            self.assertCountEqual([a.as_uri(), b.as_uri()], [item.uri for item in found])
            self.model.navigate("ming:///documents")
            self.assertEqual(2, len(self.model.items))
            self.model.navigate(S.ALL)
            self.assertEqual(2, len(self.model.items))
            self.model.back()
            self.assertEqual("ming:///documents", self.model.current_uri)
            self.model.up()
            self.assertEqual(S.HOME, self.model.current_uri)
            self.assertTrue(self.model.snapshot.modified_fallback)

    def test_recent_and_favorites_filter_unknown_missing_and_external_paths(self):
        for file in (self.home / "a.jpg", self.home / "b.deb", self.outside / "usb.mp4"):
            file.write_bytes(b"a")
        links = [self.home / "a.jpg", self.outside / "usb.mp4", self.home / "b.deb", self.home / "gone"]
        xml = ''.join('<bookmark href="%s" visited="2026-12-2%dT10:00:00Z"/>' % (p.as_uri(), i)
                      for i, p in enumerate(links))
        (self.data / "recently-used.xbel").write_text("<xbel>" + xml + "</xbel>")
        stars = self.data / "ming-os/files-stars.json"
        for link in links:
            self.assertTrue(S.toggle_star(stars, link.as_uri()))
        with mock.patch.object(S, "discover", return_value=self.inv):
            self.model.load()
            self.assertEqual(["b.deb", "a.jpg"], [item.name for item in self.model.items])
            self.assertFalse(self.model.snapshot.modified_fallback)
            self.assertFalse(S.toggle_star(stars, links[2].as_uri()))
            self.model.navigate(S.STARRED)
            self.assertEqual(["a.jpg"], [item.name for item in self.model.items])
            self.model.navigate("ming:///packages")
            self.assertEqual(["b.deb"], [item.name for item in self.model.items])

    def test_directory_replacement_cancellation_and_scan_budget(self):
        for name in ("a", "b", "c"):
            (self.home / name).touch()
        snapshot = S.Snapshot(self.inv, {})
        self.assertLessEqual(len(list(S.walk(snapshot, M.CancellationToken(), True, False, 2, 1))), 2)
        self.assertTrue(snapshot.partial)
        token = M.CancellationToken()
        token.cancel()
        with self.assertRaises(M._OperationCancelled):
            list(S.walk(snapshot, token, True, False, 10, 1))
        inventory = replace(self.inv, roots=(replace(self.ssd, inode=0),))
        snapshot = S.Snapshot(inventory, {})
        self.assertEqual([], list(S.walk(snapshot, M.CancellationToken(), True, False, 10, 1)))
        self.assertTrue(snapshot.partial)

    def test_empty_and_offline_home_without_fabricated_entries(self):
        with mock.patch.object(S, "discover", return_value=S.Inventory((), frozenset(), 1)):
            self.assertEqual([], self.model.load())
            self.assertEqual(0, self.model.snapshot.inventory.total)
            self.assertEqual(1, self.model.snapshot.inventory.offline)

    def test_copy_blocks_replaced_target_directory(self):
        source = self.outside / "note.txt"
        source.write_text("test")
        inventory = replace(self.inv, roots=(replace(self.ssd, inode=0),))
        with mock.patch.object(S, "discover", return_value=inventory):
            self.assertFalse(self.model.copy_to_storage(source.as_uri()).success)
        self.assertFalse((self.home / source.name).exists())

    def test_explicit_copy_never_overwrites_a_concurrent_file_and_drops_partials(self):
        source = self.outside / "notes"
        source.write_bytes(b"private" * 1000)
        destination = self.home / source.name
        with mock.patch.object(S, "discover", return_value=self.inv):
            result = self.model.copy_to_storage(source.as_uri(),
                                                progress=lambda *_: destination.write_text("keep me"))
            self.assertFalse(result.success)
            self.assertEqual("already-exists", result.error.code)
            self.assertEqual("keep me", destination.read_text())
            self.assertFalse(list(self.home.glob(".ming-copy-*")))
            another = self.outside / "another"
            another.write_text("source")
            token = M.CancellationToken()
            result = self.model.copy_to_storage(another.as_uri(), token=token,
                                                progress=lambda *_: token.cancel())
            self.assertFalse(result.success)
            self.assertEqual("cancelled", result.error.code)
            self.assertFalse((self.home / another.name).exists())
            self.assertFalse(list(self.home.glob(".ming-copy-*")))
            result = self.model.copy_to_storage(another.as_uri())
            self.assertTrue(result.success, result.error)
            self.assertEqual((self.home / another.name).as_uri(), result.target_uri)
            self.assertEqual("source", (self.home / another.name).read_text())
            self.assertEqual("source", another.read_text())
