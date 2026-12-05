import json
import os
import pathlib
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
OTA = ROOT / "modules" / "06_ota_update.sh"
GIT_BASH = pathlib.Path(r"C:\Program Files\Git\bin\bash.exe")


def git_path(path):
    value = str(path.resolve()).replace("\\", "/")
    return "/%s%s" % (value[0].lower(), value[2:])


def generated_cli():
    module = OTA.read_text(encoding="utf-8")
    marker = "cat > /usr/local/bin/ming-update << 'OTACLI'\n"
    return module.split(marker, 1)[1].split("\nOTACLI\n", 1)[0]


def generated_cli_prefix():
    return generated_cli().split('case "${1:-help}" in', 1)[0]


class Ota2641CompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not GIT_BASH.is_file():
            raise unittest.SkipTest("Git Bash is unavailable")
        cls.cli = generated_cli()
        cls.cli_prefix = generated_cli_prefix()

    def route(self, source, target, source_build_id="", target_build_id=""):
        with tempfile.TemporaryDirectory(prefix="ming-ota-2641-") as directory:
            script = pathlib.Path(directory) / "route.sh"
            script.write_text(
                self.cli_prefix + '\nvalidate_update_route "$@"\n',
                encoding="utf-8",
                newline="\n",
            )
            return subprocess.run(
                [str(GIT_BASH), git_path(script), source, target, source_build_id, target_build_id],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )

    def check(
        self,
        source,
        *,
        source_build_id="",
        target_version="26.4.1",
        target_build_id="2641-rc4-550d0b83a3a2-20260826T103412Z",
    ):
        response = json.dumps({
            "schema": "ming.update.discovery.v1",
            "available": True,
            "delivery": "iso",
            "capability": "transactional-slot-v1",
            "has_update": True,
            "ready": True,
            "version": target_version,
            "build_id": target_build_id,
            "update_type": "major",
            "download_url": "https://ming.sca-hub.cn/download/ming-os-26.4.1.iso",
            "checksum": "a" * 64,
            "signature": "RWQtestsignature",
            "trusted_comment": "Ming OS OTA test",
            "release_notes": "26.4.1 compatibility test",
        })
        with tempfile.TemporaryDirectory(prefix="ming-ota-check-") as directory:
            root = pathlib.Path(directory)
            config = root / "config"
            cache = root / "cache"
            public_key = root / "ota-release.pub"
            config.mkdir()
            cache.mkdir()
            public_key.write_text("untrusted comment: test\nRWQtest\n", encoding="utf-8")
            cli = self.cli.replace(
                'readonly CONFIG_DIR="/etc/ming-update"',
                'readonly CONFIG_DIR="%s"' % git_path(config),
            ).replace(
                'readonly CACHE_DIR="/var/cache/ming-update"',
                'readonly CACHE_DIR="%s"' % git_path(cache),
            ).replace(
                'readonly OTA_RELEASE_PUBLIC_KEY="/etc/ming-update/ota-release.minisign.pub"',
                'readonly OTA_RELEASE_PUBLIC_KEY="%s"' % git_path(public_key),
            ).replace(
                'current_version() {\n    cat /etc/ming-version 2>/dev/null || echo "unknown"\n}',
                'current_version() { printf "%s\\n" "%s"; }' % ("%s", source),
            )
            if source_build_id:
                cli = cli.replace(
                    'current_build_id() {\n    jq -r \'.build_id // empty\' /etc/ming-os-build.json 2>/dev/null || true\n}',
                    'current_build_id() { printf "%s\\n" "%s"; }' % ("%s", source_build_id),
                )
            injected = '''
check_network() { return 0; }
api_url() { printf '%s\\n' "https://test.invalid"; }
curl() { printf '%s' "${MING_TEST_RESPONSE}"; }
minisign() { return 0; }
'''
            cli = cli.replace('case "${1:-help}" in', injected + '\ncase "${1:-help}" in')
            script = root / "ming-update"
            script.write_text(cli, encoding="utf-8", newline="\n")
            result = subprocess.run(
                [str(GIT_BASH), git_path(script), "check"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                env={**os.environ, "MING_TEST_RESPONSE": response},
            )
            cached = cache / "update_info.json"
            contents = cached.read_text(encoding="utf-8") if cached.exists() else ""
        return result, contents

    def test_accepts_rc_build_forward_route_with_same_public_version(self):
        result = self.route(
            "26.4.1",
            "26.4.1",
            "2641-rc3-054c2a2355ed-20260824T095743Z",
            "2641-rc4-550d0b83a3a2-20260826T103412Z",
        )
        self.assertEqual(0, result.returncode, result.stderr)

    def test_rejects_rc_build_replay_or_downgrade_with_same_public_version(self):
        cases = (
            (
                "2641-rc4-550d0b83a3a2-20260826T103412Z",
                "2641-rc4-550d0b83a3a2-20260826T103412Z",
            ),
            (
                "2641-rc4-550d0b83a3a2-20260826T103412Z",
                "2641-rc3-054c2a2355ed-20260824T095743Z",
            ),
            (
                "2641-rc3-054c2a2355ed-20260824T095743Z",
                "",
            ),
            (
                "2641-rc3-054c2a2355ed-20260824T095743Z",
                "2642-rc4-550d0b83a3a2-20260826T103412Z",
            ),
        )
        for source_build_id, target_build_id in cases:
            with self.subTest(source_build_id=source_build_id, target_build_id=target_build_id):
                result = self.route("26.4.1", "26.4.1", source_build_id, target_build_id)
                self.assertNotEqual(0, result.returncode)

    def test_accepts_every_supported_2641_source_family(self):
        for source in (
            "26.3",
            "26.3.0-r1",
            "26.3.99",
            "26.4-preview.1",
            "26.4",
            "26.4.0",
            "26.4.0-r1",
            "26.4.1-rc1",
        ):
            with self.subTest(source=source):
                result = self.route(source, "26.4.1")
                self.assertEqual(0, result.returncode, result.stderr)

    def test_rejects_unsupported_or_non_advancing_2641_routes(self):
        for source, target in (
            ("26.2.99", "26.4.1"),
            ("26.3evil", "26.4.1"),
            ("26.4.1", "26.4.1"),
            ("26.4.2", "26.4.1"),
            ("26.3.2", "26.4.2"),
        ):
            with self.subTest(source=source, target=target):
                result = self.route(source, target)
                self.assertNotEqual(0, result.returncode)

    def test_rejects_non_forward_routes_outside_the_2641_target(self):
        for source, target in (
            ("26.4.1", "26.3.9"),
            ("26.3.9", "26.3.8"),
            ("26.3.9", "26.3.9"),
        ):
            with self.subTest(source=source, target=target):
                result = self.route(source, target)
                self.assertNotEqual(0, result.returncode)

    def test_ming_test_response_does_not_bypass_unsigned_manifest_verification(self):
        with tempfile.TemporaryDirectory(prefix="ming-ota-signature-") as directory:
            root = pathlib.Path(directory)
            public_key = root / "ota-release.pub"
            manifest = root / "unsigned.json"
            script = root / "verify.sh"
            public_key.write_text("untrusted comment: test\nRWQtest\n", encoding="utf-8")
            manifest.write_text(
                json.dumps({
                    "has_update": True,
                    "ready": True,
                    "version": "26.4.1",
                    "update_type": "major",
                    "download_url": "https://ming.sca-hub.cn/download/ming-os-26.4.1.iso",
                    "checksum": "a" * 64,
                }),
                encoding="utf-8",
            )
            cli = self.cli.replace(
                'readonly OTA_RELEASE_PUBLIC_KEY="/etc/ming-update/ota-release.minisign.pub"',
                'readonly OTA_RELEASE_PUBLIC_KEY="%s"' % git_path(public_key),
            )
            prefix = cli.split('case "${1:-help}" in', 1)[0]
            script.write_text(
                prefix + '\nverify_signed_ota_manifest "${MING_TEST_MANIFEST}"\n',
                encoding="utf-8",
                newline="\n",
            )
            result = subprocess.run(
                [str(GIT_BASH), git_path(script)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                env={
                    **os.environ,
                    "MING_TEST_RESPONSE": "test response must not bypass signatures",
                    "MING_TEST_MANIFEST": git_path(manifest),
                },
            )

        self.assertNotEqual(0, result.returncode)
        self.assertIn("signature", result.stderr.lower())

    def test_check_caches_a_2641_manifest_for_eligible_sources(self):
        for source in ("26.3.0-r1", "26.4-preview.1", "26.4.0"):
            with self.subTest(source=source):
                result, cached = self.check(source)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual("26.4.1", json.loads(cached)["version"])

    def test_check_caches_same_version_rc_build_when_build_id_advances(self):
        result, cached = self.check(
            "26.4.1",
            source_build_id="2641-rc3-054c2a2355ed-20260824T095743Z",
            target_build_id="2641-rc4-550d0b83a3a2-20260826T103412Z",
        )
        self.assertEqual(0, result.returncode, result.stderr)
        cached_manifest = json.loads(cached)
        self.assertEqual("26.4.1", cached_manifest["version"])
        self.assertEqual(
            "2641-rc4-550d0b83a3a2-20260826T103412Z",
            cached_manifest["build_id"],
        )

    def test_check_rejects_an_unsupported_2641_source_before_caching(self):
        result, cached = self.check("26.2.99")
        self.assertNotEqual(0, result.returncode)
        self.assertEqual("", cached)

    def test_route_guard_is_rechecked_before_cache_or_privileged_mutation(self):
        module = OTA.read_text(encoding="utf-8")
        check = module.split("check_update() {", 1)[1].split("download_update() {", 1)[0]
        download = module.split("download_update() {", 1)[1].split("install_update() {", 1)[0]
        install = module.split("install_update() {", 1)[1].split("manifest_apply_identity() {", 1)[0]
        apply = module.split("apply_update() {", 1)[1].split("auto_shutdown_update() {", 1)[0]

        self.assertIn('validate_update_route "${version}" "${new_version}"', check)
        self.assertIn('validate_update_route "$(current_version)" "${version}"', download)
        self.assertIn('validate_update_route "$(current_version)" "${version}"', install)
        self.assertIn('validate_update_route "$(current_version)" "${target_version}"', apply)

    def test_preferred_server_validation_failure_does_not_persist_legacy_server(self):
        migration = self.cli.split("maybe_migrate_update_server() {", 1)[1].split(
            "check_network() {", 1)[0]
        self.assertNotIn("set_config '.update_server' \"${LEGACY_UPDATE_SERVER}\"", migration)
        self.assertIn("系统 OTA 清单", migration)

    def test_valid_json_without_system_ota_signature_is_not_retried_on_legacy_domain(self):
        check = self.cli.split("check_update() {", 1)[1].split("download_update() {", 1)[0]
        self.assertIn("classify_ota_response", check)
        self.assertIn("服务器尚未发布可信的系统 OTA 清单", check)
        signature_branch = check.split("classify_ota_response", 1)[1]
        self.assertNotIn("legacy_api_url", signature_branch)

    def test_schema_requires_the_system_discovery_contract(self):
        schema = self.cli.split("validate_ota_discovery_schema() {", 1)[1].split(
            "verify_signed_ota_manifest() {", 1)[0]
        self.assertIn('ming.update.discovery.v1', schema)
        self.assertIn('validate_ota_manifest_schema', schema)


if __name__ == "__main__":
    unittest.main()
