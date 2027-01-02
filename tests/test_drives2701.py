"""Only fake block descriptions and private directories, never scan the host."""
import ast
import os
from pathlib import Path
from types import SimpleNamespace
import sys
from unittest.mock import Mock, patch
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets"))
import ming_storage_disks as disks
import ming_storage_routes as routes
sys.path.pop(0)


def fixture():
    def part(path, fs, num, pt="0x07"):
        return dict(type="part", path="/dev/" + path, fstype=fs, parttype=pt,
                    uuid="fixture-" + str(num), size=2000, **{"maj:min": "8:" + str(num)})

    return {"blockdevices": [
        dict(type="disk", path="/dev/sdc", tran="usb", size=8000, children=[
            part("sdc1", "vfat", 9), part("sdc2", "ntfs", 10)]),
        dict(type="disk", path="/dev/nvme0n1", tran="nvme", size=20000,
             rm="0", hotplug="0", children=[
                 part("nvme0n1p1", "exfat", 1), part("nvme0n1p2", "BitLocker", 2),
                 part("nvme0n1p3", "ntfs", 3), part("nvme0n1p4", "vfat", 4, "0xef")]),
        dict(type="disk", path="/dev/sda", tran="sata", size=5000,
             children=[part("sda1", "ext4", 6), part("sda2", "ntfs", 7, "0x27")]),
        dict(type="disk", path="/dev/vda", tran=None, size=10000, **{"maj:min": "12:0"})]}


class PhysicalDrives(unittest.TestCase):
    def setUp(self):
        self.before = disks.parse(fixture(), lambda _: 36)
        self.ordered = disks.sidebar_volumes(self.before)

    def test_old_windows_internal_external_and_unknown_visible(self):
        self.assertEqual([ext for ext, _ in self.ordered], [False] * 7 + [True] * 2)
        self.assertEqual([disks.sidebar_title(v) for _, v in self.ordered], [
            "nvme0n1p1 · EXFAT", "nvme0n1p2 · BITLOCKER", "nvme0n1p3 · NTFS",
            "nvme0n1p4 · VFAT", "sda1 · EXT4", "sda2 · NTFS", "vda · 未识别",
            "sdc1 · VFAT", "sdc2 · NTFS"])
        self.assertEqual([v["state"] for _, v in self.ordered], [
            "available", "encrypted", "available", "system", "available",
            "recovery", "unknown", "available", "available"])
        self.assertIn("未确认", self.ordered[2][1]["reason"])

    def test_never_mount_unconfirmed_or_protected(self):
        with patch.object(disks, "read_only_mount") as mount:
            for _, item in self.ordered:
                with self.assertRaises(ValueError):
                    disks.open_location(self.before, item, confirm_mount=not item["can_mount"])
            mount.assert_not_called()

    def test_reject_changed_generation_after_mount(self):
        item = self.ordered[0][1]
        fresh = disks.parse(fixture(), lambda _: 37)
        next(v for v in fresh.volumes if v["path"] == item["path"]).update(
            mountpoint="/media/test/data", state="readonly", can_mount=False)
        with patch.object(disks, "read_only_mount", return_value="/media/test/data"), \
                patch.object(disks, "snapshot", return_value=fresh), \
                patch.object(disks, "verified_location") as verify:
            with self.assertRaisesRegex(ValueError, "只读卷"):
                disks.open_location(self.before, item, confirm_mount=True)
            verify.assert_not_called()

    def test_windows_rw_is_never_given_to_file_manager(self):
        item = dict(self.ordered[0][1], state="mounted", mountpoint="/media/test/data", can_mount=False)
        with patch.object(disks, "snapshot") as probe, self.assertRaises(ValueError):
            disks.open_location(self.before, item)
        probe.assert_not_called()

    def test_stale_or_substituted_mounts_never_open(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as temp:
            point = Path(temp).resolve()
            name = "/dev/sda1"
            item = dict(path=name, filesystem="ext4", mountpoint=str(point), can_mount=False, state="mounted")
            fake = disks.Snapshot([], [item], {name: (45, "8:6", "fake", "ext4", 500)})
            with patch.object(disks, "snapshot", return_value=fake), \
                    patch.object(disks, "_mounted_device", return_value=(75, "ext4", False)), \
                    patch.object(disks, "_mount_id", return_value=75) as identity, \
                    patch.object(os, "fstatvfs", return_value=SimpleNamespace(f_flag=0)):
                with self.assertRaisesRegex(ValueError, "分区身份"):
                    disks.open_location(fake, item)
                with patch.object(os, "major", return_value=8), patch.object(os, "minor", return_value=6):
                    self.assertEqual(disks.open_location(fake, item), (str(point), 75))
                guards = {point: 75}
                disks.guard_location(point / "existing", guards)
                identity.return_value = 91
                with self.assertRaisesRegex(ValueError, "分区已改变"):
                    disks.guard_location(point / "existing", guards)
                with self.assertRaisesRegex(ValueError, "分区已改变"):
                    disks.open_location(fake, item)


class FileManagerEntry(unittest.TestCase):
    """Use the actual GTK callbacks with deterministic test dialogs and workers."""
    def setUp(self):
        source = Path(__file__).resolve().parents[1] / "assets/ming-files.py"
        tree = ast.parse(source.read_bytes())
        cls = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "MingFiles")
        cls.body = [n for n in cls.body if getattr(n, "name", None) in
                    {"_scan_disks", "_open_volume", "_on_sidebar_activated", "_write_uri"}]
        cls.bases = []
        self.dialog = Mock()
        self.workers = []
        self.disks = Mock()
        self.disks.preview_only.return_value = False
        context = dict(DISKS=self.disks, Path=Path, Adw=SimpleNamespace(MessageDialog=self.dialog),
                       threading=SimpleNamespace(Thread=lambda target, daemon:
                                                 SimpleNamespace(start=lambda: self.workers.append(target))),
                       GLib=SimpleNamespace(idle_add=lambda fn, value: fn(value)))
        exec(compile(ast.Module(body=[cls], type_ignores=[]), str(source), "exec"), context)
        self.w = w = context["MingFiles"]()
        w._disk_loading = w._disk_again = w._watchers_stopped = w.has_location = w.pending_query = False
        w._disk_guards, w._readonly_points = {}, set()
        w.refresh_sidebar, w.toast, w.navigate = Mock(), Mock(), Mock()
        w.model = SimpleNamespace(current_uri="ming:///home")
        w._storage_task = lambda title, action, callback: callback(action(Mock(), None))
        self.before = disks.parse(fixture(), lambda _: 36)

    def test_cancellation_does_not_mount_and_confirmation_opens_same_window(self):
        item = self.before.volumes[0]
        self.w._on_sidebar_activated(None, SimpleNamespace(disk_entry=item, disk_snapshot=self.before))
        dialog = self.dialog.return_value
        dialog.set_default_response.assert_called_once_with("cancel")
        dialog.add_response.assert_any_call("open", "只读打开")
        respond = dialog.connect.call_args.args[1]
        respond(dialog, "cancel")
        self.disks.open_location.assert_not_called()
        self.disks.open_location.return_value = ("/media/test/资料", 77)
        respond(dialog, "open")
        self.disks.open_location.assert_called_once_with(self.before, item, True)
        self.w.navigate.assert_called_once_with(Path("/media/test/资料").as_uri())
        self.assertEqual(self.w._disk_guards, {Path("/media/test/资料"): 77})
        self.assertEqual(self.w._readonly_points, {Path("/media/test/资料")})

    def test_locked_device_never_offers_mount(self):
        item = next(item for item in self.before.volumes if item["state"] == "encrypted")
        self.w._open_volume(self.before, item)
        self.w.toast.assert_called_once_with(item["reason"])
        self.disks.open_location.assert_not_called()
        self.dialog.assert_not_called()

    def test_refresh_drops_stale_probe_and_never_publishes_after_close(self):
        self.disks.snapshot.side_effect = ["old", "current", "late"]
        self.w._scan_disks()
        for _ in range(5):
            self.w._scan_disks()
        self.assertEqual(len(self.workers), 1)
        self.workers.pop()()
        self.w.refresh_sidebar.assert_not_called()
        self.workers.pop()()
        self.w.refresh_sidebar.assert_called_once_with(probe=False)
        self.assertEqual(self.w._disk_snapshot, "current")
        self.w._scan_disks()
        self.w._watchers_stopped = True
        self.workers.pop()()
        self.assertEqual(self.w._disk_snapshot, "current")


class PolicyBoundaries(unittest.TestCase):
    def test_physical_parents_of_system_mounts_are_excluded(self):
        table = {Path(path): (number, "/", fs, ["rw"]) for path, number, fs in (
            ("/boot/efi", "259:1", "vfat"), ("/sysroot", "8:1", "ext4"),
            ("/var", "0:52", "tmpfs"), ("/usr", "8:2", "ext4"), ("/mnt/data", "8:3", "xfs"))}
        with patch.object(routes.os, "stat", return_value=SimpleNamespace(st_dev=100)), \
                patch.object(routes, "_number", return_value="8:0"), \
                patch.object(routes, "drive", side_effect=lambda n: n):
            self.assertEqual(routes._system_drives(Path("/home/tester"), table),
                             {"259:1", "8:1", "8:2", "8:0"})

    def test_browser_reserve_does_not_bypass_an_unavailable_pin(self):
        from dataclasses import replace

        def target(available, fast):
            folder = routes.storage.Root(Path("/fake"), 9, 3, 2048 * routes.MIB,
                                         available * routes.MIB, fast, True)
            return routes.Target("speed" if fast else "space", folder, 7, True)

        small, large = target(620, True), target(1350, False)
        state = dict(enabled=True, preferred="speed")
        with patch.object(routes, "authorized", return_value=True):
            self.assertIsNone(routes.choose(state, [small, large], "browser"))
            self.assertIs(routes.choose(state, [small, large], "downloads"), small)
            state["preferred"] = ""
            self.assertIs(routes.choose(state, [small, large], "browser"), large)
            self.assertIsNone(routes.choose(state, [replace(large, generation=0)], "browser"))
            self.assertIsNone(routes.choose(state, [replace(large, healthy=False)], "browser"))
            self.assertIsNone(routes.choose(state, [replace(large, root=replace(large.root, eligible=False))],
                                             "downloads"))


if __name__ == "__main__":
    unittest.main()
