import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest import mock


ASSETS = Path(__file__).resolve().parents[1] / "assets"
SPEC = importlib.util.spec_from_file_location(
    "ming_store_debian_cold", ASSETS / "ming-store-core.py",
)
CORE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CORE)


class DebianColdDetailTests(unittest.TestCase):
    def provider(self, candidate="2.0-3", architecture="amd64", paths=()):
        def runner(args, timeout):
            if args == ["apt-cache", "policy", "geany"]:
                return 0, f"geany:\n  Installed: (none)\n  Candidate: {candidate}\n", ""
            if args == ["dpkg", "--print-architecture"]:
                return 0, architecture + "\n", ""
            if args and args[0] == "dpkg-query" and args[-1] == "geany":
                return 1, "", "not installed"
            raise AssertionError(args)
        return CORE.DebianAptProvider(
            catalog_root=ASSETS / "ming-store-catalog",
            runner=runner,
            appstream_paths=paths,
        )

    def test_curated_geany_detail_does_not_load_appstream(self):
        provider = self.provider()
        with mock.patch.object(provider, "refresh_catalog", side_effect=AssertionError):
            item = provider.get("geany")
            self.assertEqual("apt-repository-signature", item["identity"]["type"])
            self.assertFalse(provider.installed_state("geany")["installed"])
            result = provider.resolve("geany")
            self.assertEqual("geany=2.0-3", result["apt_target"])
            self.assertEqual("amd64", result["resolved_architecture"])
        self.assertEqual([], provider._items)

    def test_curated_fast_path_still_requires_apt_candidate_and_architecture(self):
        for args in ({"candidate": "(none)"}, {"architecture": "arm64"}):
            with self.subTest(args=args), self.assertRaises(CORE.ProviderUnavailable):
                self.provider(**args).resolve("geany")

    def test_non_curated_appstream_lookup_is_retained(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "components.xml"
            source.write_text(
                "<components><component type='desktop-application'>"
                "<id>org.example.NonCurated</id><name>Example</name>"
                "<pkgname>non-curated-qa-example</pkgname>"
                "<project_license>MIT</project_license>"
                "</component></components>", encoding="utf-8",
            )
            provider = self.provider(paths=[source])
            self.assertEqual("geany", provider.get("geany")["app_id"])
            self.assertEqual("non-curated-qa-example",
                             provider.get("non-curated-qa-example")["package_name"])
            self.assertIn("non-curated-qa-example", [
                item["package_name"] for item in provider.search("non-curated-qa-example")
            ])
