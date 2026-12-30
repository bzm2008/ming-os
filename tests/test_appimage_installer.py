import hashlib
import io
import os
import stat
import json
import pathlib
import tempfile
import unittest
from unittest import mock

import test_firefox_app_chain as contracts


class AppImageLifecycle(unittest.TestCase):
    def setUp(self):
        self.module = contracts.load_module("ming_appimage_lifecycle", contracts.APPIMAGE_PATH)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = pathlib.Path(self.temp.name).resolve()
        self.home = self.root / "home with spaces"
        self.source = self.root / '示例 % "播放器".AppImage'
        contracts.AppImageInstallerContracts.structural_type2(self.module, self.source)
        self.manager = self.module.AppImageInstaller(home=self.home, uid_getter=lambda: 1000, architecture="amd64")

    def preview(self, source=None):
        preview = self.manager.inspect(source or self.source)
        self.assertTrue(preview["ok"], preview)
        self.assertEqual("appimage", preview["kind"])
        self.assertFalse(preview["publisher_verified"])
        self.assertEqual("amd64", preview["architecture"])
        self.assertEqual(preview["identity"], preview["sha256"])
        self.assertIn("FUSE or extract-and-run", preview["requirements"])
        return preview["sha256"]

    def install(self):
        result = self.manager.install(self.source, self.preview())
        self.assertTrue(result["ok"], result)
        return result

    def version2(self):
        source = self.root / "新版.AppImage"
        data = bytearray(self.source.read_bytes())
        data[-1] = 42
        source.write_bytes(data)
        return source

    def test_preview_and_bare_file_cli_never_write_home_or_execute(self):
        stream = io.StringIO()
        rc = self.module.main([str(self.source)], installer=self.manager, stdout=stream)
        self.assertEqual(0, rc)
        self.assertEqual("inspected", json.loads(stream.getvalue())["state"])
        self.assertFalse(self.home.exists())
        result = self.manager.install(self.source)
        self.assertEqual("confirmation_required", result["state"])
        self.assertFalse(self.home.exists())

    def test_exact_runtime_mismatch_blocks_install_upgrade_and_rollback_before_writes(self):
        for key, version in self.module.SABER_RUNTIME.items():
            self.assertEqual(len(key), 64)
            with mock.patch.object(self.module.os, "confstr", return_value="glibc 2.41", create=True), \
                    mock.patch.object(self.manager, "_digest", return_value=key):
                for result in (self.manager.inspect(self.source), self.manager.install(self.source, key),
                               self.manager.install(self.source, key, "c"*64), self.manager.rollback("d"*64,key)):
                    self.assertEqual(result["state"],"runtime_incompatible")
                    self.assertIn(version, result["error"])
                    self.assertIn("GLIBC 2.43", result["error"])
                    self.assertIn("GLIBC 2.41", result["error"])
                self.assertFalse(self.home.exists())
            with mock.patch.object(self.module.os, "confstr", side_effect=ValueError, create=True):
                with self.assertRaisesRegex(self.module.AppImageError, "无法确认"):
                    self.module.check_runtime(key)
            with mock.patch.object(self.module.os, "confstr", return_value="glibc 2.43", create=True):
                self.module.check_runtime(key)
        other = self.root / "Saber-1.38.0-x86_64.AppImage"
        other.write_bytes(self.source.read_bytes())
        with mock.patch.object(self.module.os,"confstr",side_effect=AssertionError("unrelated object"),create=True):
            self.preview(other)

    def test_prior_incompatible_app_remains_listed_and_removable(self):
        installed = self.install()
        identity = installed["app_id"]
        with mock.patch.dict(self.module.SABER_RUNTIME, {installed["sha256"]:"test"}), \
                mock.patch.object(self.module.os, "confstr", return_value="glibc 2.41", create=True), \
                mock.patch.object(self.module.platform,"system",return_value="Linux"), \
                mock.patch.object(self.module.os, "execve") as start:
            self.assertEqual(self.manager.run(identity)["state"],"runtime_incompatible")
            start.assert_not_called()
            self.assertEqual(self.manager.list_installed()["apps"][0]["app_id"],identity)
            self.assertTrue(self.manager.remove(identity)["ok"])
            self.assertTrue(self.source.exists())

    def test_confirmed_copy_desktop_id_and_repeat(self):
        result = self.install()
        installed = pathlib.Path(result["installed_file"])
        desktop = pathlib.Path(result["desktop_file"])
        self.assertEqual(0o700, installed.stat().st_mode & 0o777)
        self.assertEqual(0o644, desktop.stat().st_mode & 0o777)
        self.assertEqual(hashlib.sha256(installed.read_bytes()).hexdigest(), result["sha256"])
        self.assertEqual(self.source.read_bytes(), installed.read_bytes())
        self.assertIn("Exec=/usr/local/bin/ming-appimage-installer run " + result["app_id"] + "\n", desktop.read_text())
        self.assertNotIn(str(self.source), desktop.read_text())
        repeated = self.manager.install(self.source, result["sha256"])
        self.assertEqual("already_installed", repeated["state"])
        listed = self.manager.list_installed()["apps"]
        self.assertEqual([result["app_id"]], [item["app_id"] for item in listed])
        self.assertEqual([True], [item["ok"] for item in listed])

    def test_confirmed_bytes_changed_or_wrong_arch_or_forgery_never_install(self):
        approved = self.preview()
        data = bytearray(self.source.read_bytes())
        data[-1] = 1
        self.source.write_bytes(data)
        result = self.manager.install(self.source, approved)
        self.assertFalse(result["ok"], result)
        self.assertFalse(any(self.manager.managed_dir.glob("*/*.AppImage")))
        data[18:20] = (183).to_bytes(2, "little")
        self.source.write_bytes(data)
        result = self.manager.inspect(self.source)
        self.assertEqual("wrong_architecture", result["state"])
        self.assertEqual("arm64", result["architecture"])
        data[18:20] = (62).to_bytes(2, "little")
        data[192:196] = b"fake"
        self.source.write_bytes(data)
        self.assertEqual("validation_failed", self.manager.inspect(self.source)["state"])
        self.assertFalse(any(self.manager.managed_dir.glob("*/*.AppImage")))

    def test_elf_final_section_after_section_table_is_supported(self):
        data = bytearray(self.source.read_bytes())
        data[128:192] = self.module.SECTION_HEADER.pack(0, 1, 0, 0, 192, 32, 0, 0, 1, 0)
        data[192:192] = b"\0" * 32
        self.source.write_bytes(data)
        self.preview()
        broken = bytearray(data)
        broken[128:192] = self.module.SECTION_HEADER.pack(0, 1, 0, 0, 4096, 32, 0, 0, 1, 0)
        self.source.write_bytes(broken)
        self.assertEqual("validation_failed", self.manager.inspect(self.source)["state"])

    def test_symlinks_and_unrelated_desktop_are_preserved(self):
        digest = self.preview()
        outside = self.root / "outside"
        outside.mkdir()
        marker = outside / "protected.txt"
        marker.write_text("keep")
        self.manager.managed_dir.parent.mkdir(parents=True)
        self.manager.managed_dir.symlink_to(outside, target_is_directory=True)
        result = self.manager.install(self.source, digest)
        self.assertEqual("unsafe_path", result["state"])
        self.assertEqual([marker], list(outside.iterdir()))
        self.manager.managed_dir.unlink()
        self.manager.desktop_dir.mkdir(parents=True)
        desktop = self.manager._desktop(digest)
        desktop.symlink_to(marker)
        result = self.manager.install(self.source, digest)
        self.assertEqual("unsafe_path", result["state"])
        self.assertTrue(desktop.is_symlink())
        self.assertEqual("keep", marker.read_text())
        self.assertFalse(any(self.manager.managed_dir.glob("*/*.AppImage")))
        link = self.root / "link.AppImage"
        link.symlink_to(self.source)
        self.assertFalse(self.manager.inspect(link)["ok"])

    def test_upgrade_stable_identity_failed_upgrade_keeps_old_then_remove_keeps_data(self):
        initial = self.install()
        target1 = pathlib.Path(initial["installed_file"])
        desktop = pathlib.Path(initial["desktop_file"])
        data = self.home / ".config" / "synthetic" / "preferences.json"
        data.parent.mkdir(parents=True)
        data.write_text('{"volume": 42}')
        second_source = self.version2()
        digest2 = self.preview(second_source)
        with mock.patch.object(self.manager, "_ensure_desktop", side_effect=OSError("disk full")):
            failure = self.manager.install(second_source, digest2, initial["app_id"])
        self.assertFalse(failure["ok"])
        self.assertFalse((target1.parent / (digest2 + ".AppImage")).exists())
        self.assertEqual(self.source.read_bytes(), target1.read_bytes())
        self.assertEqual(initial["sha256"], self.manager.list_installed()["apps"][0]["sha256"])
        upgraded = self.manager.install(second_source, digest2, initial["app_id"])
        self.assertTrue(upgraded["ok"], upgraded)
        self.assertEqual("upgraded", upgraded["state"])
        self.assertEqual(initial["app_id"], upgraded["app_id"])
        self.assertEqual(initial["desktop_file"], upgraded["desktop_file"])
        self.assertEqual(second_source.read_bytes(), pathlib.Path(upgraded["installed_file"]).read_bytes())
        self.assertFalse(target1.exists())
        self.assertTrue(desktop.exists())
        removed = self.manager.remove(initial["app_id"])
        self.assertTrue(removed["ok"], removed)
        self.assertFalse(desktop.exists())
        self.assertFalse(pathlib.Path(upgraded["installed_file"]).exists())
        self.assertEqual('{"volume": 42}', data.read_text())
        self.assertEqual([], self.manager.list_installed()["apps"])

    def test_tampered_payload_and_wrong_id_have_no_launch(self):
        result = self.install()
        target = pathlib.Path(result["installed_file"])
        content = bytearray(target.read_bytes())
        content[-1] = 99
        target.write_bytes(content)
        with mock.patch.object(self.module.platform, "system", return_value="Linux"), mock.patch.object(self.module.os, "execve") as execute:
            failure = self.manager.run(result["app_id"])
            self.assertEqual("integrity_failed", failure["state"])
            self.assertFalse(self.manager.run("../../outside")["ok"])
            execute.assert_not_called()
        removed = self.manager.remove(result["app_id"])
        self.assertTrue(removed["ok"])
        self.assertFalse(target.exists())

    def test_runner_passes_args_and_fuse_fallback_without_shell(self):
        result = self.install()
        path = pathlib.Path(result["installed_file"])
        for fuse, expected in ((True, []), (False, ["--appimage-extract-and-run"])):
            with mock.patch.object(self.module.platform, "system", return_value="Linux"), \
                    mock.patch.object(self.manager, "fuse_ready", return_value=fuse), \
                    mock.patch.object(self.module.os, "execve", side_effect=OSError("simulated stop")) as execute:
                with mock.patch.dict(os.environ, {"NO_CLEANUP": "1", "TARGET_APPIMAGE": "/other",
                                                  "APPIMAGE_EXTRACT_AND_RUN": "1"}):
                    self.manager.run(result["app_id"], ["one argument", "$(no shell)"])
                execute.assert_called_once()
                program, arguments, env = execute.call_args[0]
                self.assertEqual((program, arguments), (path, [str(path)] + expected + ["one argument", "$(no shell)"]))
                self.assertFalse({"NO_CLEANUP", "TARGET_APPIMAGE", "APPIMAGE_EXTRACT_AND_RUN"}.intersection(env))
                if not fuse:
                    parent = pathlib.Path(env["TMPDIR"])
                    self.assertEqual(parent, self.manager.target_dir / ".runtime")
                    self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o700)

    def test_private_extraction_permissions_and_umask_restoration_on_failure(self):
        result = self.install()
        masks = []
        def probe(_file, _argv, env):
            folder = pathlib.Path(env["TMPDIR"]) / "runtime-generated"
            folder.mkdir(mode=0o755)
            masks.append(stat.S_IMODE(folder.stat().st_mode))
            raise OSError("synthetic failure")
        before = os.umask(0o022)
        try:
            with mock.patch.object(self.module.platform, "system", return_value="Linux"), \
                    mock.patch.object(self.manager, "fuse_ready", return_value=False), \
                    mock.patch.object(os, "execve", side_effect=probe):
                self.assertFalse(self.manager.run(result["app_id"])["ok"])
                self.assertEqual(os.umask(0o022), 0o022)
                self.assertEqual(masks, [0o700])
        finally:
            os.umask(before)

    def test_external_or_public_extraction_base_never_executes_or_repairs_in_place(self):
        result = self.install()
        private = self.manager.target_dir / ".runtime"
        private.mkdir(mode=0o755)
        private.chmod(0o755)
        with mock.patch.object(self.module.platform, "system", return_value="Linux"), \
                mock.patch.object(self.manager, "fuse_ready", return_value=False), \
                mock.patch.object(os, "execve") as execute:
            self.assertEqual(self.manager.run(result["app_id"])["state"], "unsafe_path")
            self.assertEqual(stat.S_IMODE(private.stat().st_mode), 0o755)
            private.rename(self.root / "unrelated")
            private.symlink_to(self.root / "unrelated")
            self.assertEqual(self.manager.run(result["app_id"])["state"], "unsafe_path")
            execute.assert_not_called()

    def test_legacy_id_upgrade_preserves_launcher_filename(self):
        digest = self.preview()
        legacy_id = digest[:12]
        self.manager.target_dir.mkdir(parents=True)
        self.manager.desktop_dir.mkdir(parents=True)
        target = self.manager.target_dir / ("Example-" + legacy_id + ".AppImage")
        target.write_bytes(self.source.read_bytes())
        target.chmod(0o700)
        desktop = self.manager._desktop(legacy_id)
        desktop.write_text("[Desktop Entry]\nType=Application\nName=Example\nComment=User-installed AppImage\n"
                           "Exec=/usr/local/bin/ming-appimage-run " + str(target).replace(" ", "\\ ") + "\n"
                           "Icon=application-x-executable\nTerminal=false\nCategories=Utility;\nStartupNotify=true\n")
        listed = self.manager.list_installed()["apps"]
        self.assertEqual(1, len(listed))
        self.assertTrue(listed[0]["legacy"], listed)
        source2 = self.version2()
        previous = desktop.read_bytes()
        with mock.patch.object(self.manager, "_ensure_desktop", side_effect=OSError("disk full")):
            failure = self.manager.install(source2, self.preview(source2), legacy_id)
        self.assertFalse(failure["ok"])
        self.assertEqual(previous, desktop.read_bytes())
        self.assertTrue(target.exists())
        result = self.manager.install(source2, self.preview(source2), legacy_id)
        self.assertTrue(result["ok"], result)
        self.assertEqual(str(desktop), result["desktop_file"])
        self.assertFalse(target.exists())
        self.assertIn("ming-appimage-installer run " + legacy_id, desktop.read_text())
        self.assertTrue(self.manager.remove(legacy_id)["ok"])


if __name__ == "__main__":
    unittest.main()
