from datetime import datetime, timezone
import gzip
import hashlib
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location(
    "audit", Path(__file__).resolve().parents[1] / "assets/ming-vscode-audit.py")
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)
DIGEST = "f" * 64
NOW = datetime(2026, 12, 12, 19, 30, tzinfo=timezone.utc)


def record(version, package="code", path=None, architecture="amd64"):
    return (
        f"Package: {package}\nArchitecture: {architecture}\nVersion: {version}\n"
        f"Filename: {path or f'pool/main/c/code/code_{version}_amd64.deb'}\n"
        f"Size: 60\nInstalled-Size: 100\nSHA256: {DIGEST}\n"
    )


def manifest(*stanzas):
    data = gzip.compress("\n".join(stanzas).encode())
    return audit.package_listing(data, hashlib.sha256(data).hexdigest())


class VsCodeAudit(unittest.TestCase):
    def test_newest_code_stable_not_first_and_ignore_other_packages_and_architecture(self):
        result = manifest(record("1.77.3-111"), record("1.150.0-555"), record("2.10.0-123", "code-insiders"),
                          record("3.40.0-123", architecture="arm64"))
        self.assertEqual(result["version"], "1.150.0-555")

    def test_no_noncanonical_paths_or_duplicate_latest(self):
        with self.assertRaises(audit.AuditError):
            manifest(record("1.150.0-555", path="../code.deb"))
        with self.assertRaises(audit.AuditError):
            manifest(record("1.150.0-555"), record("1.150.0-555"))

    def test_tamper_rejected_before_decoding(self):
        with self.assertRaises(audit.AuditError):
            audit.package_listing(b"not a signed package index", DIGEST)

    def test_signed_release_freshness_and_pinned_sha256_section(self):
        prefix = "Suite: stable\nArchitectures: amd64 all\n"
        valid_since = "Date: Sat, 12 Dec 2026 06:28:28 +0000\n"
        suffix = f"SHA256:\n {DIGEST} 123 {audit.INDEX}\nSHA512:\n garbage 123 {audit.INDEX}\n"
        self.assertEqual(audit.release_index(prefix + valid_since + suffix, NOW), (DIGEST, 123))
        with self.assertRaises(audit.AuditError):
            audit.release_index(prefix + "Date: Fri, 20 Nov 2026 06:28:28 +0000\n" + suffix, NOW)


if __name__ == "__main__":
    unittest.main()
