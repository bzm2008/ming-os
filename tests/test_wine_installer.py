import importlib.util
import json
import pathlib
import tempfile
import unittest
from unittest import mock

def _unlink_if_exists(path):
    """Python 3.6 compatible _unlink_if_exists(Path).

    Removes file at path; silently ignores FileNotFoundError.
    Other OSError exceptions (permissions, I/O errors) are propagated.
    """
    try:
        path.unlink()
    except FileNotFoundError:
        pass


ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "ming_wine_installer", ROOT / "assets" / "ming-wine-installer.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def fixture_pe(machine=0x8664, flags=2, subsystem=2):
    """Structurally complete, non-running test data with one empty code section."""
    raw = bytearray(1024)
    raw[:2] = b"MZ"
    raw[60:64] = (128).to_bytes(4, "little")
    raw[128:132] = b"PE\0\0"
    for offset, value in ((132, machine), (134, 1), (148, 240), (150, flags),
                          (152, 0x10B if machine == 0x14C else 0x20B), (220, subsystem)):
        raw[offset:offset + 2] = value.to_bytes(2, "little")
    for offset, value in ((168, 4096), (212, 512), (404, 4096), (408, 512),
                          (412, 512), (428, 0x60000020)):
        raw[offset:offset + 4] = value.to_bytes(4, "little")
    return bytes(raw)


class WineInstallerTests(unittest.TestCase):
    def test_runtime_requires_wine_without_invoking_wineboot_in_default_prefix(self):
        calls = []

        def runner(command, timeout=20, env=None):
            calls.append(tuple(command))
            if tuple(command) == ("wine", "--version"):
                return 0, "wine-9.0\n", ""
            if tuple(command) == ("wineboot", "--help"):
                return 0, "usage", ""
            return 1, "", "missing"

        result = MODULE.WineInstaller(
            runner=runner, executable=lambda name: "/usr/bin/" + name if name == "wineboot" else None
        ).detect_runtime()
        self.assertTrue(result["ok"])
        self.assertEqual(["wine", "--version"], list(calls[0]))
        self.assertEqual([("wine", "--version")], calls)

    def test_prefix_uses_per_application_apps_directory_and_metadata_path(self):
        with tempfile.TemporaryDirectory() as directory:
            installer = MODULE.WineInstaller(home=directory)
            prefix = installer.prefix_for("Contoso Office.exe")
            self.assertEqual("prefix", prefix.name)
            self.assertTrue(prefix.parent.name.startswith("Contoso-Office-"))
            self.assertEqual(pathlib.Path(directory) / ".local/share/ming-wine/apps" / prefix.parent.name / "prefix", prefix)
            self.assertEqual(prefix.parent / "metadata.json", installer.metadata_for("Contoso Office.exe"))

    def test_sanitized_name_collisions_get_distinct_application_ids(self):
        installer = MODULE.WineInstaller(home="C:/Users/example")
        self.assertNotEqual(installer.app_id("foo bar.exe"), installer.app_id("foo@bar.exe"))

    def test_replacing_an_existing_source_path_with_different_content_is_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source = root / "sample.exe"
            source.write_bytes(fixture_pe() + b"first")

            def runner(command, timeout=20, env=None):
                if len(command) > 1 and command[0] == "wine" and str(command[1]).lower().endswith(".exe"):
                    target = pathlib.Path(env["WINEPREFIX"]) / "drive_c/Program Files/Sample/sample.exe"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(fixture_pe())
                return 0, "", ""

            installer = MODULE.WineInstaller(home=root / "home", runner=runner)
            self.assertTrue(installer.install(source)["ok"])
            source.write_bytes(fixture_pe() + b"second")
            result = installer.install(source)
            self.assertFalse(result["ok"])
            self.assertEqual("source_conflict", result["state"])

    def test_install_msi_uses_wine_msiexec_and_writes_metadata_and_jsonl(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source = root / "sample.msi"
            source.write_bytes(bytes.fromhex("d0cf11e0a1b11ae1") + bytes(504))
            calls = []

            def runner(command, timeout=20, env=None):
                calls.append((tuple(command), env))
                if tuple(command)[:3] == ("wine", "msiexec", "/i"):
                    target = pathlib.Path(env["WINEPREFIX"]) / "drive_c/Program Files/Sample/sample.exe"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(fixture_pe())
                return 0, "installed", ""

            installer = MODULE.WineInstaller(home=root / "home", runner=runner)
            with mock.patch.object(MODULE, "_msi_info", return_value=("win64", ["wine64", "msiexec"], [])):
                result = installer.install(source)
            self.assertTrue(result["ok"])
            install_call = next(item for item in calls if item[0][:3] == ("wine", "msiexec", "/i"))
            self.assertTrue(install_call[0][3].endswith("installer.msi"))
            self.assertIn(".local", install_call[0][3])
            self.assertEqual(str(installer.prefix_for(source)), install_call[1]["WINEPREFIX"])
            metadata = json.loads(installer.metadata_for(source).read_text(encoding="utf-8"))
            self.assertEqual("installed", metadata["state"])
            self.assertTrue(metadata["launch_target"].replace("\\", "/").endswith("Sample/sample.exe"))
            events = [json.loads(line) for line in installer.log_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual("install", events[-1]["action"])

    def test_managed_install_uses_catalog_app_id_and_declared_launch_target(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source = root / "downloaded-artifact.exe"
            source.write_bytes(fixture_pe())
            managed_id = "notepad-plus-plus-wine"
            declared_target = "drive_c/Program Files/Notepad++/notepad++.exe"

            def runner(command, timeout=20, env=None):
                if len(command) > 1 and command[0] == "wine" and str(command[1]).lower().endswith(".exe"):
                    target = pathlib.Path(env["WINEPREFIX"]) / declared_target
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(fixture_pe())
                return 0, "", ""

            installer = MODULE.WineInstaller(home=root / "home", runner=runner)
            result = installer.install_managed(
                source, managed_id, declared_target, "Notepad++（Wine）")

            self.assertTrue(result["ok"])
            self.assertEqual(managed_id, result["app_id"])
            metadata_path = root / "home/.local/share/ming-wine/apps" / managed_id / "metadata.json"
            self.assertTrue(metadata_path.is_file())
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            self.assertEqual(managed_id, metadata["app_id"])
            self.assertTrue(metadata["launch_target"].replace("\\", "/").endswith("Notepad++/notepad++.exe"))
            self.assertFalse((root / "home/.local/share/ming-wine/apps/downloaded-artifact").exists())

    def test_managed_install_rejects_missing_declared_launch_target(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source = root / "downloaded-artifact.exe"
            source.write_bytes(fixture_pe())

            installer = MODULE.WineInstaller(
                home=root / "home", runner=lambda *args, **kwargs: (0, "", ""))
            result = installer.install_managed(
                source, "managed-app", "drive_c/Program Files/Missing/app.exe", "Managed App")

            self.assertFalse(result["ok"])
            self.assertEqual("installed_needs_launcher", result["state"])
            metadata = json.loads(
                (root / "home/.local/share/ming-wine/apps/managed-app/metadata.json").read_text(
                    encoding="utf-8"))
            self.assertEqual("managed-app", metadata["app_id"])

    def test_managed_install_persists_refresh_warning_in_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source = root / "downloaded-artifact.exe"
            source.write_bytes(fixture_pe())
            declared_target = "drive_c/Program Files/Managed/managed.exe"

            def runner(command, timeout=20, env=None):
                if len(command) > 1 and command[0] == "wine" and str(command[1]).lower().endswith(".exe"):
                    target = pathlib.Path(env["WINEPREFIX"]) / declared_target
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(fixture_pe())
                return 0, "", ""

            installer = MODULE.WineInstaller(home=root / "home", runner=runner)
            installer._refresh_desktop = lambda: False
            result = installer.install_managed(
                source, "managed-app", declared_target, "Managed App")

            self.assertTrue(result["ok"])
            self.assertEqual("installed_with_refresh_warning", result["state"])
            metadata = json.loads(
                (root / "home/.local/share/ming-wine/apps/managed-app/metadata.json").read_text(
                    encoding="utf-8"))
            self.assertEqual("installed_with_refresh_warning", metadata["state"])

    def test_install_rejects_symlink_and_shell_like_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source = root / "payload.exe"
            source.write_bytes(fixture_pe())
            link = root / "link.exe"
            try:
                link.symlink_to(source)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            installer = MODULE.WineInstaller(home=root / "home", runner=lambda *args, **kwargs: (0, "", ""))
            result = installer.install(link)
            self.assertFalse(result["ok"])
            self.assertEqual("validation_failed", result["state"])
            self.assertFalse(installer.install("sh -c evil.exe")["ok"])

    def test_32_bit_pe_uses_win32_prefix_and_requires_wine32(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source = root / "legacy.exe"
            source.write_bytes(fixture_pe(machine=0x14C))
            def runner(command, timeout=20, env=None):
                if len(command) > 1 and command[0] == "wine" and str(command[1]).lower().endswith(".exe"):
                    target = pathlib.Path(env["WINEPREFIX"]) / "drive_c/Program Files/Legacy/legacy.exe"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(fixture_pe())
                return 0, "", ""

            installer = MODULE.WineInstaller(
                home=root / "home", runner=runner,
                executable=lambda name: "/usr/bin/" + name if name in {"wineboot", "wine32"} else None,
            )
            result = installer.install(source)
            self.assertEqual("win32", result["architecture"])
            self.assertEqual("win32", result["metadata"]["architecture"])

    def test_managed_32_bit_install_fails_before_creating_prefix_without_wine32(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source = root / "legacy.exe"
            source.write_bytes(fixture_pe(machine=0x14C))
            installer = MODULE.WineInstaller(
                home=root / "home", runner=lambda *_args, **_kwargs: (0, "", ""),
                executable=lambda name: "/usr/bin/" + name if name == "wineboot" else None,
            )

            result = installer.install_managed(
                source, "legacy-managed", "drive_c/Legacy/legacy.exe", "Legacy")

            self.assertFalse(result["ok"])
            self.assertEqual("runtime_32_unavailable", result["state"])
            self.assertFalse((root / "home/.local/share/ming-wine/apps/legacy-managed").exists())

    def test_managed_install_rejects_symlinked_application_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source = root / "managed.exe"
            source.write_bytes(fixture_pe())
            apps_root = root / "home/.local/share/ming-wine/apps"
            apps_root.mkdir(parents=True)
            outside = root / "outside"
            outside.mkdir()
            app_dir = apps_root / "managed-app"
            try:
                app_dir.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")

            installer = MODULE.WineInstaller(
                home=root / "home", runner=lambda *_args, **_kwargs: (0, "", ""))
            result = installer.install_managed(
                source, "managed-app", "drive_c/Managed/managed.exe", "Managed")

            self.assertFalse(result["ok"])
            self.assertEqual("path_security_failed", result["state"])
            self.assertFalse((outside / "metadata.json").exists())

    def test_local_install_rejects_symlinked_application_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            home = root / "home"
            source = root / "managed.exe"
            source.write_bytes(fixture_pe())
            installer = MODULE.WineInstaller(
                home=home, runner=lambda *_args, **_kwargs: (0, "", ""))
            apps_root = home / ".local/share/ming-wine/apps"
            apps_root.mkdir(parents=True)
            outside = root / "outside"
            outside.mkdir()
            app_dir = apps_root / installer.app_id(source)
            try:
                app_dir.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")

            result = installer.install(source)

            self.assertFalse(result["ok"])
            self.assertEqual("path_security_failed", result["state"])
            self.assertFalse((outside / "source").exists())
            self.assertFalse((outside / "prefix").exists())

    def test_local_install_rejects_symlinked_prefix_before_wine_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            home = root / "home"
            source = root / "managed.exe"
            source.write_bytes(fixture_pe())
            installer = MODULE.WineInstaller(
                home=home, runner=lambda *_args, **_kwargs: (0, "", ""))
            app_dir = installer.app_dir_for(source)
            (app_dir / "source").mkdir(parents=True)
            outside = root / "outside"
            outside.mkdir()
            try:
                (app_dir / "prefix").symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")

            result = installer.install(source)

            self.assertFalse(result["ok"])
            self.assertEqual("path_security_failed", result["state"])
            self.assertFalse((outside / "drive_c").exists())


    def test_uninstall_removes_only_the_application_prefix_and_desktop_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source = root / "sample.exe"
            source.write_bytes(fixture_pe())
            calls = []

            def runner(command, timeout=20, env=None):
                calls.append((tuple(command), env))
                if len(command) > 1 and command[0] == "wine" and str(command[1]).lower().endswith(".exe"):
                    target = pathlib.Path(env["WINEPREFIX"]) / "drive_c/Program Files/Sample/sample.exe"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(fixture_pe())
                if tuple(command)[:2] == ("wine", "uninstaller"):
                    target = pathlib.Path(env["WINEPREFIX"]) / "drive_c/Program Files/Sample/sample.exe"
                    _unlink_if_exists(target)
                return 0, "ok", ""

            installer = MODULE.WineInstaller(home=root / "home", runner=runner)
            installed = installer.install(source)
            entry = pathlib.Path(installed["desktop_file"])
            self.assertTrue(entry.is_file())
            result = installer.uninstall(source)
            self.assertTrue(result["ok"])
            self.assertFalse(installer.prefix_for(source).parent.exists())
            self.assertTrue((pathlib.Path(result["recovery"]) / "prefix").is_dir())
            self.assertFalse(entry.exists())

    def test_visible_desktop_entry_uses_ming_launch_proxy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            source = root / "sample.exe"
            source.write_bytes(fixture_pe())

            def runner(command, timeout=20, env=None):
                if len(command) > 1 and command[0] == "wine" and str(command[1]).lower().endswith(".exe"):
                    target = pathlib.Path(env["WINEPREFIX"]) / "drive_c/Program Files/Sample/sample.exe"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(fixture_pe())
                return 0, "", ""

            installer = MODULE.WineInstaller(home=root / "home", runner=runner)
            with mock.patch.object(MODULE.os, "access", return_value=True):
                result = installer.install(source)
            self.assertTrue(result["ok"])
            text = pathlib.Path(result["desktop_file"]).read_text(encoding="utf-8")
            self.assertIn("/usr/local/bin/ming-launch", text)
            target = root / "home/.local/share/ming-wine/targets"
            target_file = next(target.glob("*.desktop"))
            target_text = target_file.read_text(encoding="utf-8")
            self.assertIn("ming-wine-installer run", target_text)
            launch_spec = importlib.util.spec_from_file_location(
                "ming_launch_for_wine_entry", ROOT / "assets/ming-launch.py"
            )
            launch = importlib.util.module_from_spec(launch_spec)
            launch_spec.loader.exec_module(launch)
            request = launch.request_from_desktop_file(
                str(target_file), "desktop", allowed_dirs=(target,)
            )
            self.assertEqual("argv", request.mode)
            self.assertIn("ming-wine-installer", request.argv[0])

    def test_launch_requires_a_stable_wine_process(self):
        class FakeProcess:
            pid = 4321

            def __init__(self, values):
                self.values = iter(values)

            def poll(self):
                return next(self.values, None)

        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            app_dir = root / ".local/share/ming-wine/apps/demo"
            prefix = app_dir / "prefix"
            target = prefix / "drive_c/Program Files/Demo/demo.exe"
            target.parent.mkdir(parents=True)
            target.write_bytes(fixture_pe())
            (app_dir / "metadata.json").write_text(json.dumps({
                "app_id": "demo", "state": "installed", "launch_target": str(target),
                "architecture": "win64",
            }), encoding="utf-8")

            stable = MODULE.WineInstaller(
                home=root, spawner=lambda *args, **kwargs: FakeProcess([None] * 8),
                sleeper=lambda _seconds: None,
            ).launch("demo")
            self.assertTrue(stable["ok"])
            self.assertEqual("started", stable["state"])

            fast_exit = MODULE.WineInstaller(
                home=root, spawner=lambda *args, **kwargs: FakeProcess([9]),
                sleeper=lambda _seconds: None,
            ).launch("demo")
            self.assertFalse(fast_exit["ok"])
            self.assertEqual("launch_failed", fast_exit["state"])

    def test_launch_rejects_target_outside_its_prefix(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            app_dir = root / ".local/share/ming-wine/apps/demo"
            (app_dir / "prefix").mkdir(parents=True)
            outside = root / "outside.exe"
            outside.write_bytes(b"MZ")
            (app_dir / "metadata.json").write_text(json.dumps({
                "app_id": "demo", "state": "installed", "launch_target": str(outside),
                "architecture": "win64",
            }), encoding="utf-8")
            result = MODULE.WineInstaller(home=root).launch("demo")
            self.assertFalse(result["ok"])
            self.assertEqual("launch_target_invalid", result["state"])

    def test_launch_rejects_symlinked_intermediate_prefix_component(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            app_dir = root / ".local/share/ming-wine/apps/demo"
            prefix = app_dir / "prefix"
            prefix.mkdir(parents=True)
            outside = root / "outside"
            outside.mkdir()
            try:
                (prefix / "drive_c").symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")
            target = prefix / "drive_c/Program Files/Demo/demo.exe"
            (outside / "Program Files/Demo").mkdir(parents=True)
            (outside / "Program Files/Demo/demo.exe").write_bytes(b"MZ")
            (app_dir / "metadata.json").write_text(json.dumps({
                "app_id": "demo", "state": "installed", "launch_target": str(target),
                "architecture": "win64",
            }), encoding="utf-8")

            result = MODULE.WineInstaller(home=root).launch("demo")

            self.assertFalse(result["ok"])
            self.assertEqual("launch_target_invalid", result["state"])

    def test_launch_rejects_symlinked_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            app_dir = root / ".local/share/ming-wine/apps/demo"
            prefix = app_dir / "prefix"
            target = prefix / "drive_c/Program Files/Demo/demo.exe"
            target.parent.mkdir(parents=True)
            target.write_bytes(fixture_pe())
            outside = root / "metadata.json"
            outside.write_text(json.dumps({
                "app_id": "demo", "state": "installed", "launch_target": str(target),
                "architecture": "win64",
            }), encoding="utf-8")
            try:
                (app_dir / "metadata.json").symlink_to(outside)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks unavailable")

            result = MODULE.WineInstaller(home=root).launch("demo")

            self.assertFalse(result["ok"])
            self.assertEqual("not_installed", result["state"])

    def test_lab_options_apply_only_to_selected_application(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            app_dir = root / ".local/share/ming-wine/apps/demo"
            target = app_dir / "prefix/drive_c/Program Files/Demo/demo.exe"
            target.parent.mkdir(parents=True)
            target.write_bytes(fixture_pe())
            (app_dir / "metadata.json").write_text(json.dumps({
                "app_id": "demo", "state": "installed", "launch_target": str(target),
                "architecture": "win64",
            }), encoding="utf-8")
            lab = root / ".local/share/ming-wine/lab"
            lab.mkdir(parents=True)
            (lab / "demo.json").write_text(json.dumps({
                "dxvk": True, "proton": False, "game_mode": True, "verbose_logs": True,
            }), encoding="utf-8")
            calls = []
            installer = MODULE.WineInstaller(
                home=root, executable=lambda name: "/usr/bin/" + name,
                execer=lambda program, argv, env: calls.append((program, argv, env)),
            )
            result = installer.run_foreground("demo")
            self.assertTrue(result["ok"])
            self.assertEqual("/usr/bin/gamemoderun", calls[0][0])
            self.assertEqual("dxgi,d3d11=n,b", calls[0][2]["WINEDLLOVERRIDES"])
            self.assertIn("+timestamp", calls[0][2]["WINEDEBUG"])


class WindowsReviewTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name).resolve()
        self.source = self.root / "Sample.exe"
        self.source.write_bytes(fixture_pe())
        self.runner = mock.Mock(return_value=(0, "wine", ""))
        self.installer = MODULE.WineInstaller(home=self.root / "home", runner=self.runner)

    def test_unknown_or_non_application_never_reaches_wine(self):
        invalid = (b"MZ", b"MSI", b"not a Windows file", fixture_pe(machine=0xAA64),
                   fixture_pe(subsystem=1), fixture_pe(flags=0x2002), fixture_pe(flags=0x1002),
                   fixture_pe(flags=0), fixture_pe()[:-1])
        for payload in invalid:
            with self.subTest(size=len(payload)):
                self.source.write_bytes(payload)
                self.assertFalse(self.installer.inspect(self.source)["ok"])
                self.assertFalse(self.installer.install(self.source)["ok"])
        self.runner.assert_not_called()
        self.assertFalse(self.installer.root.exists())

    def test_review_records_static_imports_without_launching_anything(self):
        raw = bytearray(fixture_pe())
        for offset, number in ((260, 2), (272, 4096), (276, 40), (524, 4224)):
            raw[offset:offset + 4] = number.to_bytes(4, "little")
        raw[640:654] = b"VCRUNTIME.DLL\0"
        self.source.write_bytes(raw)
        review = self.installer.inspect(self.source)
        self.assertEqual("win64", review["architecture"])
        self.assertEqual(["vcruntime.dll"], review["imports"])
        self.assertIn("Visual C++", review["requirements"])
        self.assertFalse(review["publisher_verified"])
        self.assertRegex(review["identity"], r"^[0-9a-f]{64}$")
        self.runner.assert_not_called()

    def test_same_name_and_contents_replaced_after_review_are_rejected(self):
        review = self.installer.inspect(self.source)
        other = self.root / "replacement.exe"
        other.write_bytes(self.source.read_bytes())
        other.replace(self.source)
        result = self.installer.install(self.source, reviewed=review["identity"])
        self.assertEqual("source_changed", result["state"])
        self.runner.assert_not_called()

    def test_change_during_handoff_preserves_previous_staged_object(self):
        review = self.installer.inspect(self.source)
        staged, digest = self.installer._stage_source(self.source, review)
        self.source.write_bytes(fixture_pe() + b"changed")
        with self.assertRaises(ValueError):
            self.installer._stage_source(self.source, review)
        self.assertEqual(digest, self.installer._sha256_file(staged))
        self.assertEqual(fixture_pe(), staged.read_bytes())
        self.assertEqual([], list(staged.parent.glob(".installer-*")))

    def test_msi_requires_real_database_and_unambiguous_platform(self):
        source = self.root / "setup.msi"
        source.write_bytes(fixture_pe())
        self.assertFalse(self.installer.inspect(source)["ok"])
        source.write_bytes(bytes.fromhex("d0cf11e0a1b11ae1") + bytes(504))

        def read(command, *, stdout, **kwargs):
            self.assertEqual(("/usr/bin/msiinfo",), command[:1])
            self.assertIn(command[1], ("tables", "suminfo"))
            self.assertFalse(kwargs["shell"])
            self.assertEqual("/proc/self/fd/%d" % kwargs["pass_fds"][0], command[2])
            stdout.write(tables if command[1] == "tables" else template)
            return mock.Mock(returncode=0)

        tables = b"Property\nDirectory\nComponent\nInstallExecuteSequence\n"
        with mock.patch.object(MODULE.os, "access", return_value=True), \
                mock.patch.object(MODULE.subprocess, "run", side_effect=read):
            for platform, expected in (("x64", "win64"), ("Intel", "win32"), ("Intel64", None),
                                       ("ARM64", None), ("Intel,x64", None), ("", None)):
                template = ("Template: %s;1033\n" % platform).encode()
                self.assertEqual(expected, self.installer.inspect(source).get("architecture"))
            tables = b"WordDocument\n"
            template = b"Template: x64;1033\n"
            self.assertFalse(self.installer.inspect(source)["ok"])
        self.runner.assert_not_called()

    def test_installed_entry_never_guesses_a_windows_system_binary(self):
        prefix = self.root / "prefix"
        for name in ("windows/system32/notepad.exe", "Program Files/Internet Explorer/iexplore.exe"):
            file = prefix / "drive_c" / name
            file.parent.mkdir(parents=True)
            file.write_bytes(fixture_pe())
        self.assertIsNone(self.installer._discover_launch_target(prefix))
        for name in ("demo.exe", "second.exe"):
            file = prefix / "drive_c/Program Files/Sample" / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(fixture_pe())
        self.assertIsNone(self.installer._discover_launch_target(prefix))

    def test_desktop_uses_fixed_program_and_id_when_legacy_broker_is_absent(self):
        with mock.patch.object(MODULE.os, "access", return_value=False):
            desktop = self.installer._write_desktop_by_id("demo", "Example\nExec=bad")
        entries = [line for line in desktop.read_text().splitlines() if line.startswith("Exec=")]
        self.assertEqual(["Exec=/usr/local/bin/ming-wine-installer run demo"], entries)

    def test_portable_exe_requires_review_and_only_adds_verified_copy(self):
        review = self.installer.inspect(self.source)
        self.assertFalse(self.installer.install(self.source, portable=True)["ok"])
        self.runner.assert_not_called()
        result = self.installer.install(self.source, reviewed=review["identity"], portable=True)
        self.assertTrue(result["ok"])
        target = pathlib.Path(result["metadata"]["launch_target"])
        self.assertEqual(self.source.read_bytes(), target.read_bytes())
        self.assertTrue(pathlib.Path(result["desktop_file"]).exists())
        self.assertTrue(result["metadata"]["portable"])
        self.assertFalse(any(str(c.args[0][-1]).endswith(".exe") for c in self.runner.call_args_list))
        target.write_bytes(fixture_pe() + b"changed")
        self.assertEqual("launch_target_invalid", self.installer.launch(result["app_id"])["state"])
        target.write_bytes(self.source.read_bytes())
        self.assertTrue(self.installer.uninstall(result["app_id"])["ok"])
        self.assertFalse(pathlib.Path(result["desktop_file"]).exists())
        self.assertTrue(self.source.is_file())

    def test_archive_keeps_whole_prefix_without_executing_vendor_uninstaller(self):
        review = self.installer.inspect(self.source)
        installed = self.installer.install(self.source, reviewed=review["identity"], portable=True)
        prefix = pathlib.Path(installed["prefix"])
        personal = prefix / "Documents" / "notes.txt"
        personal.parent.mkdir()
        personal.write_bytes(b"private fixture")
        self.runner.reset_mock()
        self.assertEqual([installed["app_id"]],
                         [row["app_id"] for row in self.installer.list_apps(verified=True)])
        result = self.installer.archive(installed["app_id"])
        self.assertTrue(result["ok"])
        self.assertEqual("archived", result["state"])
        self.assertEqual(b"private fixture", (pathlib.Path(result["recovery"]) /
                                              "prefix/Documents/notes.txt").read_bytes())
        self.assertFalse(pathlib.Path(installed["desktop_file"]).exists())
        self.assertFalse(prefix.exists())
        self.assertTrue(all(call.args[0][0] == "update-desktop-database"
                            for call in self.runner.call_args_list))

    def test_archive_rejects_unverified_receipt_without_executing_or_moving(self):
        root = self.installer.app_dir_for("fake")
        root.mkdir(parents=True)
        metadata = root / "metadata.json"
        metadata.write_text(json.dumps({"app_id": "fake", "state": "installed"}))
        self.assertFalse(self.installer.list_apps(verified=True))
        self.assertFalse(self.installer.archive("fake")["ok"])
        self.assertTrue(metadata.exists())
        self.runner.assert_not_called()

    def test_invalid_or_changed_input_never_launches_a_managed_installation(self):
        result = self.installer.install_managed(
            self.source, "test", "drive_c/Program Files/Test/test.exe", artifact_sha256="0" * 64)
        self.assertEqual("integrity_failed", result["state"])
        self.assertFalse(self.installer.prefix_for("test").exists())
        self.assertFalse(any(str(c.args[0][-1]).endswith(".exe") for c in self.runner.call_args_list))

    def test_privileged_sessions_never_run_windows_install_launch_or_removal(self):
        installer = MODULE.WineInstaller(home=self.root, runner=self.runner, uid_getter=lambda: 0)
        for method in (installer.install, installer.launch, installer.run_foreground, installer.uninstall):
            self.assertEqual("permission_denied", method(self.source)["state"])
        self.assertEqual("permission_denied", installer.install_managed(
            self.source, "test", "drive_c/Program Files/app.exe")["state"])
        self.runner.assert_not_called()

    def test_uninstall_without_usable_metadata_must_not_remove_any_app_data(self):
        prefix = self.installer.prefix_for("example")
        prefix.mkdir(parents=True)
        saved = prefix / "saved"
        saved.write_bytes(b"fixture")
        self.assertEqual("uninstall_unverified", self.installer.uninstall("example")["state"])
        self.assertEqual(b"fixture", saved.read_bytes())
        self.runner.assert_not_called()


if __name__ == "__main__":
    unittest.main()
