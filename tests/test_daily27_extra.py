import copy
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import urllib.parse

ROOT = Path(__file__).resolve().parents[1]
EXTRA = ROOT / "tools/qa/daily27"
SPEC = importlib.util.spec_from_file_location("extra_discover", EXTRA / "extra_discover.py")
review = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(review)


def load(name):
    return json.loads((EXTRA / name).read_text())


class ScreeningTests(unittest.TestCase):
    def setUp(self):
        self.seeds = load("extra_inputs.json")["applications"]
        self.screen = load("extra_screen.json")

    def test_complete_screen_precedes_all_release_queries(self):
        eligible = review.apply_screen(self.seeds, self.screen)
        self.assertEqual(len(eligible), len(self.seeds) - sum(
            bool(item["existing_brand_matches"]) for item in self.screen["screened"]))
        self.assertNotIn("obs-studio", {row["app_id"] for row in eligible})
        self.assertNotIn("qview", {row["app_id"] for row in eligible})
        self.assertNotIn("simple-mind-map", {row["app_id"] for row in eligible})
        self.assertTrue(self.screen["deduplication"]["spark_review_complete"])
        self.assertGreater(self.screen["deduplication"]["spark_total_entries"], 0)
        self.assertGreater(self.screen["deduplication"]["prior_extra_review_inventories"]
                           ["community_source_review_count"], 0)

    def test_excluded_brand_cannot_be_selected(self):
        with patch.object(review.COMMUNITY, "review") as remote:
            with self.assertRaisesRegex(review.COMMUNITY.ReviewError, "selection-not-screened"):
                review.discover(self.seeds, self.screen, chosen=["obs-studio"])
            remote.assert_not_called()

    def test_incomplete_screen_cannot_read_network(self):
        incomplete = copy.deepcopy(self.screen)
        incomplete["deduplication"]["spark_review_complete"] = False
        with patch.object(review.COMMUNITY, "review") as remote:
            with self.assertRaisesRegex(review.COMMUNITY.ReviewError, "screen-incomplete"):
                review.discover(self.seeds, incomplete)
            remote.assert_not_called()

    def test_changed_brand_scope_requires_rescreen(self):
        edited = copy.deepcopy(self.seeds)
        edited[0]["repository"] = "Elsewhere/Fork"
        self.assertNotEqual(review.names_signature(edited), review.names_signature(self.seeds))
        with self.assertRaisesRegex(review.COMMUNITY.ReviewError, "screen-incomplete"):
            review.apply_screen(edited, self.screen)
        edited = copy.deepcopy(self.seeds)
        edited[0]["asset_pattern"] = "other-pattern"
        self.assertEqual(review.names_signature(edited), review.names_signature(self.seeds))

    def test_vendor_cannot_be_promoted_to_verified_pair(self):
        chosen = [seed for seed in self.seeds if seed["app_id"] == "classin"][0]
        row = review.vendor_pending(chosen)
        self.assertEqual(row["release_assets"], [])
        self.assertFalse(row["installation_verified"])
        self.assertFalse(row["application_runtime_verified"])
        self.assertEqual(row["new_application_count"], 0)
        self.assertEqual(len(row["publisher_objects"]), 1)
        self.assertIsNone(row["publisher_objects"][0]["sha256"])
        self.assertEqual(row["publisher_objects"][0]["arch"], "amd64")


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.manifest = load("extra_candidates.json")
        self.seeds = {row["app_id"]: row for row in load("extra_inputs.json")["applications"]}
        self.screen = load("extra_screen.json")
        self.apps = {row["app_id"]: row for row in self.manifest["applications"]}

    def test_manifest_ids_and_counts(self):
        self.assertEqual(set(self.apps), {
            row["app_id"] for row in review.apply_screen(list(self.seeds.values()), self.screen)})
        self.assertEqual(self.manifest["summary"], review.COMMUNITY.summarize(list(self.apps.values())))
        self.assertEqual(self.manifest["screen_scope_sha256"], self.screen["name_scope_sha256"])
        self.assertEqual(self.manifest["new_application_count"], 0)
        self.assertGreaterEqual(self.manifest["summary"]["two_official_release_tag_asset_records"], 2)

    def test_official_assets_are_pinned_and_not_claimed_installed(self):
        for aid, row in self.apps.items():
            with self.subTest(app_id=aid):
                seed = self.seeds[aid]
                self.assertFalse(row["installation_verified"])
                self.assertFalse(row["application_runtime_verified"])
                self.assertFalse(row["complete_binary_license_clearance"])
                self.assertEqual(row["new_application_count"], 0)
                self.assertFalse(row["existing_brand_matches"])
                assets = row["release_assets"]
                if len(assets) == 2:
                    for key in ("release_id", "asset_id", "sha256", "tag"):
                        self.assertNotEqual(assets[0][key], assets[1][key])
                for asset in assets:
                    original = {
                        "id": asset["asset_id"], "name": asset["filename"], "state": asset["asset_state"],
                        "size": asset["bytes"], "digest": asset["digest"], "browser_download_url": asset["url"]
                    }
                    checked = review.COMMUNITY.validate_asset(row["repository"], asset["tag"], original, seed)
                    self.assertEqual(checked["sha256"], asset["sha256"])
                    self.assertGreater(asset["release_id"], 0)
                    self.assertFalse(asset["release_draft"])
                    self.assertFalse(asset["release_prerelease"])
                    self.assertEqual(urllib.parse.urlsplit(asset["url"]).query, "")
                self.assertTrue({license["tag"] for license in row["source_licenses"]}.issubset(
                    {asset["tag"] for asset in assets}))

    def test_locale_must_match_current_pair(self):
        row = self.apps["nomacs"]
        seed = self.seeds["nomacs"]
        self.assertTrue(review.locale_pair_matches(seed, row))
        edited = copy.deepcopy(seed)
        edited["locale_source_evidence"]["source_paths"][1]["tag"] = "unknown"
        self.assertFalse(review.locale_pair_matches(edited, row))
        self.assertEqual(review.classify(edited, row), "chinese-localization-review-hold")

    def test_declared_safety_holds_and_split_source(self):
        self.assertEqual(self.apps["stretchly"]["candidate_status"], "sandbox-runtime-review-hold")
        self.assertEqual(self.apps["stirling-pdf"]["candidate_status"], "custom-license-needs-review")
        self.assertEqual(self.apps["ulauncher"]["candidate_status"], "architecture-evidence-incomplete")
        self.assertEqual(self.apps["bitwarden"]["candidate_status"], "custom-license-needs-review")
        self.assertTrue(all(asset["filename"].startswith("oss-Bitwarden-")
                            for asset in self.apps["bitwarden"]["release_assets"]))
        self.assertTrue(review.locale_pair_matches(self.seeds["ente-photos"], self.apps["ente-photos"]))
        self.assertEqual(self.apps["ente-photos"]["repository"], "ente/photos-desktop")
        self.assertEqual(len(self.apps["ente-photos"]["source_license_scope_review"]
                             ["source_license_documents"]), 2)


if __name__ == "__main__":
    unittest.main()
