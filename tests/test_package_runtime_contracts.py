import os
import pathlib
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
PHONE = (ROOT / "assets" / "ming-phone-desktop.py").read_text(encoding="utf-8")
APPIMAGE = (ROOT / "assets" / "ming-appimage-installer.py").read_text(encoding="utf-8")
DESKTOP = (ROOT / "modules" / "03_desktop.sh").read_text(encoding="utf-8")
APPS = (ROOT / "modules" / "02_apps.sh").read_text(encoding="utf-8")
PACKAGE = (ROOT / "assets" / "ming-package-installer.py").read_text(encoding="utf-8")
STORE = (ROOT / "assets" / "ming-store.py").read_text(encoding="utf-8")
STORE_CONTROL = (ROOT / "assets" / "ming-store-control.py").read_text(encoding="utf-8")
GIT_BASH = pathlib.Path(r"C:\Program Files\Git\bin\bash.exe")

NEEDS_GIT_BASH = (
    "this regression runs the POSIX authorization bridge under Git Bash, which "
    "only the Windows CI runner provides"
)


class PackageRuntimeContracts(unittest.TestCase):
    def test_desktop_catalog_scans_verified_opt_app_proxies(self):
        self.assertIn('Path("/usr/local/share/applications")', PHONE)

    def test_appimage_launcher_is_readable_by_desktop_catalog(self):
        self.assertIn("self._atomic_write(desktop, desired, 0o644)", APPIMAGE)

    def test_appimage_runner_has_a_no_fuse_extract_fallback(self):
        self.assertIn("ming-appimage-run", DESKTOP)
        self.assertIn("--appimage-extract-and-run", DESKTOP)
        self.assertIn("/dev/fuse", DESKTOP)

    def test_thunar_accepts_both_appimage_filename_cases(self):
        self.assertIn("<patterns>*.AppImage;*.appimage</patterns>", DESKTOP)

    def test_local_deb_desktop_handler_uses_the_controlled_store_page(self):
        self.assertIn(
            "Exec=/usr/local/bin/ming-store --local-deb %f",
            DESKTOP,
        )
        self.assertIn("application/vnd.debian.binary-package", DESKTOP)

    def test_app_library_launches_apps_only_through_the_shared_broker(self):
        library = DESKTOP.split(
            "cat > /tmp/ming-app-library-legacy << 'APPLIB'", 1
        )[1].split("\nAPPLIB", 1)[0]
        library = library.split("    def launch(self, app):", 1)[1]
        self.assertIn("ming-launch", library)
        self.assertIn("--desktop-file", library)
        self.assertNotIn("shell=True", library)
        self.assertNotIn("info.launch([], None)", library)

    def test_package_install_uses_the_shared_desktop_refresh_hook(self):
        self.assertIn("ming-refresh-desktop-state", PACKAGE)
        self.assertIn("ming-refresh-desktop-state", DESKTOP)

    def test_privileged_desktop_refresh_drops_to_user_without_literal_patch_tokens(self):
        refresh = DESKTOP.split(
            "cat > /usr/local/bin/ming-refresh-desktop-state << 'MINGREFRESHDESKTOP'",
            1,
        )[1].split("MINGREFRESHDESKTOP", 1)[0]
        self.assertIn("runuser -u \"${target_user}\" -- env \\", refresh)
        self.assertNotIn("env +", refresh)

    def test_privileged_desktop_refresh_fails_when_no_session_user_can_be_resolved(self):
        refresh = DESKTOP.split(
            "cat > /usr/local/bin/ming-refresh-desktop-state << 'MINGREFRESHDESKTOP'",
            1,
        )[1].split("MINGREFRESHDESKTOP", 1)[0]
        unresolved = refresh.split(
            'if [[ -z "${target_user}" ]] || ! id "${target_user}" >/dev/null 2>&1; then',
            1,
        )[1].split("fi", 1)[0]
        self.assertIn("exit 1", unresolved)
        self.assertNotIn("exit 0", unresolved)

    def test_store_does_not_accept_a_download_as_install_success(self):
        execute = STORE_CONTROL.split("    def _execute_request", 1)[1].split(
            "    def execute", 1
        )[0]
        install = execute.split('if action in ("install", "update"):', 1)[1].split(
            'elif action == "remove":', 1
        )[0]
        apt_path = STORE_CONTROL.split("    def _apt_install(", 1)[1].split("    def _call(", 1)[0]
        self.assertIn('command = ("apt-get",', apt_path)
        self.assertIn('"--no-remove", "--no-install-recommends", "install", target', apt_path)
        self.assertIn("self._call(command, timeout=None)", apt_path)
        self.assertIn("self._apt_install(request, target)", install)
        self.assertLess(install.index("self._apt_install(request, target)"),
                        install.index("state = self._installed(package)"))
        self.assertIn('self._journal(request, "readback")', install)
        self.assertIn("state = self._installed(package)", install)
        self.assertIn("readback_failed", install)

    def test_store_remove_reads_back_absence_and_keeps_dependencies(self):
        execute = STORE_CONTROL.split("    def _execute_request", 1)[1].split(
            "    def execute", 1
        )[0]
        remove = execute.split('elif action == "remove":', 1)[1].split("\n        else:", 1)[0]
        self.assertIn('"remove", "--no-auto-remove", package', remove)
        self.assertIn("state = self._verify_removed(package)", remove)
        self.assertLess(remove.index('"remove", "--no-auto-remove", package'),
                        remove.index("state = self._verify_removed(package)"))
        verification = STORE_CONTROL.split("    def _verify_removed", 1)[1].split("    def ", 1)[0]
        self.assertIn('"dpkg-query", "-W"', verification)
        self.assertIn('if name == package and status.strip() not in', verification)
        self.assertIn("readback_failed", verification)

    def test_store_request_contains_no_command_or_arbitrary_url(self):
        transaction = STORE.split("    def create_transaction", 1)[1].split(
            "    @staticmethod\n    def live_mode", 1
        )[0]
        self.assertIn('"provider": source_id', transaction)
        self.assertIn('"app_id": app_id', transaction)
        self.assertNotIn('"command"', transaction)
        self.assertNotIn('"url"', transaction)

    def test_store_local_deb_entry_exposes_refresh_retry_path(self):
        self.assertIn("ming-store --local-deb", DESKTOP)
        self.assertIn("ming-refresh-desktop-state", DESKTOP)
        self.assertIn("refresh_warning", STORE)
        self.assertIn("重试刷新", STORE)

    def test_privileged_gui_actions_use_one_whitelisted_polkit_bridge(self):
        opener = "cat > /usr/local/bin/ming-authorized-action << 'MINGAUTHORIZE'"
        self.assertIn(opener, DESKTOP)
        bridge = DESKTOP.split(opener, 1)[1].split("\nMINGAUTHORIZE", 1)[0]
        for route in ("package", "edit", "store", "android", "wine", "broadcom", "radio"):
            self.assertIn(route + ")", bridge)
        self.assertIn("Error creating textual authentication agent", bridge)
        self.assertIn("/dev/tty", bridge)
        self.assertIn("当前无可用图形授权代理", bridge)
        self.assertNotIn("eval ", bridge)
        self.assertNotIn("sudo ", bridge)
        self.assertNotIn("su ", bridge)

    def test_build_gate_requires_the_authorization_bridge(self):
        build = (ROOT / "build_onion_os.sh").read_text(encoding="utf-8")
        self.assertIn('"usr/local/bin/ming-authorized-action"', build)

    def test_package_and_store_callers_use_the_ming_authorization_bridge(self):
        self.assertNotIn("ming-package-install-gui", DESKTOP)
        self.assertIn("ming-store --local-deb", DESKTOP)

        self.assertIn(
            '"/usr/local/bin/ming-authorized-action", "store", action',
            STORE,
        )
        self.assertNotIn("pkexec", STORE)

    @unittest.skipUnless(GIT_BASH.is_file(), NEEDS_GIT_BASH)
    def test_authorization_bridge_translates_headless_pkexec_failure(self):
        self.assertTrue(GIT_BASH.is_file(), "Git Bash is required for authorization regression")
        opener = "cat > /usr/local/bin/ming-authorized-action << 'MINGAUTHORIZE'"
        bridge = DESKTOP.split(opener, 1)[1].split("\nMINGAUTHORIZE", 1)[0]
        with tempfile.TemporaryDirectory(prefix="ming-authorize-") as directory:
            root = pathlib.Path(directory)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            driver = root / "ming-broadcom-driver"
            driver.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            driver.chmod(0o755)
            pkexec = bin_dir / "pkexec"
            pkexec.write_text(
                "#!/usr/bin/env bash\n"
                "echo 'Error creating textual authentication agent: /dev/tty: No such device or address' >&2\n"
                "exit 127\n",
                encoding="utf-8",
            )
            pkexec.chmod(0o755)
            bridge = bridge.replace(
                "/usr/local/sbin/ming-broadcom-driver", str(driver).replace("\\", "/")
            )
            bridge = bridge.replace('if [[ "$(id -u)" -ne 0 ]]; then', 'if false; then', 1)
            script = root / "ming-authorized-action"
            script.write_text(bridge, encoding="utf-8", newline="\n")
            result = subprocess.run(
                [str(GIT_BASH), str(script).replace("\\", "/"), "broadcom", "install"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                env={**os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", "")},
            )
        self.assertEqual(127, result.returncode)
        self.assertIn("当前无可用图形授权代理", result.stderr)
        self.assertNotIn("Error creating textual authentication agent", result.stderr)


if __name__ == "__main__":
    unittest.main()
