import importlib.util
import pathlib
import tempfile
import unittest


class CanonicalTempDirectory(tempfile.TemporaryDirectory):
    """A TemporaryDirectory whose name is already fully resolved.

    The icon resolver resolves absolute candidates before the theme fallback, so
    on a host where the temp root sits behind a symlink (macOS: /var ->
    /private/var) an unresolved temp path never matches the resolved candidate.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = str(pathlib.Path(self.name).resolve())


ROOT = pathlib.Path(__file__).resolve().parents[1]
APPS = (ROOT / "modules" / "02_apps.sh").read_text(encoding="utf-8")
DESKTOP = (ROOT / "modules" / "03_desktop.sh").read_text(encoding="utf-8")
BUILD = (ROOT / "build_onion_os.sh").read_text(encoding="utf-8")
COMMON_PATH = ROOT / "assets" / "ming-shell-common.py"
APPIMAGE_PATH = ROOT / "assets" / "ming-appimage-installer.py"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FirefoxDefaultContracts(unittest.TestCase):
    def test_firefox_esr_is_the_only_ming_browser_runtime_and_default_launcher(self):
        self.assertIn("install_firefox_esr()", APPS)
        self.assertIn("        firefox-esr \\", APPS)
        self.assertIn("/usr/local/bin/ming-firefox", APPS)
        self.assertIn("x-scheme-handler/https=ming-firefox.desktop", APPS)
        self.assertNotIn("packages.microsoft.com/repos/edge", APPS)
        self.assertIn("ming-firefox.dockitem", DESKTOP)
        self.assertNotIn("ming-edge.dockitem", DESKTOP)
        self.assertIn("ming-firefox.desktop", BUILD)
        self.assertIn("usr/bin/firefox-esr", BUILD)
        self.assertNotIn("microsoft-edge-stable", BUILD)


class AppImageInstallerContracts(unittest.TestCase):
    @staticmethod
    def structural_type2(installer, path):
        # Structural ELF + SquashFS fixture, used for parser and copy tests only.
        ident = b"\x7fELF\x02\x01\x01\x00AI\x02" + b"\x00" * 5
        runtime_size = 192
        header = installer.ELF_HEADER.pack(ident, 2, 62, 1, 0x400080, 64, 128,
                                           0, 64, 56, 1, 64, 1, 0)
        program = installer.PROGRAM_HEADER.pack(1, 5, 0, 0x400000, 0, runtime_size, runtime_size, 4096)
        superblock = installer.SQUASHFS_HEADER.pack(
            0x73717368, 1, 0, 4096, 0, 1, 12, 0, 1, 4, 0,
            0, 160, 150, 2**64 - 1, 96, 120, 2**64 - 1, 2**64 - 1)
        path.write_bytes((header + program).ljust(runtime_size, b"\x00") + superblock + b"\x00" * 64)

    def test_user_appimage_install_creates_a_user_owned_desktop_launcher(self):
        installer = load_module("ming_appimage_installer", APPIMAGE_PATH)
        with CanonicalTempDirectory() as directory:
            root = pathlib.Path(directory)
            source = root / "Example.AppImage"
            self.structural_type2(installer, source)
            manager = installer.AppImageInstaller(home=root / "home", uid_getter=lambda: 1000, architecture="amd64")
            preview = manager.inspect(source)
            self.assertTrue(preview["ok"], preview)
            result = manager.install(source, preview["sha256"])

            self.assertTrue(result["ok"], result)
            target = pathlib.Path(result["installed_file"])
            launcher = pathlib.Path(result["desktop_file"])
            self.assertTrue(target.is_file())
            self.assertEqual(source.read_bytes(), target.read_bytes())
            self.assertTrue(target.stat().st_mode & 0o100)
            self.assertTrue(launcher.is_file())
            desktop = launcher.read_text(encoding="utf-8")
            self.assertIn("Exec=/usr/local/bin/ming-appimage-installer run ", desktop)
            self.assertIn(result["app_id"], desktop)
            self.assertIn("Icon=application-x-executable", desktop)

    def test_appimage_validation_requires_type2_header_program_and_squashfs(self):
        installer = load_module("ming_appimage_installer_header", APPIMAGE_PATH)
        source_code = APPIMAGE_PATH.read_text(encoding="utf-8")
        self.assertIn('APPIMAGE_MAGIC = b"AI\\x02"', source_code)
        self.assertIn("handle.read(APPIMAGE_HEADER_SIZE)", source_code)
        self.assertNotIn("resolved.read_bytes()", source_code)
        with CanonicalTempDirectory() as directory:
            root = pathlib.Path(directory)
            source = root / "HeaderOnly.AppImage"
            source.write_bytes(b"\x7fELF\x02\x01\x01\x00AI\x02" + b"\x00" * 5 + b"\x02\x00\x3e\x00")
            manager = installer.AppImageInstaller(home=root / "home", uid_getter=lambda: 1000, architecture="amd64")
            self.assertFalse(manager.inspect(source)["ok"])
            self.assertFalse((root / "home").exists())

    def test_appimage_installer_rejects_an_elf_without_the_appimage_magic(self):
        installer = load_module("ming_appimage_installer_magic", APPIMAGE_PATH)
        with CanonicalTempDirectory() as directory:
            root = pathlib.Path(directory)
            source = root / "NotAnAppImage.AppImage"
            self.structural_type2(installer, source)
            data = bytearray(source.read_bytes())
            data[8:11] = b"BAD"
            source.write_bytes(data)
            result = installer.AppImageInstaller(home=root / "home", uid_getter=lambda: 1000, architecture="amd64").inspect(source)
            self.assertFalse(result["ok"])
            self.assertEqual("validation_failed", result["state"])
            self.assertIn("AppImage", result["error"])

    def test_appimage_install_reports_extract_and_run_fallback_without_fuse(self):
        installer = load_module("ming_appimage_installer_fallback", APPIMAGE_PATH)
        with CanonicalTempDirectory() as directory:
            root = pathlib.Path(directory)
            source = root / "Fallback.AppImage"
            self.structural_type2(installer, source)
            manager = installer.AppImageInstaller(home=root / "home", uid_getter=lambda: 1000, architecture="amd64")
            result = manager.install(source, manager.inspect(source)["sha256"])
            self.assertTrue(result["ok"], result)
            self.assertIn(result["run_mode"], {"direct", "extract-and-run"})
            if not result["fuse_ready"]:
                self.assertEqual("extract-and-run", result["run_mode"])

    def test_appimage_installer_refuses_root_and_wrong_architecture_without_copying(self):
        installer = load_module("ming_appimage_installer_root", APPIMAGE_PATH)
        with CanonicalTempDirectory() as directory:
            root = pathlib.Path(directory)
            source = root / "Bad.AppImage"
            self.structural_type2(installer, source)
            home = root / "home"
            result = installer.AppImageInstaller(home=home, uid_getter=lambda: 0, architecture="amd64").inspect(source)
            self.assertFalse(result["ok"])
            self.assertEqual("permission_denied", result["state"])
            result = installer.AppImageInstaller(home=home, uid_getter=lambda: 1000, architecture="arm64").inspect(source)
            self.assertFalse(result["ok"])
            self.assertEqual("wrong_architecture", result["state"])
            self.assertFalse(home.exists())


class SharedIconResolverContracts(unittest.TestCase):
    def test_resolves_absolute_and_desktop_relative_icon_paths_before_theme_fallback(self):
        common = load_module("ming_shell_common_icons", COMMON_PATH)
        with CanonicalTempDirectory() as directory:
            root = pathlib.Path(directory)
            desktop_dir = root / "applications"
            desktop_dir.mkdir()
            desktop = desktop_dir / "sample.desktop"
            desktop.write_text("[Desktop Entry]\nName=Sample\n", encoding="utf-8")
            absolute = root / "absolute.png"
            absolute.write_bytes(b"png")
            relative = desktop_dir / "icons" / "sample.svg"
            relative.parent.mkdir()
            relative.write_text("svg", encoding="utf-8")

            self.assertEqual(str(absolute), common.resolve_icon_path(str(absolute), desktop))
            self.assertEqual(str(relative), common.resolve_icon_path("icons/sample.svg", desktop))
            self.assertIsNone(common.resolve_icon_path("network-workgroup", desktop))


if __name__ == "__main__":
    unittest.main()
