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

    def test_empty_index_and_absent_package_are_distinct(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = self.provider(candidate="(none)")
            provider.apt_lists_dir = Path(directory)
            with self.assertRaises(CORE.AptIndexRequired):
                provider.resolve("geany")
            (Path(directory) / "debian_trixie_main_binary-amd64_Packages.lz4").touch()
            try:
                provider.resolve("geany")
            except CORE.ProviderUnavailable as error:
                self.assertNotIsInstance(error, CORE.AptIndexRequired)
            else:
                self.fail("No candidate must remain a hard failure")

    def test_root_refreshes_once_then_installs_exact_fresh_candidate(self):
        import types
        spec = importlib.util.spec_from_file_location(
            "ming_store_cold_control", ASSETS / "ming-store-control.py")
        control_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(control_module)
        request = types.SimpleNamespace(provider="debian-apt", app_id="geany",
                                        expected_version=None)
        for update_rc in (0, 100):
            with self.subTest(update_rc=update_rc), tempfile.TemporaryDirectory() as directory:
                ctrl = object.__new__(control_module.StoreControl)
                ctrl.core = CORE
                ctrl._load_request = mock.Mock(return_value=(None, request))
                ctrl._journal = mock.Mock()
                provider = self.provider(candidate="(none)")
                provider.apt_lists_dir = Path(directory)
                ctrl._provider = mock.Mock(return_value=provider)
                ctrl._installed = mock.Mock(return_value={
                    "installed": True, "version": "2.0-3", "architecture": "amd64"})
                ctrl._refresh_desktop = mock.Mock(return_value={"desktop": True})
                def command(args, timeout):
                    if args[:2] == ("apt-get", "update"):
                        self.assertIn("APT::Update::Error-Mode=any", args)
                        provider.runner = self.provider().runner
                        return update_rc, "", "Failed to fetch" if update_rc else ""
                    if args[:2] == ("apt-cache", "show"):
                        return 0, "", ""
                    self.assertEqual(("install", "geany=2.0-3"), args[-2:])
                    return 0, "Get:7 https://deb.debian.org/debian trixie/main amd64 geany amd64 2.0-3 [311 kB]\n", ""
                ctrl._call = mock.Mock(side_effect=command)
                if update_rc:
                    with self.assertRaises(control_module.StoreControlError):
                        ctrl._execute_request(1000, types.SimpleNamespace(pw_name="test"),
                                              "install", "unused")
                    self.assertEqual(1, ctrl._call.call_count)
                else:
                    result = ctrl._execute_request(
                        1000, types.SimpleNamespace(pw_name="test"), "install", "unused")
                    self.assertEqual("succeeded", result["state"])
                    self.assertEqual(3, ctrl._call.call_count)
                    ctrl._journal.assert_any_call(request, "readback", "apt-fetched:geany=2.0-3")
