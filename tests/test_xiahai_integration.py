import json
import os
import pathlib
import shlex
import subprocess
import sys
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
APPS = (ROOT / "modules" / "02_apps.sh").read_text(encoding="utf-8")
DESKTOP = (ROOT / "modules" / "03_desktop.sh").read_text(encoding="utf-8")
FINALIZE = (ROOT / "modules" / "07_finalize.sh").read_text(encoding="utf-8")
BUILD = (ROOT / "build_onion_os.sh").read_text(encoding="utf-8")
LAUNCH = (ROOT / "assets" / "ming-launch.py").read_text(encoding="utf-8")


class XiahaiIntegrationContracts(unittest.TestCase):
    def test_asset_preflight_skips_vendor_by_default_and_opt_in_requires_a_valid_input(self):
        prepare = BUILD.split("prepare_chroot_scripts() {", 1)[1].split("\n}", 1)[0]
        asset_gate = prepare[prepare.index('    local xiahai_asset_path='):prepare.index('    mkdir -p "${CHROOT_DIR}/tmp/ming-build/modules"')]
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            for skip in ("1", "0"):
                script = '\n'.join((
                    "set -eu",
                    f"SCRIPT_DIR={shlex.quote(str(root))}",
                    f"CHROOT_DIR={shlex.quote(str(root / 'rootfs'))}",
                    f"MING_SKIP_XIAHAI={skip}",
                    'log_info() { :; }',
                    'log_error() { echo "$*" >&2; }',
                    "prepare_asset() {", asset_gate, "}", "prepare_asset",
                ))
                result = subprocess.run(["bash", "-s"], input=script, universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.assertEqual(skip == "0", result.returncode != 0, result.stderr)
                if skip == "0":
                    self.assertIn("build input is missing", result.stderr)
                else:
                    self.assertTrue((root / "rootfs/etc/ming-os/skip-xiahai").is_file())

    def test_explicit_rootfs_validation_reports_missing_xiahai_without_crashing(self):
        validator = BUILD.split("validate_r4_compatibility() {", 1)[1].split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        helpers = validator[validator.index("def _rootfs_path"):validator.index("def verify_openpgp_keyring")]
        gate = validator[validator.index('if os.environ.get("MING_SKIP_XIAHAI", "1") == "0":'):validator.index('\nota_backup = require_file')]
        with tempfile.TemporaryDirectory() as directory:
            for setting in (None, "0"):
                env = os.environ.copy()
                env.pop("MING_SKIP_XIAHAI", None)
                if setting is not None:
                    env["MING_SKIP_XIAHAI"] = setting
                payload = 'from pathlib import Path\nimport os, stat\nroot = Path(' + repr(directory) + ')\nerrors = []\n'
                payload += helpers + gate + '\nprint("\\n".join(errors))\n'
                result = subprocess.run([sys.executable, "-"], input=payload, env=env, universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(setting == "0", bool(result.stdout.strip()))
                if setting == "0":
                    self.assertIn("missing or empty opt/xiahai-xiaoming/xiahai-xiaoming", result.stdout)

    def test_apps_main_defaults_to_direct_skip_and_fails_closed_on_opt_in(self):
        main = "main() {" + APPS.split("main() {", 1)[1].split("\n}", 1)[0] + "\n}"
        for setting in (None, "1", "0"):
            with self.subTest(setting=setting):
                env = os.environ.copy()
                env.pop("MING_SKIP_XIAHAI", None)
                if setting is not None:
                    env["MING_SKIP_XIAHAI"] = setting
                script = '''run_required_step() {
    echo "$1"
    [[ "$1" != install_xiahai_xiaoming ]] || return 17
}
run_optional_step() { echo "$1"; }
skip_xiahai() { echo skip_xiahai; }
''' + main + "\nmain\n"
                result = subprocess.run(["bash", "-s"], input=script, env=env, universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.assertEqual(setting == "0", result.returncode != 0, result.stderr)
                self.assertIn("install_xiahai_xiaoming" if setting == "0" else "skip_xiahai", result.stdout)
                if setting != "0":
                    self.assertNotIn("install_xiahai_xiaoming", result.stdout)
        self.assertNotIn("run_optional_step skip_xiahai", main)

    def test_release_profile_accepts_skip_and_requires_every_trust_input(self):
        function = "configure_build_profile() {" + BUILD.split("configure_build_profile() {", 1)[1].split(
            "acquire_build_lock() {", 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            trusted = pathlib.Path(directory) / "public-input"
            trusted.write_text("public fixture", encoding="ascii")
            variables = {name: str(trusted) for name in (
                "MING_OTA_RELEASE_PUBLIC_KEY_SOURCE", "MING_OFFICIAL_CATALOG_SOURCE",
                "MING_OFFICIAL_CATALOG_SIGNATURE_SOURCE", "MING_OFFICIAL_PUBLIC_KEY_SOURCE")}
            variables["MING_OFFICIAL_PUBLIC_KEY_SHA256"] = "a" * 64
            for missing in (None, *variables):
                with self.subTest(missing=missing):
                    values = dict(variables)
                    if missing:
                        values[missing] = ""
                    script = '\n'.join(f'{key}={shlex.quote(value)}' for key, value in values.items())
                    script += '''
MING_SKIP_XIAHAI=1
MING_BUILD_PROFILE=release
PROFILE_RELEASE=release
OUTPUT_ROOT=/unused
BUILD_STATE_ROOT=/unused
log_error() { echo "$*" >&2; }
''' + function + "\nconfigure_build_profile\n"
                    result = subprocess.run(["bash", "-s"], input=script, universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    self.assertEqual(missing is not None, result.returncode != 0, result.stderr)

    def test_receipt_records_skip_missing_hash_and_release_eligibility(self):
        stage = BUILD.split("stage_publish_artifacts() {", 1)[1].split("\nbuild_iso() {", 1)[0]
        payload = stage.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        for profile, key_present, skip, digest, eligible, included in (
            ("release", "true", "1", "missing", True, False),
            ("release", "false", "1", "missing", False, False),
            ("fast-test", "true", "1", "missing", False, False),
            ("release", "true", "0", "a" * 64, True, True),
        ):
            with self.subTest(profile=profile, key=key_present, skip=skip):
                with tempfile.TemporaryDirectory() as directory:
                    receipt = pathlib.Path(directory) / "receipt.json"
                    result = subprocess.run([sys.executable, "-", str(receipt), "26.4.5-preview.1", "build",
                        "commit", "time", "b" * 64, "10", profile, "xz", skip, digest, key_present],
                        input=payload, universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    self.assertEqual(0, result.returncode, result.stderr)
                    data = json.loads(receipt.read_text(encoding="ascii"))
                    self.assertIs(data["release_eligible"], eligible)
                    self.assertIs(data["xiahai_included"], included)
                    self.assertEqual(digest, data["xiahai_sha256"])
        hash_block = stage.split('xiahai_sha256="missing"', 1)[1].split("ota_key_present=false", 1)[0]
        self.assertIn('if [[ "${MING_SKIP_XIAHAI}" == "0" ]]', hash_block)

    def test_publish_stage_does_not_hash_an_unused_vendor_and_records_skip(self):
        function = "stage_publish_artifacts() {" + BUILD.split("stage_publish_artifacts() {", 1)[1].split(
            "\nbuild_iso() {", 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / "image.iso").write_bytes(b"iso fixture")
            vendor = root / "unused.deb"
            vendor.write_bytes(b"unused vendor fixture")
            key = root / "rootfs/etc/ming-update/ota-release.minisign.pub"
            key.parent.mkdir(parents=True)
            key.write_text("public key fixture", encoding="ascii")
            receipt = root / "receipt.json"
            variables = {
                "SCRIPT_DIR": str(root), "CHROOT_DIR": str(root / "rootfs"),
                "OUTPUT_DIR": str(root), "ISO_NAME": "image.iso", "BUILD_SIDECAR": str(receipt),
                "MING_XIAHAI_DEB_SOURCE": str(vendor), "MING_SKIP_XIAHAI": "1",
                "MING_OS_VERSION": "26.4.5-preview.1", "BUILD_ID": "build", "BUILD_SOURCE_COMMIT": "commit",
                "BUILD_TIME_UTC": "time", "MING_BUILD_PROFILE": "release", "MING_BUILD_COMPRESSION": "xz",
            }
            script = "set -eu\n" + '\n'.join(f'{key}={shlex.quote(value)}' for key, value in variables.items())
            script += '''
derive_iso_context() { :; }
log_step() { :; }
log_info() { :; }
stat() { echo 11; }
sha256sum() { printf '%064d  %s\\n' 0 "$1"; }
file_sha256_or_missing() { echo 'unused vendor was hashed' >&2; return 97; }
''' + function + "\nstage_publish_artifacts\n"
            result = subprocess.run(["bash", "-s"], input=script, universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(0, result.returncode, result.stderr)
            data = json.loads(receipt.read_text(encoding="ascii"))
            self.assertFalse(data["xiahai_included"])
            self.assertEqual("missing", data["xiahai_sha256"])
            self.assertTrue(data["release_eligible"])
            self.assertEqual(b"unused vendor fixture", vendor.read_bytes())

    def test_default_build_skips_xiahai_and_preserves_release_trust_gates(self):
        self.assertIn('readonly MING_SKIP_XIAHAI="${MING_SKIP_XIAHAI:-1}"', BUILD)
        self.assertIn('if [[ "${MING_SKIP_XIAHAI:-1}" == "0" ]]', APPS)
        profile = BUILD.split("configure_build_profile() {", 1)[1].split("acquire_build_lock() {", 1)[0]
        self.assertNotIn("release profile requires the verified Xiahai", profile)
        for marker in ("MING_OTA_RELEASE_PUBLIC_KEY_SOURCE", "MING_OFFICIAL_CATALOG_SOURCE",
                       "MING_OFFICIAL_CATALOG_SIGNATURE_SOURCE", "MING_OFFICIAL_PUBLIC_KEY_SOURCE",
                       "MING_OFFICIAL_PUBLIC_KEY_SHA256"):
            self.assertIn(marker, profile)

    def test_internal_build_reuse_flag_requires_checkpoint_validation(self):
        self.assertIn('MING_REUSE_CHROOT="${MING_REUSE_CHROOT:-0}"', BUILD)
        self.assertIn('"${MING_REUSE_CHROOT}" == "1"', BUILD)
        self.assertIn("resume is checkpoint validated", BUILD)
        self.assertNotIn(
            'if [[ "${MING_REUSE_CHROOT}" == "1" ]]; then\n'
            '        if [[ -f "${CHROOT_DIR}/etc/ming-version" ]]; then',
            BUILD,
        )

    def test_opt_in_vendor_receipt_and_package_name_are_retained(self):
        receipt = ROOT / "assets" / "vendor" / "xiahai-xiaoming" / "receipt.json"
        self.assertTrue(receipt.is_file())
        self.assertIn("xiahai-xiaoming_0.0.2-beta_amd64.deb", APPS)

    def test_apps_module_installs_xiahai_and_validates_the_debian_archive(self):
        self.assertIn("install_xiahai_xiaoming()", APPS)
        installer = APPS.split("install_xiahai_xiaoming() {", 1)[1].split("\n}", 1)[0]
        for marker in (
            "xiahai-xiaoming_0.0.2-beta_amd64.deb",
            "dpkg-deb --info",
            "dpkg-deb --contents",
            "Package",
            "Version",
            "Architecture",
            "xiahai-xiaoming.desktop",
            "/opt/xiahai-xiaoming/xiahai-xiaoming",
        ):
            self.assertIn(marker, installer)
        self.assertNotIn("Papyrus", installer)

    def test_xiahai_install_is_idempotent_after_apt_configures_it(self):
        installer = APPS.split("install_xiahai_xiaoming() {", 1)[1].split("\n}", 1)[0]
        self.assertIn("dpkg-query -W -f='${Status}'", installer)
        self.assertIn("install ok installed", installer)
        self.assertIn("did not reach install ok installed", installer)

    def test_xiahai_payload_permissions_are_repaired_for_execution(self):
        installer = APPS.split("install_xiahai_xiaoming() {", 1)[1].split("\n}", 1)[0]
        # The approved Debian input ships its whole Electron tree as 0666/0777.
        # The installer must normalize the trusted tree before fixing the few
        # executable helpers, otherwise a fresh install can remain unreadable
        # or expose a world-writable runtime.
        self.assertIn("find /opt/xiahai-xiaoming -type d -exec chmod 0755", installer)
        self.assertIn("find /opt/xiahai-xiaoming -type f -exec chmod 0644", installer)
        self.assertIn("find /opt/xiahai-xiaoming -type l -print -quit", installer)
        self.assertIn("chown -R root:root /opt/xiahai-xiaoming", installer)
        self.assertIn("chmod 0755 /opt/xiahai-xiaoming/xiahai-xiaoming", installer)
        self.assertIn("chown root:root /opt/xiahai-xiaoming/chrome-sandbox", installer)
        self.assertIn("chmod 4755 /opt/xiahai-xiaoming/chrome-sandbox", installer)
        self.assertIn("chrome_crashpad_handler", installer)
        self.assertIn("chmod 0755 /opt/xiahai-xiaoming/chrome_crashpad_handler", installer)

    def test_xiahai_desktop_metadata_is_normalized_before_validation(self):
        installer = APPS.split("install_xiahai_xiaoming() {", 1)[1].split("\n}", 1)[0]
        self.assertIn("sed -i 's/\\r$//' \"${desktop}\"", installer)
        self.assertIn("Categories=Office;", installer)
        self.assertIn("desktop-file-validate \"${desktop}\"", installer)

    def test_xiahai_desktop_publishes_stable_window_identity(self):
        installer = APPS.split("install_xiahai_xiaoming() {", 1)[1].split("\n}", 1)[0]
        self.assertIn("chown root:root \"${desktop}\"", installer)
        self.assertIn("chmod 0644 \"${desktop}\"", installer)
        self.assertIn("StartupWMClass=xiahai-xiaoming", installer)

    def test_build_preflights_xiahai_archive_before_chroot_work(self):
        prepare = BUILD.split("prepare_chroot_scripts() {", 1)[1].split("\n}", 1)[0]
        self.assertIn('dpkg-deb --info "${xiahai_asset}"', prepare)
        self.assertIn('dpkg-deb --contents "${xiahai_asset}"', prepare)
        self.assertIn("corrupt or incomplete", prepare)

    def test_defaults_exclude_xiahai_and_use_the_installed_ming_assistant_launcher(self):
        defaults = FINALIZE.split("readonly DESKTOP_LAUNCHERS=(", 1)[1].split(")", 1)[0]
        self.assertNotIn("xiahai", defaults)
        self.assertIn("ming-assistant.desktop", defaults)
        installer = (ROOT / "apps/ming-agent/bin/install-system.sh").read_text(encoding="utf-8")
        self.assertIn('/usr/share/applications/ming-assistant.desktop', installer)
        for line in DESKTOP.splitlines():
            if line.startswith(("DockItems=", "favorites=", "    local dock_items=")):
                self.assertNotIn("xiahai", line)
        self.assertNotIn("('xiahai-xiaoming.desktop'", DESKTOP)
        self.assertNotIn("--desktop-file /usr/share/applications/xiahai-xiaoming.desktop --source settings", DESKTOP)

    def test_launch_feedback_starts_opaque_for_xrender_compatibility(self):
        # GTK4 没有 `window.set_opacity()`；"反馈窗口不透明"这条契约在
        # GTK4 里由**完全不透明的 CSS 背景**保证（见 _launch_feedback_window）。
        self.assertNotIn("window.set_opacity", LAUNCH)
        self.assertIn("background-color: #F7FCFA", LAUNCH)
        self.assertNotIn("window.set_opacity(0.0 if animated else 1.0)", LAUNCH)

    def test_xiahai_desktop_marks_brokered_non_desktop_entrypoints_without_recursing(self):
        installer = APPS.split("install_xiahai_xiaoming() {", 1)[1].split("\n}", 1)[0]
        self.assertIn("X-Ming-Launch-Broker=true", installer)
        self.assertIn("Exec=/opt/xiahai-xiaoming/xiahai-xiaoming", installer)


if __name__ == "__main__":
    unittest.main()
