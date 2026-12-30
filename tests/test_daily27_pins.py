import datetime
import gzip
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/qa/daily27"))
import pins_inspect as inspect
import pins_source as source


class ManifestTests(unittest.TestCase):
    def test_reviewed_pairs_are_distinct(self):
        self.assertEqual(set(source.POLICY),
                         {"edge", "vscode", "typora", "onlyoffice", "siyuan", "obsidian", "esearch", "cherrystudio"})
        for name in source.POLICY:
            with self.subTest(name=name):
                rows, gh_rows = source.candidates(name)
                self.assertEqual(len(rows), 2)
                self.assertNotEqual(rows[0]["sha256"], rows[1]["sha256"])
                self.assertNotEqual(rows[0]["version"], rows[1]["version"])
                if name == "onlyoffice":
                    self.assertEqual([x["sha256"] for x in rows],
                                     [x["sha256"] for x in gh_rows])

    def test_request_is_bounded_and_unique(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "request"
            p.write_text(json.dumps({"brands": ["edge", "siyuan"]}))
            self.assertEqual(source.request_names(p), ["edge", "siyuan"])
            for value in (
                {"brands": ["edge", "edge"]},
                {"brands": ["invalid"]},
                {"brands": []},
                {"brands": ["edge"], "source": "https://example.invalid"},
                ["edge"],
            ):
                p.write_text(json.dumps(value))
                with self.subTest(value=value), self.assertRaises(source.AuditError):
                    source.request_names(p)

    def test_manifest_cannot_replace_publisher_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "manifest"
            doc = json.loads(source.MANIFEST.read_text())
            app = next(x for x in doc["applications"] if x["app_id"] == "edge")
            app["apt"]["versions"][0]["url"] = "https://other.invalid/package.deb"
            p.write_text(json.dumps(doc))
            with self.assertRaisesRegex(source.AuditError, "invalid-url"):
                source.candidates("edge", p)

    def test_manifest_cannot_disagree_with_onlyoffice_release_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "manifest"
            doc = json.loads(source.MANIFEST.read_text())
            app = next(x for x in doc["applications"] if x["app_id"] == "onlyoffice")
            app["github"][0]["sha256"] = "0" * 64
            p.write_text(json.dumps(doc))
            with self.assertRaisesRegex(source.AuditError, "manifest-crosscheck"):
                source.candidates("onlyoffice", p)

    def test_no_actual_download_can_start_on_local_host(self):
        row = source.candidates("edge")[0][0]
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "fixture.deb"
            with patch.dict(source.os.environ, {}, clear=True):
                with patch.object(source, "open_url") as opener:
                    with self.assertRaisesRegex(source.AuditError, "ci-only"):
                        source.download(row, p)
                    opener.assert_not_called()
            self.assertFalse(p.exists())


class TransportTests(unittest.TestCase):
    def test_reject_credentials_http_and_unreviewed_queries(self):
        hosts = {"example.org"}
        for url in (
            "http://example.org/package",
            "https://name:pass@example.org/package",
            "https://example.org:123/package",
            "https://example.org/package?download=fixture",
            "https://example.org/package#fragment",
            "https://bad.example/package",
        ):
            with self.subTest(url=url), self.assertRaises(source.AuditError):
                source.safe_url(url, hosts)

    def test_relative_index_path(self):
        self.assertEqual(source.relative_path("./pool/deb/pkg.deb"), "pool/deb/pkg.deb")
        for path in ("../pkg.deb", "/pool/deb/pkg.deb", "pool/../../other.deb", "a%2f.."):
            with self.subTest(path=path), self.assertRaises(source.AuditError):
                source.relative_path(path)

    def test_apt_redirects_denied(self):
        url = "https://example.org/repo/pkg.deb"
        handler = source.RedirectPolicy(url, {"example.org"}, github=False)
        with self.assertRaisesRegex(source.AuditError, "redirect-denied"):
            handler.redirect_request(urllib.request.Request(url), None, 302, "", {},
                                     "https://example.org/other.deb")

    def test_only_official_github_assets_redirect(self):
        url = "https://github.com/example/repo/releases/download/v1/pkg.deb"
        handler = source.RedirectPolicy(url, source.GH_BINARY_HOSTS, github=True)
        request = urllib.request.Request(url)
        allowed = "https://release-assets.githubusercontent.com/id/pkg.deb?fixture=public"
        new = handler.redirect_request(request, None, 302, "", {}, allowed)
        self.assertEqual(new.full_url, allowed)
        with self.assertRaises(source.AuditError):
            handler.redirect_request(request, None, 302, "", {}, "https://example.org/pkg.deb")
        handler.redirect_request(new, None, 302, "", {},
                                 "https://objects.githubusercontent.com/second")
        with self.assertRaisesRegex(source.AuditError, "redirect-denied"):
            handler.redirect_request(new, None, 302, "", {},
                                     "https://objects.githubusercontent.com/third")

    def test_transport_does_not_retry_access_denied(self):
        for code in (401, 403, 404, 429):
            error = source.urllib.error.HTTPError("https://example.org", code, "", {}, None)
            self.assertFalse(source.transient(error))
        self.assertTrue(source.transient(source.urllib.error.URLError("temporary")))

    def test_ci_credential_is_only_for_reviewed_public_metadata_routes(self):
        token = "synthetic-test-credential"
        api_url = "https://api.github.com/repos/obsidianmd/obsidian-releases/releases/tags/v1.16.2"
        with patch.dict(source.os.environ, {"DAILY27_GITHUB_API_TOKEN": token}, clear=True), \
                patch.object(source, "guarded_runner") as guard:
            headers = source.request_headers(api_url)
            self.assertEqual(headers["Authorization"], "Bearer " + token)
            guard.assert_called_once()
            for url in (
                "https://github.com/obsidianmd/obsidian-releases/releases/download/v1.16.2/file.deb",
                "https://release-assets.githubusercontent.com/id/pkg.deb?test=fixture",
                "https://raw.githubusercontent.com/siyuan-note/siyuan/v3.9.1/LICENSE",
                "https://packages.microsoft.com/keys/microsoft.asc",
            ):
                with self.subTest(url=url):
                    self.assertNotIn("Authorization", source.request_headers(url))
            for url in (
                "https://api.github.com/repos/private/repo/releases/tags/v1.16.2",
                "https://api.github.com/repos/obsidianmd/obsidian-releases/releases",
                api_url + "?extra=fixture",
            ):
                with self.subTest(url=url), self.assertRaises(source.AuditError):
                    source.request_headers(url)

    def test_authentication_never_follows_redirect_or_enters_error_report(self):
        token = "synthetic-test-credential"
        url = "https://github.com/example/repo/releases/download/v1/pkg.deb"
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token})
        handler = source.RedirectPolicy(url, source.GH_BINARY_HOSTS, github=True)
        with self.assertRaisesRegex(source.AuditError, "redirect-denied"):
            handler.redirect_request(req, None, 302, "", {},
                                     "https://release-assets.githubusercontent.com/pkg.deb")
        error = source.urllib.error.HTTPError("https://example.org/?fixture=" + token,
                                             403, token, {}, None)
        self.assertNotIn(token, json.dumps(source.failure_code(error)))


class SignedIndexTests(unittest.TestCase):
    NOW = datetime.datetime(2026, 12, 29, tzinfo=datetime.timezone.utc)
    FPR = "A" * 40
    SUBKEY = "B" * 40

    def make_release(self, digest, size, date="Tue, 29 Dec 2026 00:00:00 +0000",
                     extra=""):
        return (f"Origin: Example\nSuite: stable\nDate: {date}\n"
                f"{extra}SHA256:\n {digest} {size} main/binary-amd64/Packages.gz\n").encode()

    def fixture_rows(self):
        policy = source.POLICY["edge"]
        rows = []
        lines = []
        for i in ("2", "1"):
            filename = f"pool/main/m/microsoft-edge-stable/microsoft-edge-stable_{i}_amd64.deb"
            sha = i * 64
            rows.append({"version": i, "sha256": sha, "bytes": 123,
                         "url": policy["repo"] + "/" + filename})
            lines.append(f"Package: microsoft-edge-stable\nVersion: {i}\nArchitecture: amd64\n"
                         f"Filename: {filename}\nSize: 123\nSHA256: {sha}\n")
        return policy, rows, "\n".join(lines).encode()

    def test_signed_release_and_index_fields(self):
        policy, rows, index = self.fixture_rows()
        compressed = gzip.compress(index)
        digest = hashlib.sha256(compressed).hexdigest()
        expected, dates = source.signed_index(self.make_release(digest, len(compressed)),
                                              policy, now=self.NOW)
        self.assertEqual(expected, (digest, len(compressed)))
        self.assertFalse(dates["valid_until_declared"])
        objects = source.indexed_packages(compressed, policy, rows)
        self.assertEqual([x["version"] for x in objects], ["2", "1"])

    def test_signed_release_wrong_suite_and_expiration_rejected(self):
        signed = self.make_release("a"*64, 100)
        policy = source.POLICY["edge"]
        with self.assertRaisesRegex(source.AuditError, "release-suite"):
            source.signed_index(signed.replace(b"Suite: stable", b"Suite: unstable"),
                                policy, self.NOW)
        expired = self.make_release("a"*64, 100,
                                   extra="Valid-Until: Mon, 28 Dec 2026 00:00:00 +0000\n")
        with self.assertRaisesRegex(source.AuditError, "release-expired"):
            source.signed_index(expired, policy, self.NOW)
        duplicate = signed + b" " + b"b"*64 + b" 100 main/binary-amd64/Packages.gz\n"
        with self.assertRaisesRegex(source.AuditError, "release-index"):
            source.signed_index(duplicate, policy, self.NOW)

    def test_signed_index_disagrees_with_reviewed_pins(self):
        policy, rows, content = self.fixture_rows()
        modified = content.replace(b"Size: 123", b"Size: 444", 1)
        with self.assertRaisesRegex(source.AuditError, "index-package-identity"):
            source.indexed_packages(gzip.compress(modified), policy, rows)
        with self.assertRaisesRegex(source.AuditError, "index-package-missing"):
            source.indexed_packages(gzip.compress(content.replace(b"amd64", b"arm64")), policy, rows)
        with self.assertRaisesRegex(source.AuditError, "index-package-missing"):
            source.indexed_packages(gzip.compress(content+b"\n\n"+content), policy, rows)

    def test_signature_status_requires_known_primary_and_sha2(self):
        good = (f"[GNUPG:] VALIDSIG {self.SUBKEY} 2026-12-29 1234567890 "
                f"0 4 0 1 8 01 {self.FPR}\n").encode()
        verified = source.signature_status(good, {self.FPR})
        self.assertEqual(verified[0]["primary_fingerprint"], self.FPR)
        with self.assertRaisesRegex(source.AuditError, "gpg-signer"):
            source.signature_status(good, {"C"*40})
        with self.assertRaisesRegex(source.AuditError, "gpg-signature"):
            source.signature_status(good.replace(b" 1 8 01 ", b" 1 2 01 "), {self.FPR})
        with self.assertRaisesRegex(source.AuditError, "gpg-rejected"):
            source.signature_status(good+b"[GNUPG:] REVKEYSIG fixture\n", {self.FPR})

    def test_primary_key_parser_does_not_promote_subkey(self):
        records = [
            "pub:::::::::",
            "fpr:::::::::" + self.FPR,
            "sub:::::::::",
            "fpr:::::::::" + self.SUBKEY,
        ]
        self.assertEqual(source.primary_fingerprints("\n".join(records).encode()),
                         [self.FPR])

    @unittest.skipUnless(shutil.which("gpg") and shutil.which("gpgv"),
                         "local host has no GPG tools")
    def test_real_gpg_verification_on_ephemeral_fixture(self):
        # Never touches a real keyring, publisher key or production signature.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir(mode=0o700)
            base = ["gpg", "--no-options", "--batch", "--no-tty",
                    "--homedir", str(home), "--pinentry-mode", "loopback", "--passphrase", ""]
            options = dict(check=True, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, timeout=25)
            subprocess.run([*base, "--quick-generate-key", "Ming QA fixture <test@example.invalid>",
                            "ed25519", "sign", "1d"], **options)
            listed = subprocess.run([*base, "--with-colons", "--list-keys"], **options).stdout
            fingerprint = source.primary_fingerprints(listed)[0]
            key = subprocess.run([*base, "--export", fingerprint], **options).stdout
            release = root / "Release"
            fixture = self.make_release("d"*64, 47)
            release.write_bytes(fixture)
            signed = root / "InRelease"
            subprocess.run([*base, "--digest-algo", "SHA256", "--output", str(signed),
                            "--clearsign", str(release)], **options)
            policy = {"key_sha": hashlib.sha256(key).hexdigest(),
                      "fingerprint": fingerprint, "key_reference": "synthetic"}
            clear, proof = source.verify_release(policy, key, signed.read_bytes())
            self.assertEqual(clear, fixture)
            self.assertTrue(proof["signature_verified"])
            self.assertEqual(proof["actual_primary_fingerprint"], fingerprint)
            tampered = signed.read_bytes().replace(b"Origin: Example", b"Origin: Altered")
            with self.assertRaises(source.AuditError):
                source.verify_release(policy, key, tampered)


class GithubTests(unittest.TestCase):
    def fixture(self):
        policy = source.POLICY["obsidian"]
        rows, _ = source.candidates("obsidian")
        replies = {}
        for row in rows:
            tag = row["version"]
            replies[f"https://api.github.com/repos/{policy['github']}/releases/tags/{tag}"] = {
                "tag_name": tag, "draft": False, "prerelease": False,
                "assets": [{"id": row["asset_id"], "name": row["url"].rsplit("/", 1)[-1],
                            "browser_download_url": row["url"], "size": row["bytes"],
                            "digest": "sha256:" + row["sha256"]}],
            }
        return policy, rows, replies

    def test_github_release_checks_exact_asset_digest(self):
        policy, rows, replies = self.fixture()
        reader = lambda url, limit: json.dumps(replies[url]).encode()
        proof = source.github_proof(policy, rows, reader)
        self.assertEqual(len(proof), 2)
        self.assertTrue(all(p["publisher_release_digest_verified"] for p in proof))
        self.assertTrue(all(not p["independent_signature_verified"] for p in proof))
        next(iter(replies.values()))["assets"][0]["digest"] = "sha256:" + "0" * 64
        with self.assertRaisesRegex(source.AuditError, "github-identity"):
            source.github_proof(policy, rows, reader)

    def test_github_prerelease_rejected(self):
        policy, rows, replies = self.fixture()
        next(iter(replies.values()))["prerelease"] = True
        with self.assertRaisesRegex(source.AuditError, "github-release"):
            source.github_proof(policy, rows, lambda url, limit: json.dumps(replies[url]).encode())

    def test_github_source_license_requires_exact_pinned_text(self):
        policy, rows, replies = self.fixture()
        license_data = b"GNU AFFERO GENERAL PUBLIC LICENSE\nVersion 3\nsynthetic fixture\n"
        policy = {**policy, "source_license": "AGPL-3.0",
                  "source_license_sha256": hashlib.sha256(license_data).hexdigest()}

        def read(url, limit):
            return license_data if url.startswith("https://raw.githubusercontent.com/") else json.dumps(replies[url]).encode()

        proof = source.github_proof(policy, rows, read)
        self.assertTrue(all(p["source_license"]["sha256"] == policy["source_license_sha256"]
                            for p in proof))
        with self.assertRaisesRegex(source.AuditError, "source-license"):
            source.github_proof({**policy, "source_license_sha256": "0"*64}, rows, read)


def fixture_tar(entries):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        for name, data, mode, uid, link in entries:
            info = tarfile.TarInfo(name)
            info.mode = mode
            info.uid = uid
            if link is not None:
                info.type = tarfile.SYMTYPE
                info.linkname = link
                tar.addfile(info)
            else:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    stream.seek(0)
    return tarfile.open(fileobj=stream, mode="r|")


class OfflineArchiveTests(unittest.TestCase):
    def audit(self, command="code %U", wrapper=b"#!/bin/sh\nexec echo fixture\n",
              executable_uid=0):
        audit = inspect.ArchiveReview(source.POLICY["vscode"])
        controls = [("./postinst", b"#!/bin/sh\ncurl fixture\nsystemctl daemon-reload\n", 0o755, 0, None)]
        others = [
            ("./usr/bin/code", b"", 0o777, 0, "../share/code/code"),
            ("./usr/share/code/code", wrapper, 0o755, executable_uid, None),
            ("./usr/share/applications/com.microsoft.VSCode.desktop",
             f"[Desktop Entry]\nType=Application\nExec={command}\n".encode(), 0o644, 0, None),
            ("./usr/share/doc/code/copyright", b"fixture licence text\n", 0o644, 0, None),
            ("./etc/apt/sources.list.d/code.sources", b"fixture content\n", 0o644, 0, None),
        ]
        with fixture_tar(controls) as tar:
            audit.scan(tar, "control")
        with fixture_tar(others) as tar:
            audit.scan(tar, "data")
        return audit.result()

    def test_extracts_only_static_security_and_license_evidence(self):
        result = self.audit()
        self.assertTrue(result["primary_entry_passed"])
        self.assertEqual(result["primary_desktop_ids"], ["com.microsoft.VSCode.desktop"])
        self.assertEqual(result["launchers"][0]["target"]["resolved_path"], "/usr/share/code/code")
        self.assertIn("network_acquisition", result["maintainer_scripts"]["postinst"]["features"])
        self.assertIn("system_service", result["maintainer_scripts"]["postinst"]["features"])
        self.assertIn("apt_configuration", result["sensitive_paths"])
        self.assertTrue(result["static_features_require_review"])
        self.assertEqual(result["license_evidence"]["matched_paths"], 1)
        self.assertFalse(result["license_evidence"]["complete_license_clearance"])
        self.assertNotIn("curl fixture", json.dumps(result))
        self.assertNotIn("Exec=code", json.dumps(result))

    def test_desktop_no_sandbox_is_not_validated(self):
        result = self.audit(command="code --no-sandbox %U")
        self.assertFalse(result["primary_entry_passed"])
        self.assertEqual(result["primary_entry_failures"][0]["failure"]["reason"],
                         "desktop-sandbox-disabled")

    def test_wrapper_sandbox_option_requires_review(self):
        result = self.audit(wrapper=b"#!/bin/sh\nexec code --disable-setuid-sandbox\n")
        self.assertFalse(result["primary_entry_passed"])
        self.assertEqual(result["primary_entry_failures"][0]["failure"]["reason"],
                         "launcher-sandbox-review-required")

    def test_nonroot_executable_is_not_validated(self):
        result = self.audit(executable_uid=1000)
        self.assertFalse(result["primary_entry_passed"])
        self.assertEqual(result["nonroot_executables"], 1)
        self.assertEqual(result["primary_entry_failures"][0]["failure"]["reason"], "launcher-owner")

    def test_unsafe_paths_links_and_duplicate_members_are_rejected(self):
        for name in ("../secret", "/etc/passwd"):
            with self.subTest(name=name), self.assertRaisesRegex(source.AuditError, "archive-path"):
                inspect.member_path(name)
        with self.assertRaisesRegex(source.AuditError, "archive-link"):
            inspect.normalize_link("usr/bin/code", "../../../../etc/passwd", False)
        audit = inspect.ArchiveReview(source.POLICY["vscode"])
        rows = [("same", b"x", 0o644, 0, None), ("same", b"y", 0o644, 0, None)]
        with fixture_tar(rows) as tar, self.assertRaisesRegex(source.AuditError, "archive-bounds"):
            audit.scan(tar, "data")

    def test_package_control_identity_mismatch(self):
        fields = {"Package": "code", "Version": "1.2.3", "Architecture": "amd64"}
        expected = {"version": "1.2.3"}
        inspect.require_package_identity(fields, expected, source.POLICY["vscode"])
        fields["Architecture"] = "arm64"
        with self.assertRaisesRegex(source.AuditError, "control-identity"):
            inspect.require_package_identity(fields, expected, source.POLICY["vscode"])




class AdditionalDomesticallyRelevantPins(unittest.TestCase):
    def test_two_fixed_upstream_pairs_and_metadata_route(self):
        expected = {
            "esearch": ("xushengfeng/eSearch", "GPL-3.0", ("15.8.0", "15.7.1"),
                        (737936816, 708825898)),
            "cherrystudio": ("CherryHQ/cherry-studio", "AGPL-3.0", ("v2.2.12", "v2.2.11"),
                             (940543691, 924725211)),
        }
        for name, (repo, license_name, tags, ids) in expected.items():
            with self.subTest(name=name):
                policy = source.POLICY[name]
                self.assertEqual((policy["github"], policy["source_license"]), (repo, license_name))
                rows, github = source.candidates(name)
                self.assertEqual(rows, github)
                self.assertEqual(tuple(row["version"] for row in rows), tags)
                self.assertEqual(tuple(row["asset_id"] for row in rows), ids)
                for tag in tags:
                    self.assertNotIn("Authorization", source.request_headers(
                        f"https://api.github.com/repos/{repo}/releases/tags/{tag}"))
                # Do not grant a broader credential route to arbitrary versions.
                with self.assertRaises(source.AuditError):
                    source.request_headers(f"https://api.github.com/repos/{repo}/releases/tags/v99.0.0")

    def test_gpl_exact_text_is_accepted_and_agpl_is_not_interchangeable(self):
        license_data = b"GNU GENERAL PUBLIC LICENSE\nVersion 3\nsynthetic fixture\n"
        repo = "xushengfeng/eSearch"
        rows, _ = source.candidates("esearch")
        policy = {**source.POLICY["esearch"],
                  "source_license_sha256": hashlib.sha256(license_data).hexdigest()}
        replies = {
            f"https://api.github.com/repos/{repo}/releases/tags/{r['version']}": {
                "tag_name": r["version"], "draft": False, "prerelease": False,
                "assets": [{"id": r["asset_id"], "browser_download_url": r["url"],
                            "name": r["url"].rsplit("/", 1)[-1], "size": r["bytes"],
                            "digest": "sha256:" + r["sha256"]}],
            } for r in rows
        }
        def read(url, limit):
            return license_data if url.startswith("https://raw.githubusercontent.com/") else json.dumps(replies[url]).encode()
        proofs = source.github_proof(policy, rows, read)
        self.assertEqual(len(proofs), 2)
        self.assertTrue(all(p["source_license"]["declared"] == "GPL-3.0"
                            and not p["source_license"]["complete_binary_licensing_verified"] for p in proofs))
        with self.assertRaisesRegex(source.AuditError, "source-license"):
            source.github_proof(dict(policy, source_license="AGPL-3.0"), rows, read)

    def test_unprefixed_tags_only_for_the_exact_esearch_pair(self):
        for name, bad in (("esearch", "15.9.0"), ("esearch", "v15.8.0"),
                          ("cherrystudio", "2.2.12"), ("siyuan", "3.9.1")):
            with tempfile.TemporaryDirectory() as td:
                path = Path(td) / "manifest.json"
                doc = json.loads(source.MANIFEST.read_text())
                item = next(row for row in doc["applications"] if row["app_id"] == name)
                row = item["github"][0]
                row["url"] = row["url"].replace("/" + row["version"] + "/", "/" + bad + "/")
                row["version"] = bad
                path.write_text(json.dumps(doc))
                with self.subTest(name=name, tag=bad), self.assertRaisesRegex(source.AuditError, "manifest-version"):
                    source.candidates(name, path)


if __name__ == "__main__":
    unittest.main()
