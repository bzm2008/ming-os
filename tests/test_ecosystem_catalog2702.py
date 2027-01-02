"""Cross-domain acceptance of the isolated 27.0.2 catalog delta."""
import hashlib
import importlib.util
import json
from collections import Counter
from pathlib import Path
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "assets/ming-store-catalog"
SPEC = importlib.util.spec_from_file_location("ecosystem_store2702", ROOT / "assets/ming-store.py")
store = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(store)

# Derived independently from the frozen 5669ed59 provider and catalog blobs.
# These are deliberately install-plan identities, not webpage metadata or
# localized descriptions. A different software artifact needs new evidence.
FROZEN_VENDOR_PLAN_DIGEST = "b15de34c1f484b33341979e38ba33b1b476d548366f64d1c137b73fe8e1d47a1"
FROZEN_APT_ROWS_DIGEST = "f9d093941db79fe12c0f77c504a372deda3e9d260ac5b5257bc258ddf4713ab9"
PLAN_FIELDS = (
    "app_id", "package_name", "version", "architectures", "installation_mode",
    "install_method", "download_url", "download_size", "identity",
    "requires_user_artifact", "resolved_version", "resolved_architecture", "enabled", "protected",
)
APT_ADDITIONS = {"librecad", "thonny", "kdenlive"}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class IntegratedCatalog(unittest.TestCase):
    def setUp(self):
        self.controller = store.StoreController()
        self.core = self.controller.core
        self.vendor = self.controller.catalog.registry.get("vendor-official")
        test_patch = patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("offline acceptance"))
        test_patch.start()
        self.addCleanup(test_patch.stop)

    def test_frozen_vendor_package_routes_and_identities_do_not_change(self):
        plans = {}
        for item in self.vendor.search(""):
            key = item["app_id"]
            try:
                resolved = self.vendor.resolve(key)
            except self.core.ProviderUnavailable:
                self.assertFalse(item["enabled"], key)
                continue
            plans[key] = {field: resolved.get(field) for field in PLAN_FIELDS}
        self.assertEqual(len(plans), 25)
        self.assertEqual(digest(plans), FROZEN_VENDOR_PLAN_DIGEST)
        self.assertEqual(Counter(row["installation_mode"] for row in plans.values()),
                         {"catalog": 13, "user-provided": 12})

    def test_debian_source_changes_are_only_the_three_reviewed_rows(self):
        rows = json.loads((CATALOG / "debian-apt.json").read_bytes())["applications"]
        by_id = {row["app_id"]: row for row in rows}
        self.assertEqual(len(rows), len(by_id))
        self.assertEqual(len(by_id), 225 + len(APT_ADDITIONS))
        for key in APT_ADDITIONS:
            row = by_id.pop(key)
            self.assertEqual(row["source_package"], key)
            self.assertEqual(row["identity"], {"type": "apt-repository-signature", "required": True})
            self.assertIs(row["enabled"], False)
            self.assertIn("暂不", row["disabled_reason"])
            self.assertEqual(row["origin"], "debian-main")
        self.assertEqual(digest(by_id), FROZEN_APT_ROWS_DIGEST)

    def test_all_featured_source_variants_are_distinct_and_web_rows_cannot_install(self):
        rows = self.controller.featured_apps()
        seen = [tuple(source) for row in rows for source in row["sources"]]
        self.assertEqual(len(seen), len(set(seen)))
        self.assertEqual(len(rows), len({r["name"] for r in rows}))
        for item in self.vendor.search(""):
            if item.get("installation_mode") != "website":
                continue
            with self.subTest(app=item["app_id"]):
                self.assertTrue(store.official_link(item))
                self.assertEqual(item["identity"], {"type": "website"})
                self.assertFalse(item["enabled"])
                self.assertTrue(item["protected"])
                self.assertFalse(item.get("download_url"))
                self.assertFalse(self.vendor.installed_state(item["app_id"])["installed"])
                for action in ("install", "remove", "update"):
                    with self.assertRaises(ValueError):
                        self.controller.create_transaction(action, "vendor-official", item["app_id"])


if __name__ == "__main__":
    unittest.main()
