import importlib.util
import io
import json
import pathlib
import os
import stat
import subprocess
import tempfile
import unittest
from unittest import mock


class CanonicalTempDirectory(tempfile.TemporaryDirectory):
    """A TemporaryDirectory whose name is already fully resolved.

    PackageInstaller resolves the package path before it runs dpkg-deb, so on a
    host where the system temp root sits behind a symlink (macOS: /var ->
    /private/var) a raw temp path can never match the command the product
    actually runs, and every inspection would fail validation.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = str(pathlib.Path(self.name).resolve())


ROOT = pathlib.Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "assets" / "ming-package-installer.py"


def load_installer():
    spec = importlib.util.spec_from_file_location("ming_package_installer", INSTALLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeRunner:
    def __init__(self, responses):
        self.responses = responses
        self.commands = []

    def __call__(self, command, timeout=20):
        command = tuple(command)
        self.commands.append(command)
        response = self.responses.get(command, (1, "", "unexpected command"))
        return response.pop(0) if isinstance(response, list) else response


@unittest.skipUnless(os.name == "posix", "uses POSIX descriptor permissions")
class InstallerLogTests(unittest.TestCase):
    def setUp(self):
        temp = CanonicalTempDirectory()
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name)
        self.log = self.root / "installer.log"
        self.service = load_installer().PackageInstaller(log_path=self.log)

    def test_fresh_log_is_private_independent_of_session_permissions(self):
        for mode in (0, 0o002, 0o022, 0o077, 0o777):
            with self.subTest(mode=mode):
                path = self.root / ("journal-%03o" % mode)
                self.service.log_path = path
                old = os.umask(mode)
                try:
                    self.service._log("synthetic event")
                finally:
                    os.umask(old)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertEqual(path.stat().st_uid, os.geteuid())
                self.assertTrue(path.read_text().endswith("] synthetic event\n"))

    def test_existing_journal_is_tightened_without_losing_history(self):
        self.log.write_bytes(b"old record\n")
        self.log.chmod(0o664)
        before = self.log.stat()
        self.service._log("next record")
        self.assertEqual(stat.S_IMODE(self.log.stat().st_mode), 0o600)
        self.assertTrue(os.path.samestat(before, self.log.stat()))
        self.assertTrue(self.log.read_bytes().startswith(b"old record\n["))
        self.assertTrue(self.log.read_bytes().endswith(b"] next record\n"))

    def test_rejects_links_even_for_the_same_owner(self):
        target = self.root / "original"
        target.write_bytes(b"untouched")
        target.chmod(0o644)
        self.log.symlink_to(target)
        self.service._log("not allowed")
        self.service.log_path = self.root / "alias"
        os.link(target, self.service.log_path)
        self.service._log("not allowed")
        other = self.root / "through-parent-link"
        other.symlink_to(self.root, target_is_directory=True)
        self.service.log_path = other / "created.log"
        self.service._log("not allowed")
        self.assertFalse((self.root/"created.log").exists())
        self.assertEqual(stat.S_IMODE(target.stat().st_mode),0o644)
        self.assertEqual(target.read_bytes(),b"untouched")

    def test_refuses_special_files_and_untrusted_directories(self):
        os.mkfifo(self.log, 0o600)
        self.service._log("skip FIFO")
        self.assertTrue(stat.S_ISFIFO(self.log.stat().st_mode))
        self.service.log_path = self.root / "blocked"
        self.root.chmod(0o770)
        self.service._log("skip directory")
        self.assertFalse(self.service.log_path.exists())

    def test_never_makes_existing_read_only_journal_writable(self):
        self.log.write_bytes(b"read only")
        self.log.chmod(0o400)
        self.service._log("skip")
        self.assertEqual(self.log.read_bytes(), b"read only")
        self.assertEqual(stat.S_IMODE(self.log.stat().st_mode),0o400)

    def test_injected_logger_keeps_the_existing_interface(self):
        lines = []
        self.service.logger = lines.append
        self.service._log("receipt")
        self.assertFalse(self.log.exists())
        self.assertEqual(len(lines),1)
        self.assertTrue(lines[0].endswith("] receipt"))


class PackageInstallerInspectTests(unittest.TestCase):
    def test_native_shell_needs_no_legacy_desktop_sync(self):
        service = load_installer().PackageInstaller(runner=FakeRunner({}))
        with mock.patch.object(pathlib.Path, "is_file", return_value=True):
            self.assertTrue(service._refresh_desktop_state())
        self.assertEqual([], service.runner.commands)

    def test_pkexec_install_rejects_caller_without_ready_administrator_state(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "sample-app.deb"
            package.write_bytes(b"local package")
            metadata = (
                "dpkg-deb", "--field", str(package),
                "Package", "Version", "Architecture",
            )
            caller = ("getent", "passwd", "1000")
            password = ("passwd", "-S", "minguser")
            groups = ("id", "-nG", "minguser")
            runner = FakeRunner({
                metadata: (0, "sample-app\n1.0\namd64\n", ""),
                caller: (0, "minguser:x:1000:1000:Ming:/home/minguser:/bin/bash\n", ""),
                password: (0, "minguser L 2026-08-13 0 99999 7 -1\n", ""),
                groups: (0, "minguser sudo\n", ""),
            })
            result = installer.PackageInstaller(
                runner=runner,
                uid_getter=lambda: 0,
                environ={"PKEXEC_UID": "1000"},
                log_path=pathlib.Path(directory) / "installer.log",
            ).install(package)

        self.assertFalse(result["ok"])
        self.assertEqual("administrator_not_ready", result["state"])
        self.assertIn("首次开机账户设置", result["error"])
        self.assertEqual([metadata, caller, password, groups], runner.commands)

    def test_inspect_accepts_reordered_labeled_field_output(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "sample-app.deb"
            package.write_bytes(b"not-a-real-deb-but-a-regular-file")
            command = (
                "dpkg-deb", "--field", str(package),
                "Package", "Version", "Architecture",
            )
            runner = FakeRunner({
                command: (
                    0,
                    "Version: 2:1.2.3~beta-1\nArchitecture: amd64\nPackage: sample+app\n",
                    "",
                )
            })

            result = installer.PackageInstaller(
                runner=runner,
                log_path=pathlib.Path(directory) / "installer.log",
            ).inspect(package)

        self.assertTrue(result["ok"])
        self.assertEqual("sample+app", result["package"])
        self.assertEqual("2:1.2.3~beta-1", result["version"])
        self.assertEqual("amd64", result["architecture"])

    def test_inspect_rejects_ambiguous_or_incomplete_labeled_output(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "sample-app.deb"
            package.write_bytes(b"local package")
            command = (
                "dpkg-deb", "--field", str(package),
                "Package", "Version", "Architecture",
            )
            for output in (
                    "Package: sample-app\nPackage: other-app\nVersion: 1.0\nArchitecture: all\n",
                    "Package: sample-app\n Version: 1.0\nArchitecture: all\n",
                    "Package: sample-app\nArchitecture: all\n"):
                with self.subTest(output=output):
                    result = installer.PackageInstaller(runner=FakeRunner({command: (0, output, "")}))
                    self.assertEqual("validation_failed", result.inspect(package)["state"])

    def test_inspect_returns_verified_amd64_deb_metadata(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "sample-app.deb"
            package.write_bytes(b"not-a-real-deb-but-a-regular-file")
            command = (
                "dpkg-deb", "--field", str(package),
                "Package", "Version", "Architecture",
            )
            runner = FakeRunner({command: (0, "sample-app\n1.2.3\namd64\n", "")})

            result = installer.PackageInstaller(
                runner=runner,
                log_path=pathlib.Path(directory) / "installer.log",
            ).inspect(package)

        self.assertTrue(result["ok"])
        self.assertEqual("sample-app", result["package"])
        self.assertEqual("1.2.3", result["version"])
        self.assertEqual("amd64", result["architecture"])
        self.assertEqual(str(package), result["file"])
        self.assertIn("log_path", result)
        self.assertEqual([command], runner.commands)

    def test_install_rejects_wrong_architecture_before_apt_or_privilege_use(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "foreign.deb"
            package.write_bytes(b"local package")
            metadata = (
                "dpkg-deb", "--field", str(package),
                "Package", "Version", "Architecture",
            )
            runner = FakeRunner({metadata: (0, "foreign-app\n1.0\ni386\n", "")})
            result = installer.PackageInstaller(
                runner=runner,
                uid_getter=lambda: (_ for _ in ()).throw(AssertionError("must not need root")),
                log_path=pathlib.Path(directory) / "installer.log",
            ).install(package)

        self.assertFalse(result["ok"])
        self.assertEqual("validation_failed", result["state"])
        self.assertEqual("i386", result["architecture"])
        self.assertEqual([metadata], runner.commands)

    def test_inspect_labels_unsupported_architecture_as_validation_failure(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "foreign.deb"
            package.write_bytes(b"local package")
            metadata = (
                "dpkg-deb", "--field", str(package),
                "Package", "Version", "Architecture",
            )
            result = installer.PackageInstaller(
                runner=FakeRunner({metadata: (0, "foreign-app\n1.0\ni386\n", "")}),
                log_path=pathlib.Path(directory) / "installer.log",
            ).inspect(package)

        self.assertFalse(result["ok"])
        self.assertEqual("validation_failed", result["state"])
        self.assertEqual("i386", result["architecture"])

    def test_inspect_accepts_architecture_independent_debs(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "shared-data.deb"
            package.write_bytes(b"local package")
            metadata = (
                "dpkg-deb", "--field", str(package),
                "Package", "Version", "Architecture",
            )
            result = installer.PackageInstaller(
                runner=FakeRunner({metadata: (0, "shared-data\n1.0\nall\n", "")}),
                log_path=pathlib.Path(directory) / "installer.log",
            ).inspect(package)

        self.assertTrue(result["ok"])
        self.assertEqual("all", result["architecture"])

    def test_inspect_refuses_a_directory_named_like_a_deb_before_metadata_probe(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "not-a-package.deb"
            package.mkdir()
            runner = FakeRunner({})

            result = installer.PackageInstaller(
                runner=runner,
                log_path=pathlib.Path(directory) / "installer.log",
            ).inspect(package)

        self.assertFalse(result["ok"])
        self.assertIn("普通", result["error"])
        self.assertEqual([], runner.commands)

    def test_inspect_reports_metadata_timeout_as_a_structured_error(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "slow.deb"
            package.write_bytes(b"local package")

            def timeout_runner(command, timeout=20):
                raise subprocess.TimeoutExpired(command, timeout)

            result = installer.PackageInstaller(
                runner=timeout_runner,
                log_path=pathlib.Path(directory) / "installer.log",
            ).inspect(package)

        self.assertFalse(result["ok"])
        self.assertEqual("validation_failed", result["state"])
        self.assertIn("超时", result["error"])


class PackageInstallerInstallTests(unittest.TestCase):
    def test_refresh_caches_updates_system_and_local_desktop_databases(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            local_dir = pathlib.Path(directory) / "applications"
            local_dir.mkdir()
            local_desktops = ("update-desktop-database", local_dir.as_posix())
            system_desktops = ("update-desktop-database", "/usr/share/applications")
            refresh_icons = ("gtk-update-icon-cache", "-f", "-t", "/usr/share/icons/hicolor")
            runner = FakeRunner({
                local_desktops: (0, "", ""),
                system_desktops: (0, "", ""),
                refresh_icons: (0, "", ""),
            })
            service = installer.PackageInstaller(runner=runner, proxy_dir=local_dir)
            service._refresh_desktop_state = lambda: True

            result = service._refresh_caches()

        self.assertTrue(result["desktop_database"])
        self.assertEqual([local_desktops, system_desktops, refresh_icons], runner.commands)

    def test_refresh_caches_ignores_missing_optional_proxy_desktop_database(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            missing_proxy_dir = pathlib.Path(directory) / "missing-applications"
            system_desktops = ("update-desktop-database", "/usr/share/applications")
            refresh_icons = ("gtk-update-icon-cache", "-f", "-t", "/usr/share/icons/hicolor")
            runner = FakeRunner({
                system_desktops: (0, "", ""),
                refresh_icons: (0, "", ""),
            })
            service = installer.PackageInstaller(runner=runner, proxy_dir=missing_proxy_dir)
            service._refresh_desktop_state = lambda: True

            result = service._refresh_caches()

        self.assertTrue(result["desktop_database"])
        self.assertEqual([system_desktops, refresh_icons], runner.commands)

    def test_install_publishes_package_launchers_before_refreshing_desktop_state(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "sample-app.deb"
            package.write_bytes(b"local package")
            metadata = (
                "dpkg-deb", "--field", str(package),
                "Package", "Version", "Architecture",
            )
            apt_install = (
                "apt-get", "-y", "--no-remove", "--no-install-recommends", "-o", "Dpkg::Use-Pty=0",
                "-o", "Dpkg::Lock::Timeout=30", "install", str(package),
            )
            verify = ("dpkg-query", "-W", "-f=${db:Status-Abbrev}\t${Version}\t${Architecture}", "sample-app")
            runner = FakeRunner({
                metadata: (0, "sample-app\n1.2.3\namd64\n", ""),
                apt_install: (0, "", ""),
                verify: (0, "ii \t1.2.3\tamd64", ""),
            })
            events = []
            service = installer.PackageInstaller(
                runner=runner, uid_getter=lambda: 0,
                log_path=pathlib.Path(directory) / "installer.log",
            )
            service._package_launchers = lambda package_name: (
                events.append(("publish", package_name)) or []
            )
            service._refresh_caches = lambda: (
                events.append(("refresh",)) or {
                    "desktop_database": True,
                    "icon_cache": True,
                    "desktop_state": True,
                }
            )

            result = service.install(package)

        self.assertTrue(result["ok"])
        self.assertEqual([("publish", "sample-app"), ("refresh",)], events)

    def test_pending_configuration_is_exact_and_does_not_log_program_output(self):
        pkg = dict(package="demo", version="3.0", architecture="amd64")
        messages = []
        service = load_installer().PackageInstaller(logger=messages.append)
        failure = "post-installation script failed: file: command not found\nhttps://test.invalid/?token=secret"
        for state in ("half-configured", "unpacked", "triggers-pending"):
            service.runner = lambda *a, **kw: (0,state+"\t3.0\tamd64\n","")
            self.assertEqual(service._pending_configuration(pkg, "private", failure),state)
            self.assertIn("signals=postinst,missing-tool,helper-file",messages[-1])
            self.assertNotIn("secret",messages[-1])
            self.assertNotIn("private",messages[-1])
        for raw in ("installed\t3.0\tamd64","half-installed\t3.1\tamd64",
                    "unpacked\t3.0\tarm64","half-configured","untrusted"):
            service.runner = lambda *a, **kw: (0,raw,"")
            self.assertIsNone(service._pending_configuration(pkg, "", failure))
        self.assertEqual(len(messages),3)

    def test_pending_helper_classes_include_only_allowlisted_ids_and_line_numbers(self):
        messages=[]
        service = load_installer().PackageInstaller(logger=messages.append)
        service.runner=lambda *a,**kw:(0,"half-configured\t3.0\tamd64\n","")
        log=("/var/lib/dpkg/info/demo.postinst: line 219: readelf: command not found\n"
             "/var/lib/dpkg/info/demo.postinst: line 181: hexdump: command not found\n"
             "/var/lib/dpkg/info/other.postinst: line 320: private-user-text: not found\n")
        service._pending_configuration(dict(package="demo",version="3.0",architecture="amd64"),"",log)
        self.assertEqual(len(messages),2)
        self.assertIn("helper-readelf",messages[0])
        self.assertIn("helper-hexdump",messages[0])
        self.assertTrue(messages[1].endswith("lines=181,219"))
        for text in ("private-user-text", "/var/lib", "320", "unknown-user"):
            self.assertNotIn(text,"".join(messages))

    def test_apt_commands_have_a_bounded_dpkg_lock_wait(self):
        installer = load_installer()
        expected = "Dpkg::Lock::Timeout=30"
        self.assertIn(expected, installer.PackageInstaller._apt_install_command("sample.deb"))
        self.assertIn(expected, installer.PackageInstaller._apt_fix_command())
        self.assertIn(expected, installer.PackageInstaller._apt_reinstall_command("sample-app"))

    def test_local_deb_does_not_fetch_recommends_or_ignore_missing_required_dependencies(self):
        cls = load_installer().PackageInstaller
        with CanonicalTempDirectory() as folder:
            path = pathlib.Path(folder) / "offline.deb"
            path.write_bytes(b"test DEB")
            inspect = ("dpkg-deb", "--field", str(path), "Package", "Version", "Architecture")
            install = cls._apt_install_command(str(path))
            repair = cls._apt_fix_command(local_deb=True)
            for command in (install, repair):
                self.assertIn("--no-install-recommends", command)
                self.assertIn("--no-remove", command)
                self.assertNotIn("--allow-unauthenticated", command)
                self.assertNotIn("--no-download", command)
            self.assertNotIn("--no-install-recommends", cls._apt_fix_command())
            runner = FakeRunner({
                inspect: (0, "offline\n1.0\namd64\n", ""),
                install: (100, "", "unmet dependencies"),
                repair: (100, "", "Depends: required-runtime but it is not installable"),
            })
            result = cls(runner=runner, uid_getter=lambda: 0,
                         log_path=path.parent / "installer.log").install(path)
        self.assertEqual(runner.commands, [inspect, install])
        self.assertFalse(result["installed"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "install_failed")
        self.assertEqual(result["error_code"], "E_RESOLVER_FAILED")

    def test_package_or_filename_containing_lock_does_not_mask_incomplete_install(self):
        classify = load_installer().PackageInstaller._install_failure
        for line in ("cannot configure clock-app", "could not get data", "postinst: blocked"):
            self.assertEqual(classify(line)[0], "install_failed")
        for line in ("Could not get lock /var/lib/dpkg/lock-frontend", "Unable to acquire the dpkg frontend lock"):
            self.assertEqual(classify(line)[0], "package_busy")

    def test_install_does_not_leak_apt_output_when_the_package_manager_is_busy(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "sample-app.deb"
            package.write_bytes(b"local package")
            metadata = (
                "dpkg-deb", "--field", str(package),
                "Package", "Version", "Architecture",
            )
            apt_install = (
                "apt-get", "-y", "--no-remove", "--no-install-recommends", "-o", "Dpkg::Use-Pty=0",
                "-o", "Dpkg::Lock::Timeout=30", "install", str(package),
            )
            repair = (
                "apt-get", "-y", "--no-remove", "--no-install-recommends", "-o", "Dpkg::Use-Pty=0",
                "-o", "Dpkg::Lock::Timeout=30", "-f", "install",
            )
            sensitive_error = (
                "Could not get lock /var/lib/dpkg/lock-frontend while using "
                "https://name:secret@example.invalid/?token=private"
            )
            runner = FakeRunner({
                metadata: (0, "sample-app\n1.2.3\namd64\n", ""),
                apt_install: (100, "", sensitive_error),
                repair: (100, "", sensitive_error),
            })
            result = installer.PackageInstaller(
                runner=runner, uid_getter=lambda: 0,
                log_path=pathlib.Path(directory) / "installer.log",
            ).install(package)

        self.assertFalse(result["ok"])
        self.assertEqual("package_busy", result["state"])
        self.assertEqual("E_PACKAGE_BUSY", result["error_code"])
        self.assertNotIn("secret", result["error"])
        self.assertNotIn("example.invalid", result["error"])
        self.assertFalse(result["dependency_repair_attempted"])
        self.assertNotIn(repair, runner.commands)

    def test_verification_rejects_previous_version_or_wrong_architecture(self):
        installer = load_installer()
        query = ("dpkg-query", "-W", "-f=${db:Status-Abbrev}\t${Version}\t${Architecture}", "demo")
        expected = {"version": "2.0", "architecture": "amd64"}
        for readback in ("ii \t1.0\tamd64", "ii \t2.0\ti386", "ii "):
            runner = FakeRunner({query: (0, readback, "")})
            self.assertFalse(installer.PackageInstaller(runner=runner)._installed("demo", expected))

    def test_install_keeps_transaction_result_but_rejects_a_missing_gui_launcher(self):
        """A browser-downloaded desktop application is not ready until it can launch."""
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "sample-app.deb"
            desktop = pathlib.Path(directory) / "sample-app.desktop"
            package.write_bytes(b"local package")
            desktop.write_text(
                "[Desktop Entry]\nType=Application\nName=Sample App\n"
                "Exec=/opt/sample-app/bin/sample-app\n",
                encoding="utf-8",
            )
            metadata = (
                "dpkg-deb", "--field", str(package),
                "Package", "Version", "Architecture",
            )
            apt_install = (
                "apt-get", "-y", "--no-remove", "--no-install-recommends", "-o", "Dpkg::Use-Pty=0",
                "-o", "Dpkg::Lock::Timeout=30", "install", str(package),
            )
            verify = ("dpkg-query", "-W", "-f=${db:Status-Abbrev}\t${Version}\t${Architecture}", "sample-app")
            list_files = ("dpkg-query", "-L", "sample-app")
            refresh_local_desktops = (
                "update-desktop-database", "/usr/local/share/applications")
            refresh_desktops = ("update-desktop-database", "/usr/share/applications")
            refresh_icons = ("gtk-update-icon-cache", "-f", "-t", "/usr/share/icons/hicolor")
            runner = FakeRunner({
                metadata: (0, "sample-app\n1.2.3\namd64\n", ""),
                apt_install: (0, "", ""),
                verify: (0, "ii \t1.2.3\tamd64", ""),
                refresh_local_desktops: (0, "", ""),
                refresh_desktops: (0, "", ""),
                refresh_icons: (0, "", ""),
                list_files: (0, str(desktop) + "\n", ""),
            })

            result = installer.PackageInstaller(
                runner=runner, uid_getter=lambda: 0,
                log_path=pathlib.Path(directory) / "installer.log",
            ).install(package)

        self.assertTrue(result["installed"])
        self.assertFalse(result["launch_ready"])
        self.assertFalse(result["ok"])
        self.assertEqual("E_LAUNCH_NOT_READY", result["error_code"])

    def test_install_reports_a_readable_launcher_warning_when_exec_is_missing(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "sample-app.deb"
            desktop = pathlib.Path(directory) / "sample-app.desktop"
            package.write_bytes(b"local package")
            desktop.write_text(
                "[Desktop Entry]\nType=Application\nName=Sample App\n"
                "Exec=/opt/sample-app/bin/sample-app\n",
                encoding="utf-8",
            )
            metadata = (
                "dpkg-deb", "--field", str(package),
                "Package", "Version", "Architecture",
            )
            apt_install = (
                "apt-get", "-y", "--no-remove", "--no-install-recommends", "-o", "Dpkg::Use-Pty=0",
                "-o", "Dpkg::Lock::Timeout=30", "install", str(package),
            )
            verify = ("dpkg-query", "-W", "-f=${db:Status-Abbrev}\t${Version}\t${Architecture}", "sample-app")
            list_files = ("dpkg-query", "-L", "sample-app")
            refresh_local_desktops = (
                "update-desktop-database", "/usr/local/share/applications")
            refresh_desktops = ("update-desktop-database", "/usr/share/applications")
            refresh_icons = ("gtk-update-icon-cache", "-f", "-t", "/usr/share/icons/hicolor")
            runner = FakeRunner({
                metadata: (0, "sample-app\n1.2.3\namd64\n", ""),
                apt_install: (0, "", ""),
                verify: (0, "ii \t1.2.3\tamd64", ""),
                refresh_local_desktops: (0, "", ""),
                refresh_desktops: (0, "", ""),
                refresh_icons: (0, "", ""),
                list_files: (0, str(desktop) + "\n", ""),
            })

            result = installer.PackageInstaller(
                runner=runner, uid_getter=lambda: 0,
                log_path=pathlib.Path(directory) / "installer.log",
            ).install(package)

        self.assertTrue(result["installed"])
        self.assertFalse(result["launch_ready"])
        self.assertFalse(result["ok"])
        self.assertEqual("installed_without_launcher", result["state"])
        self.assertEqual("E_LAUNCH_NOT_READY", result["error_code"])
        self.assertEqual(1, len(result["launcher_warnings"]))
        self.assertIn("找不到启动程序", result["launcher_warnings"][0]["error"])

    def test_failed_install_does_not_try_a_global_dependency_repair(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "sample-app.deb"
            package.write_bytes(b"local package")
            metadata = (
                "dpkg-deb", "--field", str(package),
                "Package", "Version", "Architecture",
            )
            apt_install = (
                "apt-get", "-y", "--no-remove", "--no-install-recommends", "-o", "Dpkg::Use-Pty=0",
                "-o", "Dpkg::Lock::Timeout=30", "install", str(package),
            )
            fix_dependencies = (
                "apt-get", "-y", "--no-remove", "--no-install-recommends", "-o", "Dpkg::Use-Pty=0",
                "-o", "Dpkg::Lock::Timeout=30", "-f", "install",
            )
            verify = ("dpkg-query", "-W", "-f=${db:Status-Abbrev}\t${Version}\t${Architecture}", "sample-app")
            list_files = ("dpkg-query", "-L", "sample-app")
            refresh_desktops = ("update-desktop-database", "/usr/share/applications")
            refresh_icons = ("gtk-update-icon-cache", "-f", "-t", "/usr/share/icons/hicolor")
            runner = FakeRunner({
                metadata: (0, "sample-app\n1.2.3\namd64\n", ""),
                apt_install: [(100, "", "unmet dependencies"), (0, "", "")],
                fix_dependencies: (0, "", ""),
                verify: (0, "ii \t1.2.3\tamd64", ""),
                refresh_desktops: (0, "", ""),
                refresh_icons: (0, "", ""),
            })

            service = installer.PackageInstaller(
                runner=runner,
                uid_getter=lambda: 0,
                log_path=pathlib.Path(directory) / "installer.log",
                proxy_dir=pathlib.Path(directory) / "absent-proxy-desktops",
            )
            service._refresh_desktop_state = lambda: True
            result = service.install(package)

        self.assertFalse(result["ok"])
        self.assertEqual("install_failed", result["state"])
        self.assertFalse(result["dependency_repair_attempted"])
        self.assertEqual("sample-app", result["package"])
        self.assertEqual([metadata, apt_install], runner.commands)
        self.assertNotIn(fix_dependencies, runner.commands)

    def test_install_reports_refresh_warning_after_package_is_verified(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "sample-app.deb"
            package.write_bytes(b"local package")
            metadata = (
                "dpkg-deb", "--field", str(package),
                "Package", "Version", "Architecture",
            )
            apt_install = (
                "apt-get", "-y", "--no-remove", "--no-install-recommends", "-o", "Dpkg::Use-Pty=0",
                "-o", "Dpkg::Lock::Timeout=30", "install", str(package),
            )
            verify = ("dpkg-query", "-W", "-f=${db:Status-Abbrev}\t${Version}\t${Architecture}", "sample-app")
            runner = FakeRunner({
                metadata: (0, "sample-app\n1.2.3\namd64\n", ""),
                apt_install: (0, "", ""),
                verify: (0, "ii \t1.2.3\tamd64", ""),
            })
            installer = installer.PackageInstaller(
                runner=runner, uid_getter=lambda: 0,
                log_path=pathlib.Path(directory) / "installer.log",
            )
            installer._refresh_caches = lambda: {
                "desktop_database": True,
                "icon_cache": False,
                "desktop_state": True,
            }

            result = installer.install(package)

        self.assertTrue(result["installed"])
        self.assertTrue(result["launch_ready"])
        self.assertFalse(result["ok"])
        self.assertEqual("installed_with_refresh_warning", result["state"])
        self.assertEqual("E_DESKTOP_REFRESH_FAILED", result["error_code"])
        self.assertIn("刷新", result["error"])

    def test_install_publishes_launchers_before_refreshing_desktop_caches(self):
        """The first post-install catalog refresh must see newly published proxies."""
        installer_module = load_installer()
        events = []
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "sample-app.deb"
            package.write_bytes(b"local package")
            metadata = (
                "dpkg-deb", "--field", str(package),
                "Package", "Version", "Architecture",
            )
            apt_install = (
                "apt-get", "-y", "--no-remove", "--no-install-recommends", "-o", "Dpkg::Use-Pty=0",
                "-o", "Dpkg::Lock::Timeout=30", "install", str(package),
            )
            verify = ("dpkg-query", "-W", "-f=${db:Status-Abbrev}\t${Version}\t${Architecture}", "sample-app")
            runner = FakeRunner({
                metadata: (0, "sample-app\n1.2.3\namd64\n", ""),
                apt_install: (0, "", ""),
                verify: (0, "ii \t1.2.3\tamd64", ""),
            })
            service = installer_module.PackageInstaller(
                runner=runner, uid_getter=lambda: 0,
                log_path=pathlib.Path(directory) / "installer.log",
            )
            service._package_launchers = lambda package_name: (
                events.append("publish") or [])
            service._refresh_caches = lambda: (
                events.append("refresh") or {
                    "desktop_database": True,
                    "icon_cache": True,
                    "desktop_state": True,
                })
            result = service.install(package)

        self.assertTrue(result["ok"], result)
        self.assertEqual(["publish", "refresh"], events)

    def test_install_requires_administrator_after_safe_inspection(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "sample-app.deb"
            package.write_bytes(b"local package")
            metadata = (
                "dpkg-deb", "--field", str(package),
                "Package", "Version", "Architecture",
            )
            runner = FakeRunner({metadata: (0, "sample-app\n1.2.3\namd64\n", "")})

            result = installer.PackageInstaller(
                runner=runner,
                uid_getter=lambda: 1000,
                log_path=pathlib.Path(directory) / "installer.log",
            ).install(package)

        self.assertFalse(result["ok"])
        self.assertEqual("permission_denied", result["state"])
        self.assertEqual([metadata], runner.commands)

    def test_install_does_not_refresh_caches_when_package_verification_fails(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "sample-app.deb"
            package.write_bytes(b"local package")
            metadata = (
                "dpkg-deb", "--field", str(package),
                "Package", "Version", "Architecture",
            )
            apt_install = (
                "apt-get", "-y", "--no-remove", "--no-install-recommends", "-o", "Dpkg::Use-Pty=0",
                "-o", "Dpkg::Lock::Timeout=30", "install", str(package),
            )
            verify = ("dpkg-query", "-W", "-f=${db:Status-Abbrev}\t${Version}\t${Architecture}", "sample-app")
            runner = FakeRunner({
                metadata: (0, "sample-app\n1.2.3\namd64\n", ""),
                apt_install: (0, "", ""),
                verify: (0, "hi \t1.2.3\tamd64", ""),
            })

            result = installer.PackageInstaller(
                runner=runner,
                uid_getter=lambda: 0,
                log_path=pathlib.Path(directory) / "installer.log",
            ).install(package)

        self.assertFalse(result["ok"])
        self.assertEqual("verification_failed", result["state"])
        self.assertEqual([metadata, apt_install, verify], runner.commands)


class PackageInstallerRepairTests(unittest.TestCase):
    def test_repair_publishes_package_launchers_before_refreshing_desktop_state(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            reinstall = (
                "apt-get", "-y", "--no-remove", "-o", "Dpkg::Use-Pty=0", "--reinstall",
                "-o", "Dpkg::Lock::Timeout=30", "install", "sample-app",
            )
            verify = ("dpkg-query", "-W", "-f=${db:Status-Abbrev}", "sample-app")
            runner = FakeRunner({
                reinstall: (0, "", ""),
                verify: (0, "ii ", ""),
            })
            events = []
            service = installer.PackageInstaller(
                runner=runner, uid_getter=lambda: 0,
                log_path=pathlib.Path(directory) / "installer.log",
            )
            service._package_launchers = lambda package_name: (
                events.append(("publish", package_name)) or []
            )
            service._refresh_caches = lambda: (
                events.append(("refresh",)) or {
                    "desktop_database": True,
                    "icon_cache": True,
                    "desktop_state": True,
                }
            )

            result = service.repair("sample-app")

        self.assertTrue(result["ok"])
        self.assertEqual([("publish", "sample-app"), ("refresh",)], events)

    def test_repair_reinstalls_package_and_refreshes_desktop_entries(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            reinstall = (
                "apt-get", "-y", "--no-remove", "-o", "Dpkg::Use-Pty=0", "--reinstall",
                "-o", "Dpkg::Lock::Timeout=30", "install", "sample-app",
            )
            verify = ("dpkg-query", "-W", "-f=${db:Status-Abbrev}", "sample-app")
            list_files = ("dpkg-query", "-L", "sample-app")
            refresh_desktops = ("update-desktop-database", "/usr/share/applications")
            refresh_icons = ("gtk-update-icon-cache", "-f", "-t", "/usr/share/icons/hicolor")
            runner = FakeRunner({
                reinstall: (0, "", ""),
                verify: (0, "ii ", ""),
                refresh_desktops: (0, "", ""),
                refresh_icons: (0, "", ""),
            })

            service = installer.PackageInstaller(
                runner=runner,
                uid_getter=lambda: 0,
                log_path=pathlib.Path(directory) / "installer.log",
                proxy_dir=pathlib.Path(directory) / "absent-proxy-desktops",
            )
            service._refresh_desktop_state = lambda: True
            result = service.repair("sample-app")

        self.assertTrue(result["ok"])
        self.assertEqual("repaired", result["state"])
        self.assertEqual("sample-app", result["package"])
        self.assertEqual(
            [reinstall, verify, list_files, refresh_desktops, refresh_icons],
            runner.commands)


class PackageInstallerCliTests(unittest.TestCase):
    def test_inspect_json_cli_emits_structured_package_result(self):
        installer = load_installer()
        with CanonicalTempDirectory() as directory:
            package = pathlib.Path(directory) / "sample-app.deb"
            package.write_bytes(b"local package")
            metadata = (
                "dpkg-deb", "--field", str(package),
                "Package", "Version", "Architecture",
            )
            service = installer.PackageInstaller(
                runner=FakeRunner({metadata: (0, "sample-app\n1.2.3\namd64\n", "")}),
                log_path=pathlib.Path(directory) / "installer.log",
            )
            stdout = io.StringIO()

            returncode = installer.main(
                ["inspect", str(package), "--json"], installer=service, stdout=stdout)

        self.assertEqual(0, returncode)
        payload = json.loads(stdout.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual("sample-app", payload["package"])
        self.assertEqual("amd64", payload["architecture"])


if __name__ == "__main__":
    unittest.main()
