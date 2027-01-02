import base64
import importlib.util
import json
from pathlib import Path
import unittest
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
COMMUNITY = ROOT / "tools/qa/daily27"
spec = importlib.util.spec_from_file_location("community_discover", COMMUNITY / "community-discover.py")
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)


def seed():
    return dict(app_id="fixture", repository="Example/Desktop", name="Fixture",
                format="deb", asset_pattern=r"Fixture_[0-9.]+_amd64\.deb",
                desktop_release_tag_pattern=r"v\d+\.\d+\.\d+",
                aliases=["fixture", "fixture-editor"], priority="preferred",
                locale_evidence_type="official-tagged-locale-source-readback",
                architecture_evidence="filename-explicit")


def release(tag, release_id, asset_id, *, prerelease=False, draft=False, name=None, digest=None):
    version = tag[1:]
    name = name or "Fixture_" + version + "_amd64.deb"
    asset = {
        "state": "uploaded",
        "id": asset_id,
        "name": name,
        "size": 9123,
        "digest": digest or "sha256:" + str(asset_id) * 64,
        "browser_download_url": "https://github.com/Example/Desktop/releases/download/" + tag + "/" + name,
    }
    return dict(tag_name=tag, id=release_id, prerelease=prerelease, draft=draft, assets=[asset],
                html_url="https://github.com/Example/Desktop/releases/tag/" + tag,
                published_at="2026-12-2%dT00:00:00Z" % release_id,
                author={"login": "fixture"})


class ReleaseSelectionTests(unittest.TestCase):
    def test_latest_two_stable_release_values(self):
        first = release("v1.2.3", 9, 1)
        second = release("v1.2.2", 8, 2)
        rows, failures = review.choose_release_pair(seed(), lambda path: [
            release("v1.2.4", 9, 3, prerelease=True), first, second])
        self.assertFalse(failures)
        self.assertEqual([row["release_id"] for row in rows], [9, 8])
        self.assertEqual([row["asset_id"] for row in rows], [1, 2])
        self.assertEqual(rows[0]["name"], "Fixture_1.2.3_amd64.deb")
        self.assertEqual(rows[0]["bytes"], 9123)
        self.assertEqual(rows[0]["sha256"], "1" * 64)

    def test_false_prerelease_flag_does_not_promote_beta(self):
        self.assertFalse(review.stable_desktop(release("v1.2.3-beta", 8, 1), seed()))
        self.assertFalse(review.stable_desktop(release("v1.2.3", 8, 1, draft=True), seed()))

    def test_cannot_skip_missing_immediately_previous_desktop_asset(self):
        first = release("v1.2.3", 9, 1)
        second = release("v1.2.2", 8, 2, name="Fixture_1.2.2_arm64.deb")
        third = release("v1.2.1", 7, 3)
        rows, failures = review.choose_release_pair(seed(), lambda path: [first, second, third])
        self.assertEqual([row["tag"] for row in rows], ["v1.2.3"])
        self.assertEqual(failures, [{"tag": "v1.2.2", "reason": "missing-or-ambiguous-amd64-asset"}])

    def test_duplicate_asset_or_release_ids_fail(self):
        first = release("v1.2.3", 9, 1)
        second = release("v1.2.2", 8, 1)
        with self.assertRaises(review.ReviewError):
            review.choose_release_pair(seed(), lambda path: [first, second])

    def test_nonexplicit_architecture_does_not_get_inferred(self):
        bad = release("v1.2.2", 8, 2, name="Fixture_1.2.2_arm64.deb")["assets"][0]
        with self.assertRaisesRegex(review.ReviewError, "asset-name"):
            review.validate_asset("Example/Desktop", "v1.2.2", bad, seed())

    def test_exact_version_pattern_for_mixed_historical_release_assets(self):
        fixture = seed()
        fixture["asset_pattern"] = r"Fixture-{version}-x86_64\.AppImage"
        fixture["format"] = "appimage"
        pattern = review.app_pattern(fixture, "v1.2.3")
        self.assertIsNotNone(pattern.fullmatch("Fixture-1.2.3-x86_64.AppImage"))
        self.assertIsNone(pattern.fullmatch("Fixture-1.2.4-x86_64.AppImage"))

    def test_reject_expiring_or_unreviewed_source(self):
        original = release("v1.2.3", 9, 1)["assets"][0]
        for bad_url in (
            original["browser_download_url"] + "?temporary=fixture",
            "https://example.invalid/pkg.deb",
            "https://github.com/Example/Other/releases/download/v1.2.3/Fixture_1.2.3_amd64.deb",
        ):
            with self.subTest(url=bad_url), self.assertRaises(review.ReviewError):
                review.validate_asset("Example/Desktop", "v1.2.3",
                                      dict(original, browser_download_url=bad_url), seed())

    def test_reject_digest_missing_or_non_sha256(self):
        original = release("v1.2.3", 9, 1)["assets"][0]
        for digest in (None, "md5:" + "1" * 32, "sha256:" + "A" * 63):
            with self.subTest(digest=digest), self.assertRaisesRegex(review.ReviewError, "asset-digest"):
                review.validate_asset("Example/Desktop", "v1.2.3",
                                      dict(original, digest=digest), seed())


class LicenseEvidenceTests(unittest.TestCase):
    def fixture(self):
        raw = b"MIT License\nfixture text\n"
        return {
            "encoding": "base64", "size": len(raw),
            "content": base64.b64encode(raw).decode(),
            "html_url": "https://github.com/Example/Desktop/blob/v1.2.3/LICENSE",
            "path": "LICENSE", "name": "LICENSE",
            "license": {"spdx_id": "MIT"},
        }

    def test_exact_tagged_source_license(self):
        result = review.license_at("Example/Desktop", "v1.2.3", lambda path: self.fixture())
        self.assertEqual(result["source_license_spdx"], "MIT")
        self.assertEqual(result["tag"], "v1.2.3")
        self.assertFalse(result["binary_and_third_party_license_reviewed"])

    def test_default_branch_licence_not_accepted_for_historical_tag(self):
        fixture = self.fixture()
        fixture["html_url"] = "https://github.com/Example/Desktop/blob/main/LICENSE"
        with self.assertRaisesRegex(review.ReviewError, "license-source"):
            review.license_at("Example/Desktop", "v1.2.3", lambda path: fixture)


class DeduplicationTests(unittest.TestCase):
    def test_existing_brand_and_ambiguous_website(self):
        self.assertTrue(review.brand_match(seed(), "Fixture"))
        self.assertTrue(review.brand_match(seed(), "Fixture Editor", "com.fixture.spark"))
        self.assertTrue(review.brand_match(seed(), "Different name", "other",
                                          "https://github.com/Example/Desktop#readme"))
        self.assertFalse(review.brand_match(seed(), "Another project", "",
                                           "https://github.com/Example/Desktop-Other"))
        self.assertFalse(review.brand_match(seed(), "Another project", "",
                                           "https://example.invalid/github.com/Example/Desktop"))

    def test_candidate_classification_is_conservative(self):
        basic = dict(release_assets=[{}, {}], source_licenses=[
            {"source_license_spdx": "MIT"}, {"source_license_spdx": "MIT"}],
                     existing_brand_matches=[])
        self.assertEqual(review.classify(seed(), basic), "official-deb-pair-static-review-candidate")
        self.assertEqual(review.classify(seed(), dict(basic, existing_brand_matches=[{"kind": "Spark"}])),
                         "existing-brand-source-pair")
        self.assertEqual(review.classify(dict(seed(), priority="blocked"), basic), "safety-review-hold")
        self.assertEqual(review.classify(dict(seed(), architecture_evidence="unverified"), basic),
                         "architecture-evidence-incomplete")
        self.assertEqual(review.classify(dict(seed(), format="appimage"), basic),
                         "appimage-static-pair-runtime-safety-pending")
        self.assertEqual(review.classify(dict(seed(), locale_evidence_type="Chinese-README-only-current-UI-English-metadata"), basic),
                         "chinese-localization-review-hold")
        self.assertEqual(review.classify(dict(seed(), known_security_evidence={
            "review_status": "sandbox-runtime-review"}), basic), "appimage-sandbox-review-hold")
        self.assertEqual(review.classify(dict(seed(), known_security_evidence={
            "review_status": "version-history-review"}), basic), "version-history-review-hold")


class ReviewedManifestTests(unittest.TestCase):
    def test_all_identifiers_and_public_release_assets_are_consistent(self):
        doc = json.loads((COMMUNITY / "community-candidates.json").read_text())
        seeds = json.loads((COMMUNITY / "community-inputs.json").read_text())["applications"]
        apps = doc["applications"]
        self.assertEqual(len(apps), len(seeds))
        self.assertEqual(len(apps), len({a["app_id"] for a in apps}))
        self.assertEqual(doc["new_application_count"], 0)
        self.assertEqual(doc["summary"], review.summarize(apps))
        index = {row["app_id"]: row for row in seeds}
        for app in apps:
            self.assertFalse(app["installation_verified"])
            self.assertFalse(app["application_runtime_verified"])
            self.assertEqual(app["new_application_count"], 0)
            rows = app["release_assets"]
            if len(rows) == 2:
                self.assertNotEqual(rows[0]["release_id"], rows[1]["release_id"])
                self.assertNotEqual(rows[0]["asset_id"], rows[1]["asset_id"])
                self.assertNotEqual(rows[0]["sha256"], rows[1]["sha256"])
            for row in rows:
                self.assertEqual(row["filename"], row["name"])
                self.assertEqual(row["digest"], "sha256:" + row["sha256"])
                self.assertEqual(row["asset_state"], "uploaded")
                self.assertFalse(row["release_draft"])
                self.assertFalse(row["release_prerelease"])
                sample = dict(name=row["name"], id=row["asset_id"], size=row["bytes"],
                              state="uploaded", digest="sha256:"+row["sha256"],
                              browser_download_url=row["url"])
                review.validate_asset(app["repository"], row["tag"], sample, index[app["app_id"]])
                self.assertNotIn("?", row["url"])
            for license_doc in app["source_licenses"]:
                self.assertIn(license_doc["tag"], [row["tag"] for row in rows])
                self.assertIn("/blob/"+license_doc["tag"]+"/",
                              urllib.parse.unquote(license_doc["source_license_page"]))


if __name__ == "__main__":
    unittest.main()
