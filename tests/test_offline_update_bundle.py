import hashlib
import importlib.util
import io
import json
import pathlib
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
BUNDLE = ROOT / "assets" / "ming-ota-bundle.py"
PREVIEW = "26.4.5-preview.1"
FORWARD_ROUTES = [
    (PREVIEW, "26.4.5-preview.2"),
    ("26.4.5-preview.2", "26.4.5-preview.10"),
    ("26.4.5-preview-2", "26.4.5-preview-10"),
    ("26.4.5preview2", "26.4.5preview10"),
    ("26.4.5-pre.1", "26.4.5-preview.2"),
    ("26.4.5-preview.01", "26.4.5-preview.002"),
    ("26.4.5-preview.999999999", "26.4.5-beta.1"),
    ("26.4.5-beta.10", "26.4.5-rc.1"),
    ("26.4.5-rc.2", "26.4.5-rc.10"),
    (PREVIEW, "26.4.5"),
    (PREVIEW, "26.4.6"),
    (PREVIEW, "26.5"),
    (PREVIEW, "27.0.0"),
    ("26.4.5", "26.4.6-alpha.1"),
    ("26.4.5", "26.4.5.1-alpha.1"),
    ("26.4.5.2", "26.4.5.10"),
    ("26.4.6", "26.5.0"),
]
REJECTED_ROUTES = [
    (PREVIEW, PREVIEW),
    (PREVIEW, "26.4.5-preview.01"),
    (PREVIEW, "26.4.5-pre.1"),
    ("26.4.5-preview.10", "26.4.5-preview.2"),
    ("26.4.5-preview.2", PREVIEW),
    ("26.4.5", PREVIEW),
    ("26.4.5", "26.4.5.0"),
    ("26.4.5.10", "26.4.5.2"),
    ("26.4.6", "26.4.5"),
    (PREVIEW, "26.4.4"),
    (PREVIEW, "26.4.1"),
    ("26.4.5-preview.0", "26.4.5"),
    ("26.4.5-alpha.99", "26.4.6"),
    ("26.4.5-preview", "26.4.6"),
]


def generated_cli():
    module = (ROOT / "modules" / "06_ota_update.sh").read_text(encoding="utf-8")
    return module.split("cat > /usr/local/bin/ming-update << 'OTACLI'\n", 1)[1].split(
        "\nOTACLI\n", 1
    )[0]


def load_bundle():
    spec = importlib.util.spec_from_file_location("ming_ota_bundle", BUNDLE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OfflineUpdateBundleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle = load_bundle()

    def write_bundle(self, directory, manifest=None, payload=b"payload", member_name="ming-os.iso"):
        manifest = manifest or {
            "schema": "ming.update.bundle.v1",
            "version": "26.4.2",
            "build_id": "2642-rc1-0123456789ab-20260926T120000Z",
            "update_type": "major",
            "base_version": "26.4.1",
            "payload": member_name,
            "payload_size": len(payload),
            "payload_sha256": hashlib.sha256(payload).hexdigest(),
            "signature": "RWQtestsignature",
            "trusted_comment": "Ming OS OTA 26.4.2",
        }
        path = pathlib.Path(directory) / "update.ming-ota"
        with tarfile.open(path, "w") as archive:
            data = json.dumps(manifest, sort_keys=True).encode()
            info = tarfile.TarInfo("manifest.json")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
            info = tarfile.TarInfo(member_name)
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
        return path

    def test_scan_checks_signature_fields_and_reports_payload_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_bundle(directory)
            result = self.bundle.scan_bundle(path, current_version="26.4.1")
        self.assertTrue(result["ok"], result)
        self.assertEqual("26.4.2", result["version"])
        self.assertEqual("ming-os.iso", result["payload"])

    def test_scan_rejects_path_traversal_member(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_bundle(directory, member_name="../payload.bin")
            result = self.bundle.scan_bundle(path, current_version="26.4.1")
        self.assertFalse(result["ok"])
        self.assertEqual("unsafe_archive", result["reason"])

    def test_scan_rejects_downgrade(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_bundle(directory, manifest={
                "schema": "ming.update.bundle.v1", "version": "26.4.0",
                "build_id": "2640-rc1-0123456789ab-20260926T120000Z",
                "update_type": "major", "base_version": "26.4.1",
                "payload": "ming-os.iso",
                "payload_size": 7, "payload_sha256": hashlib.sha256(b"payload").hexdigest(),
                "signature": "RWQtestsignature", "trusted_comment": "Ming OS OTA 26.4.0",
            })
            result = self.bundle.scan_bundle(path, current_version="26.4.1")
        self.assertFalse(result["ok"])
        self.assertEqual("version_not_forward", result["reason"])

    def test_scan_rejects_bundle_for_a_different_base_version(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_bundle(directory, manifest={
                "schema": "ming.update.bundle.v1", "version": "26.4.2",
                "build_id": "2642-rc1-0123456789ab-20260926T120000Z",
                "update_type": "major", "base_version": "26.4.0",
                "payload": "ming-os.iso", "payload_size": 7,
                "payload_sha256": hashlib.sha256(b"payload").hexdigest(),
                "signature": "RWQtestsignature", "trusted_comment": "Ming OS OTA 26.4.2",
            })
            result = self.bundle.scan_bundle(path, current_version="26.4.1")
        self.assertFalse(result["ok"])
        self.assertEqual("incompatible_base_version", result["reason"])

    def test_scan_rejects_non_iso_patch_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_bundle(directory, member_name="payload.deb")
            result = self.bundle.scan_bundle(path, current_version="26.4.1")
        self.assertFalse(result["ok"])
        self.assertEqual("unsupported_update_type", result["reason"])

    def test_scan_rejects_build_id_that_names_a_different_version(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_bundle(directory, manifest={
                "schema": "ming.update.bundle.v1", "version": "26.4.2",
                "build_id": "2641-rc1-0123456789ab-20260926T120000Z",
                "update_type": "major", "base_version": "26.4.1",
                "payload": "ming-os.iso", "payload_size": 7,
                "payload_sha256": hashlib.sha256(b"payload").hexdigest(),
                "signature": "RWQtestsignature", "trusted_comment": "Ming OS OTA 26.4.2",
            })
            result = self.bundle.scan_bundle(path, current_version="26.4.1")
        self.assertFalse(result["ok"])
        self.assertEqual("build_version_mismatch", result["reason"])

    def forward_manifest(self, source=PREVIEW, target="26.4.5", **overrides):
        prefix = re.match(r"[0-9]+(?:\.[0-9]+){1,3}", target).group().replace(".", "")
        label = "preview2" if "preview" in target else "final"
        manifest = {
            "schema": "ming.update.bundle.v1", "version": target,
            "build_id": prefix + "-" + label + "-0123456789ab-20261219T120000Z",
            "update_type": "major", "base_version": source,
            "payload": "ming-os.iso", "payload_size": 7,
            "payload_sha256": hashlib.sha256(b"payload").hexdigest(),
            # This is intentionally NOT a signature. scan is not verification.
            "signature": "fixture-signature-placeholder",
            "trusted_comment": "Ming OS OTA " + target,
        }
        return manifest | overrides

    def scan_forward(self, source=PREVIEW, target="26.4.5", **overrides):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_bundle(directory, self.forward_manifest(source, target, **overrides))
            return self.bundle.scan_bundle(path, current_version=source)

    def test_forward_accepts_preview_sequence_stable_and_future_numeric_versions(self):
        for source, target in FORWARD_ROUTES:
            with self.subTest(source=source, target=target):
                result = self.scan_forward(source, target)
                self.assertTrue(result["ok"], result)
                self.assertEqual(target, result["version"])

    def test_forward_rejects_replay_downgrade_and_sources_before_floor(self):
        for source, target in REJECTED_ROUTES:
            with self.subTest(source=source, target=target):
                result = self.scan_forward(source, target)
                self.assertEqual("version_not_forward", result["reason"], result)

    def test_legacy_sources_cannot_cross_into_forward_line(self):
        for source in ("26.3.0-r1", "26.4-preview.1", "26.4.0", "26.4.1",
                       "26.4.2", "26.4.3", "26.4.4", "26.4.4-rc1"):
            for target in (PREVIEW, "26.4.5-preview.2", "26.4.5", "26.4.6", "26.5"):
                with self.subTest(source=source, target=target):
                    result = self.scan_forward(source, target)
                    self.assertFalse(result["ok"], result)
                    self.assertIn(result["reason"], ("version_not_forward", "invalid_manifest"))

    def test_forward_rejects_unknown_suffix_and_out_of_bounds_numbers_at_both_ends(self):
        invalid = [
            "26.4.5-mystery.99", "26.4.6-mystery", "26.4.6-preview.evil",
            "26.4.6-r1", "26.4.6-preview.1-extra", "26.4.6-RC1",
            "26.4.6-preview.1234567890", "26.4.1234567890", "1234567890.4.6",
            "26.4.6.1234567890", "26.4.6.1.2", "26.4.6-rc..2",
        ]
        for value in invalid:
            for source, target in ((PREVIEW, value), (value, "27.0.0")):
                with self.subTest(source=source, target=target):
                    result = self.scan_forward(source, target)
                    self.assertEqual("invalid_manifest", result["reason"], result)

    def test_forward_build_identity_matches_ab_contract(self):
        spec = importlib.util.spec_from_file_location("offline_test_ab", ROOT / "assets/ming-ota-ab.py")
        ab = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ab)
        suffix = "-0123456789ab-20261219T120000Z"
        for label in ("preview1", "preview.2", "final", "release-1_amd64", "rc1"):
            with self.subTest(label=label):
                build = "2645-" + label + suffix
                ab.validate_identity("26.4.5", build)
                self.assertTrue(self.scan_forward(build_id=build)["ok"])
        invalid = [
            "2646-final" + suffix, "26.4.5-final" + suffix, "2645-" + suffix,
            "2645-_final" + suffix, "2645-.final" + suffix,
            "2645-/final" + suffix, "2645-final", "2645-final-notasha-20261219T120000Z",
            "2645-final-123456-20261219T120000Z",
            "2645-final-" + "a" * 41 + "-20261219T120000Z",
            "2645-final-0123456789ab-yesterday", "2645-final-0123456789ab-20261219T120000",
        ]
        for build in invalid:
            with self.subTest(build=build):
                with self.assertRaises(ab.ContractError):
                    ab.validate_identity("26.4.5", build)
                result = self.scan_forward(build_id=build)
                self.assertFalse(result["ok"], result)

    def test_forward_base_version_is_exact_not_comparator_equivalent(self):
        for base in ("26.4.5-preview.01", "26.4.5-pre.1", "26.4.5", ""):
            with self.subTest(base=base):
                result = self.scan_forward(base_version=base)
                self.assertEqual("incompatible_base_version", result["reason"], result)

    def test_forward_retains_size_hash_and_manifest_gates(self):
        for overrides, reason in [
            ({"payload_size": 8}, "payload_size_mismatch"),
            ({"payload_size": -1}, "payload_size_mismatch"),
            ({"payload_sha256": "0" * 64}, "payload_sha256_mismatch"),
            ({"signature": ""}, "signature_missing"),
            ({"trusted_comment": "Untrusted OTA"}, "signature_missing"),
            ({"schema": "unknown"}, "invalid_manifest"),
            ({"update_type": "patch"}, "unsupported_update_type"),
            ({"payload": "payload.deb"}, "unsupported_update_type"),
            ({"payload": "other.iso"}, "missing_payload"),
        ]:
            with self.subTest(overrides=overrides):
                result = self.scan_forward(**overrides)
                self.assertEqual(reason, result["reason"], result)
        with tempfile.TemporaryDirectory() as directory:
            manifest = self.forward_manifest()
            del manifest["signature"]
            path = self.write_bundle(directory, manifest)
            self.assertEqual("signature_missing", self.bundle.scan_bundle(path, PREVIEW)["reason"])

    def test_forward_retains_archive_safety_and_manifest_size_limit(self):
        for name in ("../payload.iso", "/payload.iso", "nested/payload.iso"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                manifest = self.forward_manifest(payload=name)
                path = self.write_bundle(directory, manifest, member_name=name)
                self.assertEqual("unsafe_archive", self.bundle.scan_bundle(path, PREVIEW)["reason"])
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                path = pathlib.Path(directory) / "linked.ming-ota"
                with tarfile.open(path, "w") as archive:
                    data = json.dumps(self.forward_manifest()).encode()
                    info = tarfile.TarInfo("manifest.json")
                    info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))
                    info = tarfile.TarInfo("ming-os.iso")
                    info.type, info.linkname = kind, "manifest.json"
                    archive.addfile(info)
                self.assertEqual("unsafe_archive", self.bundle.scan_bundle(path, PREVIEW)["reason"])
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_bundle(directory, self.forward_manifest())
            with tarfile.open(path, "a") as archive:
                archive.addfile(tarfile.TarInfo("extra"))
            self.assertEqual("unsafe_archive", self.bundle.scan_bundle(path, PREVIEW)["reason"])
            path = self.write_bundle(directory, self.forward_manifest(notes="x" * (1024 * 1024)))
            self.assertEqual("missing_manifest", self.bundle.scan_bundle(path, PREVIEW)["reason"])
            path = self.write_bundle(directory, self.forward_manifest())
            link = pathlib.Path(directory) / "symlink.ming-ota"
            link.symlink_to(path)
            self.assertEqual("not_bundle", self.bundle.scan_bundle(link, PREVIEW)["reason"])

    def test_forward_extract_paths_recheck_scan_gates(self):
        for target in ("26.4.5-preview.2", "26.4.5", "26.4.6"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as directory:
                manifest = self.forward_manifest(target=target)
                path = self.write_bundle(directory, manifest)
                root = pathlib.Path(directory)
                payload = self.bundle.extract_payload(path, root / "payload", PREVIEW)
                extracted = self.bundle.extract_manifest(path, root / "manifest", PREVIEW)
                self.assertTrue(payload["ok"], payload)
                self.assertTrue(extracted["ok"], extracted)
                self.assertEqual(b"payload", pathlib.Path(payload["payload_path"]).read_bytes())
                self.assertEqual(manifest, json.loads(pathlib.Path(extracted["manifest_path"]).read_text()))
                path = self.write_bundle(directory, manifest, payload=b"tamper!")
                for extract in (self.bundle.extract_payload, self.bundle.extract_manifest):
                    destination = root / "rejected"
                    result = extract(path, destination, PREVIEW)
                    self.assertEqual("payload_sha256_mismatch", result["reason"])
                    self.assertFalse(destination.exists())

    def test_legacy_retains_rc_only_builds_and_numeric_only_ordering(self):
        for source, target, label, reason in [
            ("26.4.1-preview.1", "26.4.1", "rc1", "version_not_forward"),
            ("26.4.1", "26.4.2", "final", "invalid_manifest"),
            ("26.4.1", "26.4.2", "rc1", None),
            ("26.4.0", "26.4.1", "rc4", None),
        ]:
            with self.subTest(source=source, target=target, label=label):
                build = target.replace(".", "") + "-" + label + "-0123456789ab-20261219T120000Z"
                result = self.scan_forward(source, target, build_id=build)
                if reason:
                    self.assertEqual(reason, result["reason"], result)
                else:
                    self.assertTrue(result["ok"], result)

    def test_forward_parser_and_ordering_match_generated_shell(self):
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bash required for shell parser parity")
        prefix = generated_cli().split('case "${1:-help}" in', 1)[0]
        values = {value for pair in FORWARD_ROUTES + REJECTED_ROUTES for value in pair}
        values.update(("26.4.6-unknown", "26.4.6-r1", "26.4.6-preview.evil",
                       "26.4.6-preview.1234567890", "26.4.1234567890"))
        with tempfile.TemporaryDirectory() as directory:
            script = pathlib.Path(directory) / "parity.sh"
            script.write_text(prefix + '\nif [[ "$#" == 1 ]]; then ota_version_parts "$1"; '
                              'else version_is_strictly_newer "$1" "$2"; fi\n')
            for value in sorted(values):
                with self.subTest(value=value):
                    parsed = self.bundle._forward_version(value)
                    result = subprocess.run([bash, str(script), value], stdout=subprocess.PIPE,
                                            stderr=subprocess.PIPE, universal_newlines=True, timeout=10)
                    if parsed is None:
                        self.assertNotEqual(0, result.returncode)
                    else:
                        self.assertEqual(0, result.returncode, result.stderr)
                        self.assertEqual(parsed, tuple(map(int, result.stdout.split())))
            for source, target in FORWARD_ROUTES + REJECTED_ROUTES:
                with self.subTest(source=source, target=target):
                    result = subprocess.run([bash, str(script), source, target],
                                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                            universal_newlines=True, timeout=10)
                    expected = self.bundle._forward_version(target) > self.bundle._forward_version(source)
                    self.assertEqual(expected, result.returncode == 0, result.stderr)

    def test_real_cli_verifies_forward_bundles_with_disposable_fixture_key(self):
        for command in ("bash", "jq", "minisign"):
            if not shutil.which(command):
                self.skipTest(command + " required for real offline CLI verification")
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            # Only these disposable fixture keys are generated/read; never release keys.
            secret, public = root / "fixture.key", root / "fixture.pub"
            subprocess.run(["minisign", "-G", "-W", "-s", str(secret), "-p", str(public)],
                           check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
            shell = generated_cli()
            for old, new in [
                ('readonly OFFLINE_BUNDLE_TOOL="/usr/lib/ming-os/ming-ota-bundle.py"',
                 "readonly OFFLINE_BUNDLE_TOOL=" + shlex.quote(str(BUNDLE))),
                ('readonly OTA_RELEASE_PUBLIC_KEY="/etc/ming-update/ota-release.minisign.pub"',
                 "readonly OTA_RELEASE_PUBLIC_KEY=" + shlex.quote(str(public))),
                ('case "${1:-help}" in',
                 "current_version() { printf '%s\\n' " + shlex.quote(PREVIEW) + "; }\n"
                 'case "${1:-help}" in'),
            ]:
                self.assertEqual(1, shell.count(old))
                shell = shell.replace(old, new)
            script = root / "ming-update"
            script.write_text(shell)

            def run_cli(path):
                return subprocess.run([shutil.which("bash"), str(script), "offline-scan", "--json", str(path)],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      universal_newlines=True, timeout=15)

            for target in ("26.4.5-preview.2", "26.4.5", "26.4.6"):
                with self.subTest(target=target):
                    manifest = self.forward_manifest(target=target)
                    canonical, signature = root / "canonical.json", root / "manifest.minisig"
                    canonical.write_bytes(subprocess.check_output(
                        ["jq", "del(.signature, .minisign_signature)"],
                        input=json.dumps(manifest, sort_keys=True).encode(), timeout=10))
                    subprocess.run(["minisign", "-S", "-s", str(secret), "-m", str(canonical),
                                    "-x", str(signature), "-t", manifest["trusted_comment"]],
                                   check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
                    manifest["signature"] = signature.read_text()
                    path = self.write_bundle(directory, manifest)
                    result = run_cli(path)
                    self.assertEqual(0, result.returncode, result.stderr)
                    self.assertTrue(json.loads(result.stdout)["ok"])
                    self.assertEqual(target, json.loads(result.stdout)["version"])
                    for changes in ({"release_notes": "tampered"}, {"signature": "forged-signature"}):
                        with self.subTest(changes=changes):
                            path = self.write_bundle(directory, manifest | changes)
                            # Read-only scan is deliberately not called "verified".
                            self.assertTrue(self.bundle.scan_bundle(path, PREVIEW)["ok"])
                            result = run_cli(path)
                            self.assertNotEqual(0, result.returncode, result.stdout)
                            self.assertEqual("signature_invalid", json.loads(result.stdout)["reason"])
                    path = self.write_bundle(directory, manifest, payload=b"tamper!")
                    result = run_cli(path)
                    self.assertNotEqual(0, result.returncode)
                    self.assertEqual("payload_sha256_mismatch", json.loads(result.stdout)["reason"])


if __name__ == "__main__":
    unittest.main()
