"""Offline installation, mask and disappearance tests, all under temporary XDG roots."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ming_shell import dock_model, launcher_model as model


class RegistryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.user, self.system = (self.root / key / "applications" for key in ("user", "system"))
        self.user.mkdir(parents=True)
        self.system.mkdir(parents=True)
        self.dirs = [str(self.user), str(self.system)]
        self.command = self.root / "application"
        self.command.write_text("#!/bin/sh\nexit 0\n")
        self.command.chmod(0o755)

    def install(self, key, extra="", command=None, user=False):
        file = (self.user if user else self.system) / (key + ".desktop")
        file.write_text("[Desktop Entry]\nType=Application\nName=Demo\nIcon=demo\nExec=%s %%U\n%s" %
                        (command or self.command, extra), encoding="utf-8")
        return file

    def test_export_order_ming_localization_categories_and_keywords(self):
        paths = model.catalog_dirs({"XDG_DATA_HOME": str(self.user.parent),
                                    "XDG_DATA_DIRS": "relative:" + str(self.system.parent)}, "/ignored")
        self.assertEqual(paths, self.dirs + [str(self.user.parent / "flatpak/exports/share/applications"),
                                           "/var/lib/flatpak/exports/share/applications"])
        file = self.install("net.test.Export", "Name[zh_CN]=办公\nCategories=Office;Utility;\n"
                            "Keywords=test;\nKeywords[zh_CN]=文稿;资料;\n[Desktop Action Run]\nName=忽略\n")
        exported = Path(paths[2]) / file.name
        exported.parent.mkdir(parents=True)
        exported.symlink_to(file.rename(self.root / file.name))
        items = model.installed_entries(paths[:3])
        self.assertEqual(len(items), 1)
        for term in ("Demo", "办公", "test", "文稿", "资料"):
            app, = model.build_apps(items, query=term)
            self.assertEqual((app.name, app.app_id, app.category), ("办公", "net.test.Export", "办公学习"))
            self.assertEqual(app.desktop_file, str(exported))
        self.assertFalse(model.build_apps(items, query="忽略"))
        self.assertIsNotNone(model.current_entry(app, paths[:3]))
        exported.unlink()
        self.assertIsNone(model.current_entry(app, paths[:3]))

    def test_revalidate_single_id_before_activation(self):
        path = self.install("ming-music", "TryExec=" + str(self.command))
        app, = model.build_apps(model.installed_entries(self.dirs))
        with patch.object(os, "listdir", side_effect=AssertionError("full directory rescan")):
            self.assertIsNotNone(model.current_entry(app, self.dirs))
            mask = self.install("ming-music", "Hidden=true", user=True)
            self.assertIsNone(model.current_entry(app, self.dirs))
            mask.unlink()
            self.command.chmod(0o644)
            self.assertIsNone(model.current_entry(app, self.dirs))
            self.command.chmod(0o755)
            self.install("ming-music", "TryExec=" + str(self.command) + "\nPath=/tmp")
            self.assertIsNone(model.current_entry(app, self.dirs))
            self.install("ming-music", command=str(self.command) + " --changed")
            self.assertIsNone(model.current_entry(app, self.dirs))
            path.unlink()
            self.assertIsNone(model.current_entry(app, self.dirs))

    def test_real_launcher_aliases_and_distinct_window_classes(self):
        apps = Path(__file__).resolve().parents[3] / "apps"
        dirs = [str(apps / name) for name in ("ming-calculator", "ming-checksum", "ming-backup",
                                               "papyrus", "ming-music/ming", "ming-browser")]
        entries = model.scan_entries(dirs)
        for stem in ("ming-calculator", "ming-checksum", "ming-backup", "ming-migrate"):
            expected = model.derive_app_id(stem)
            self.assertEqual(dock_model.resolve_app(stem, stem.capitalize(), entries), expected)
        for stem, term in (("ming-music", "歌单"), ("ming-browser", "网页"), ("papyrus-workbench", "表格")):
            self.assertEqual(model.build_apps(entries, query=term)[0].app_id, model.derive_app_id(stem))

    def test_helpers_missing_dependencies_masks_and_non_regular_files(self):
        self.install("valid")
        for key in ("papyrus-sca-account", "ming-local-deb", "settings:bad"):
            self.install(key)
        for i, value in enumerate(("NoDisplay=true", "Hidden=true", "OnlyShowIn=Elsewhere;",
                                   "NotShowIn=Ming;", "Terminal=true", "TryExec=/not-installed")):
            self.install("bad%d" % i, value)
        (self.user / "untyped.desktop").write_text("[Desktop Entry]\nName=Bad\nExec=/bin/true\n")
        self.install("missing", command="/no/such/command")
        self.install("relative", command="./unexpected")
        self.install("masked")
        self.install("masked", "Hidden=true", user=True)
        self.install("oversize", "#" * (256 * 1024))
        os.mkfifo(str(self.user / "named-pipe.desktop"))
        (self.user / "not-a-file.desktop").mkdir()
        (self.user / "invalid.desktop").write_bytes(b"\xff")
        (self.user / "partial.desktop").write_text("[Desktop Entry]\nExec=/bin/true\n")
        self.assertEqual([e.app_id for e in model.installed_entries(self.dirs)], ["valid"])


if __name__ == "__main__":
    unittest.main()
