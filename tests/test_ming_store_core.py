import hashlib
import importlib.util
import inspect
import json
import os
import pathlib
import shutil
import stat
import subprocess
import tempfile
import types
import unittest
from unittest import mock


# Temp-root requirement: the store core validates the *entire* ancestor chain of
# its journal/state paths and rejects any symlinked or group/other-writable
# parent (ming-store-core.py). macOS' per-user TMPDIR is clean once resolved, but
# a world-writable /tmp (mode 1777) is rejected by contract, so on Linux run this
# module with a private temp root (mode 0700, no symlink), e.g.
#   TMPDIR=/root/ming-private-tmp python3 -m unittest discover -s tests -t tests
# otherwise the two jsonl-journal cases fail with "日志父目录权限过宽".
class CanonicalTempDirectory(tempfile.TemporaryDirectory):
    """A TemporaryDirectory whose name is already fully resolved.

    The store core resolves state and journal paths and refuses a parent that is
    itself a symlink, so on a host where the system temp root sits behind a
    symlink (macOS: /var -> /private/var) a raw temp path is rejected as
    untrusted even though the test built it.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = str(pathlib.Path(self.name).resolve())


ROOT = pathlib.Path(__file__).resolve().parents[1]
CORE_PATH = ROOT / "assets" / "ming-store-core.py"
UI_PATH = ROOT / "assets" / "ming-store.py"
CATALOG_ROOT = ROOT / "assets" / "ming-store-catalog"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MingStoreAssetPresenceTests(unittest.TestCase):
    def test_store_core_asset_exists(self):
        self.assertTrue(CORE_PATH.is_file())


@unittest.skipUnless(CORE_PATH.is_file(), "Ming Store core is not implemented yet")
class MingStoreCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.core = load_module("ming_store_core", CORE_PATH)

    def test_all_catalog_documents_use_v1_schema(self):
        documents = [
            json.loads(path.read_text(encoding="utf-8"))
            for path in sorted(CATALOG_ROOT.glob("*.json"))
        ]
        catalog_documents = [
            document for document in documents
            if document.get("schema") == "ming.store.catalog.v1"
        ]
        self.assertEqual(4, len(catalog_documents))
        self.assertEqual(
            {"ming-official", "debian-apt", "vendor-official", "wine-official"},
            {document["source"]["id"] for document in catalog_documents},
        )
        self.assertEqual(
            [document["schema"] for document in documents if document.get("provider") == "spark-public"],
            ["ming.store.spark-public.v1"],
        )

    def test_official_catalog_is_intentionally_empty(self):
        provider = self.core.MingOfficialProvider(catalog_root=CATALOG_ROOT)
        self.assertEqual([], provider.refresh_catalog())

    def test_debian_catalog_contains_curated_desktop_and_command_line_apps(self):
        provider = self.core.DebianAptProvider(catalog_root=CATALOG_ROOT, appstream_paths=())
        entries = provider.refresh_catalog()
        packages = {item["package_name"] for item in entries if item.get("origin") != "debian-main"}
        self.assertEqual(
            {
                "vlc", "libreoffice", "gimp", "inkscape", "audacity",
                "thunderbird", "filezilla", "remmina", "obs-studio",
                "qbittorrent", "keepassxc", "flameshot", "simple-scan", "firefox-esr",
                "git", "mpv", "7zip", "steam-installer", "firmware-b43-installer", "python3",
                "ming-music", "ming-checksum", "ming-recorder", "ming-calculator", "ming-papyrus-workbench",
                "ming-search", "ming-care", "ming-backup", "ming-reader", "ming-media-assist",
                "ming-tools", "ming-share", "ming-updates",
                "deepin-movie", "deepin-screen-recorder", "deepin-album", "deepin-calculator",
            },
            packages,
        )
        additions = [item for item in entries if item.get("origin") == "debian-main"]
        self.assertGreaterEqual(len(additions), 100)
        self.assertEqual(len(additions), len({item["source_package"] for item in additions}))
        self.assertEqual(len(entries), len({item["package_name"] for item in entries}))
        self.assertTrue(all(item["desktop_ids"] and item["catalog_round"] == "27-release" for item in additions))
        for item in entries:
            self.assertEqual("apt", item["install_method"])
            self.assertEqual("1:019-14" if item["app_id"] == "firmware-b43-installer" else "candidate", item["version"])
            self.assertEqual(["amd64"], item["architectures"])
            self.assertEqual("apt-repository-signature", item["identity"]["type"])
        self.assertTrue(provider.get("firefox-esr")["protected"])

    def test_featured_catalog_rejects_sources_outside_the_provider_registry(self):
        with CanonicalTempDirectory() as directory:
            document = {"schema": "ming.store.featured.v1", "categories": {
                "工具": [{"name": "示例", "sources": [["local-deb", "example"]]}],
            }}
            (pathlib.Path(directory) / "featured.json").write_text(json.dumps(document), encoding="utf-8")
            with self.assertRaises(self.core.InvalidCatalog):
                self.core.load_featured_catalog(directory)

    def test_vendor_entries_remain_actionable_for_user_provided_packages(self):
        provider = self.core.VendorOfficialProvider(catalog_root=CATALOG_ROOT)
        entries = provider.refresh_catalog()
        self.assertTrue({"wechat", "wps", "qq", "dingtalk", "spark-store"} <= {item["app_id"] for item in entries})
        for item in entries:
            if item["app_id"] in self.core.VENDOR_PAGE_IDS:
                self.assertEqual("website", item["installation_mode"])
                self.assertFalse(item["enabled"])
                self.assertFalse(item["package_name"])
                self.assertTrue(item["protected"])
                with self.assertRaises(self.core.ProviderUnavailable):
                    provider.resolve(item["app_id"])
                continue
            if item["app_id"] in {"xmind", "utools", "rubick", "tiny-rdm", "switchhosts", "picgo", "yank-note", "openlist-desktop", "drawio-desktop"}:
                self.assertFalse(item["enabled"])
                self.assertIn("暂停", item["disabled_reason"])
                with self.assertRaises(self.core.ProviderUnavailable):
                    provider.resolve(item["app_id"])
                continue
            self.assertTrue(item["enabled"])
            if item["app_id"] == "dbeaver":
                artifact = provider.resolve("dbeaver")
                self.assertEqual("catalog", artifact["installation_mode"])
                self.assertEqual("dbeaver-ce", artifact["package_name"])
                self.assertRegex(artifact["sha256"], r"^[a-f0-9]{64}$")
                self.assertIn("/dbeaver/dbeaver/releases/download/", artifact["download_url"])
                continue
            if item["app_id"] in {"wechat", "qq", "tencent-meeting", "workbuddy", "feishu"} | set(self.core.PUBLISHER_DEB_PINS):
                artifact = provider.resolve(item["app_id"])
                self.assertEqual("catalog", artifact["installation_mode"])
                self.assertEqual("amd64", artifact["resolved_architecture"])
                self.assertEqual(item["version"], artifact["resolved_version"])
                self.assertRegex(artifact["sha256"], r"^[a-f0-9]{64}$")
                continue
            self.assertEqual("user-provided", item["installation_mode"])
            self.assertIsNone(item["version"])
            self.assertIsNone(item["identity"]["sha256"])
            self.assertTrue(item["vendor_homepage"].startswith("https://"))
            self.assertTrue(provider.resolve(item["app_id"])["requires_user_artifact"])

    def test_file_viewer_launch_mode_requires_explicit_curated_mime_identity(self):
        provider = self.core.DebianAptProvider(catalog_root=CATALOG_ROOT, appstream_paths=())
        item = provider.get("mupdf")
        self.assertEqual("open-file", item["launch_mode"])
        self.assertEqual(["application/pdf"], item["file_mime_types"])
        self.assertEqual(["application/pdf"], provider.get("pdf-presenter-console")["file_mime_types"])
        self.assertIn("image/png", provider.get("feh")["file_mime_types"])
        self.assertEqual(["*.wav"], provider.get("transcriber")["file_patterns"])
        for change in ({"file_patterns": ["*.wav;invalid"]}, {"file_mime_types": []}, {"file_mime_types": ["invalid"]},
                       {"desktop_ids": []}, {"launch_mode": "execute"}):
            with self.assertRaises(self.core.InvalidCatalog):
                provider._validate_item(dict(item, **change))
        with self.assertRaises(self.core.InvalidCatalog):
            self.core.VendorOfficialProvider(catalog_root=CATALOG_ROOT)._validate_item(item)

    def test_provider_interface_has_required_operations(self):
        required = {"refresh_catalog", "search", "get", "resolve", "installed_state"}
        self.assertTrue(required.issubset(set(dir(self.core.Provider))))

    def test_registry_rejects_spark_provider(self):
        with self.assertRaises(ValueError):
            self.core.ProviderRegistry({"spark": object()})

    def test_catalog_search_merges_and_deduplicates_by_package(self):
        first = self.core.MemoryProvider(
            "ming-official",
            [{"app_id": "vlc-official", "package_name": "vlc", "name": "VLC Official", "enabled": True}],
        )
        second = self.core.MemoryProvider(
            "debian-apt",
            [
                {"app_id": "vlc", "package_name": "vlc", "name": "VLC", "enabled": True},
                {"app_id": "gimp", "package_name": "gimp", "name": "GIMP", "enabled": True},
            ],
        )
        catalog = self.core.StoreCatalog(self.core.ProviderRegistry({
            "ming-official": first,
            "debian-apt": second,
        }))
        results = catalog.search("")
        self.assertEqual(["vlc", "gimp"], [item["package_name"] for item in results])
        self.assertEqual("ming-official", results[0]["source_id"])

    def test_catalog_search_keeps_other_sources_when_one_source_is_unavailable(self):
        class BrokenProvider(self.core.Provider):
            source_id = "ming-official"

            def search(self, query):
                raise self_error

        self_error = self.core.InvalidCatalog("broken signed catalog")
        healthy = self.core.MemoryProvider(
            "debian-apt",
            [{"app_id": "vlc", "package_name": "vlc", "name": "VLC", "enabled": True}],
        )
        catalog = self.core.StoreCatalog(self.core.ProviderRegistry({
            "ming-official": BrokenProvider(),
            "debian-apt": healthy,
        }))
        self.assertEqual(["vlc"], [item["app_id"] for item in catalog.search("")])


@unittest.skipUnless(CORE_PATH.is_file(), "Ming Store core is not implemented yet")
class MingStoreProviderRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.core = load_module("ming_store_core_provider", CORE_PATH)

    def test_policy_output_uses_stable_language_in_chinese_desktop(self):
        with mock.patch.dict(os.environ, {"LC_ALL": "zh_CN.UTF-8"}), \
                mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                    [], 0, "Candidate: 1.2", "")) as run:
            self.core._default_runner(["apt-cache", "policy", "vlc"])
            self.assertEqual("C.UTF-8", run.call_args.kwargs["env"]["LC_ALL"])
            self.assertEqual("zh_CN.UTF-8", os.environ["LC_ALL"])

    def test_debian_resolve_reads_exact_candidate_and_architecture(self):
        calls = []

        def runner(command, timeout=15):
            calls.append(tuple(command))
            if command[:2] == ["apt-cache", "policy"]:
                return 0, "  Candidate: 3.0.21-0+deb13u1\n", ""
            return 0, "amd64\n", ""

        provider = self.core.DebianAptProvider(catalog_root=CATALOG_ROOT, runner=runner)
        resolved = provider.resolve("vlc")
        self.assertEqual("3.0.21-0+deb13u1", resolved["resolved_version"])
        self.assertEqual("amd64", resolved["resolved_architecture"])
        self.assertEqual("vlc=3.0.21-0+deb13u1", resolved["apt_target"])
        self.assertEqual(("apt-cache", "policy", "vlc"), calls[0])

    def test_curated_debian_main_candidate_requires_trust_and_source_identity(self):
        provider = self.core.DebianAptProvider(catalog_root=CATALOG_ROOT, appstream_paths=())
        item = provider.get("cherrytree")
        origin = types.SimpleNamespace(archive="stable", trusted=True, origin="Debian",
                                       label="Debian", codename="trixie", component="main")
        local = types.SimpleNamespace(archive="now")
        candidate = types.SimpleNamespace(version="1.0", source_name="cherrytree",
                                          record={"SHA256": "a" * 64}, origins=[local, origin])
        cache = {"cherrytree": types.SimpleNamespace(candidate=candidate)}
        valid = provider._debian_main_candidate
        self.assertTrue(valid(item, "1.0", cache))
        for field, invalid in (("trusted", False), ("origin", "Elsewhere"),
                               ("codename", "sid"), ("component", "contrib")):
            original = getattr(origin, field)
            setattr(origin, field, invalid)
            self.assertFalse(valid(item, "1.0", cache))
            setattr(origin, field, original)
        candidate.origins = [local]
        self.assertFalse(valid(item, "1.0", cache))
        candidate.origins = [types.SimpleNamespace(archive="stable", is_trusted=True,
                                                   origin="Debian", label="Debian",
                                                   codename="trixie", component="main")]
        self.assertFalse(valid(item, "1.0", cache))
        candidate.origins = [origin]
        candidate.source_name = "another-source"
        self.assertFalse(valid(item, "1.0", cache))
        candidate.source_name = "cherrytree"
        self.assertFalse(valid(item, "2.0", cache))
        candidate.record = {}
        self.assertFalse(valid(item, "1.0", cache))
        self.assertFalse(valid(item, "1.0", None))

    def test_b43_installer_requires_exact_version_and_signed_contrib_archive(self):
        provider = self.core.DebianAptProvider(catalog_root=CATALOG_ROOT, appstream_paths=())
        item = provider.get("firmware-b43-installer")
        self.assertEqual(["firmware-b43-installer"],
                         [row["app_id"] for row in provider.search("firmware-b43-installer")])
        origin = types.SimpleNamespace(archive="stable", trusted=True, origin="Debian",
                                       label="Debian", codename="trixie", component="contrib")
        installer_digest = "4f1c3ff18d09382f6e1c36c5fc9f498f9ac5b111ce8af7616b792f722c729bd8"
        cutter_digest = "0a0b3667a6de85a850ba1a0778aec334e0970dcaab2a03b31d0630f1978933c7"
        candidate = types.SimpleNamespace(version="1:019-14", source_name="b43-fwcutter",
                                         architecture="all", record={"SHA256": installer_digest}, origins=[origin])
        cutter = types.SimpleNamespace(version="1:019-14", source_name="b43-fwcutter",
                                      architecture="amd64", record={"SHA256": cutter_digest}, origins=[origin])
        cache = {item["package_name"]: types.SimpleNamespace(candidate=candidate),
                 "b43-fwcutter": types.SimpleNamespace(candidate=cutter)}
        allowed = provider._debian_contrib_candidate
        self.assertTrue(allowed(item, "1:019-14", cache))
        self.assertFalse(allowed(item, "1:019-15", cache))
        for key, wrong in (("trusted", False), ("origin", "Other"), ("codename", "sid"), ("component", "main")):
            before = getattr(origin, key)
            setattr(origin, key, wrong)
            self.assertFalse(allowed(item, "1:019-14", cache))
            setattr(origin, key, before)
        candidate.source_name = "unexpected"
        self.assertFalse(allowed(item, "1:019-14", cache))
        candidate.source_name = "b43-fwcutter"
        candidate.architecture = "amd64"
        self.assertFalse(allowed(item, "1:019-14", cache))
        candidate.architecture = "all"
        candidate.record = {}
        self.assertFalse(allowed(item, "1:019-14", cache))
        candidate.record = {"SHA256": installer_digest}
        cutter.record = {"SHA256": "b" * 64}
        self.assertFalse(allowed(item, "1:019-14", cache))
        with self.assertRaises(self.core.InvalidCatalog):
            provider._validate_item(dict(item, version="candidate"))
        with self.assertRaises(self.core.InvalidCatalog):
            provider._validate_item(dict(item, source_package="unexpected"))
        with self.assertRaises(self.core.InvalidCatalog):
            provider._validate_item(dict(item, app_id="another-package"))

    def test_b43_store_resolves_fixed_candidate_before_transaction(self):
        selected_version = "1:019-14"

        def runner(command, timeout=15):
            if command == ["apt-cache", "policy", "firmware-b43-installer"]:
                return 0, ("firmware-b43-installer:\n  Candidate: " + selected_version
                           + "\n  Version table:\n     " + selected_version
                           + " 500\n        500 https://deb.debian.org/debian trixie/contrib amd64 Packages"), ""
            if command == ["dpkg", "--print-architecture"]:
                return 0, "amd64", ""
            self.fail("Unexpected command: %r" % command)

        provider = self.core.DebianAptProvider(catalog_root=CATALOG_ROOT, runner=runner, appstream_paths=())
        origin = types.SimpleNamespace(archive="stable", trusted=True, origin="Debian", label="Debian",
                                       codename="trixie", component="contrib")
        candidate = types.SimpleNamespace(version=selected_version, source_name="b43-fwcutter", architecture="all",
                                          record={"SHA256": "4f1c3ff18d09382f6e1c36c5fc9f498f9ac5b111ce8af7616b792f722c729bd8"}, origins=[origin])
        cutter = types.SimpleNamespace(version=selected_version, source_name="b43-fwcutter", architecture="amd64",
                                      record={"SHA256": "0a0b3667a6de85a850ba1a0778aec334e0970dcaab2a03b31d0630f1978933c7"}, origins=[origin])
        cache = mock.MagicMock()
        cache.__getitem__.side_effect = {"firmware-b43-installer": types.SimpleNamespace(candidate=candidate),
                                         "b43-fwcutter": types.SimpleNamespace(candidate=cutter)}.__getitem__
        with mock.patch.object(provider, "_debian_main_cache", return_value=cache):
            resolved = provider.resolve("firmware-b43-installer")
            self.assertEqual("firmware-b43-installer=1:019-14", resolved["apt_target"])
            selected_version = "1:019-15"
            candidate.version = selected_version
            with self.assertRaises(self.core.ProviderUnavailable):
                provider.resolve("firmware-b43-installer")

    def test_curated_version_batch_opens_and_releases_one_cache(self):
        provider = self.core.DebianAptProvider(catalog_root=CATALOG_ROOT, appstream_paths=())
        entries = [provider.get("cherrytree"), provider.get("darktable")]
        origin = types.SimpleNamespace(archive="stable", trusted=True, origin="Debian",
                                       label="Debian", codename="trixie", component="main")
        cache = mock.MagicMock()
        cache.__getitem__.side_effect = lambda package: types.SimpleNamespace(candidate=types.SimpleNamespace(
            version="1.0", source_name=package, record={"SHA256": "a" * 64}, origins=[origin]))
        provider._debian_main_cache = mock.Mock(return_value=cache)
        self.assertEqual({"cherrytree": "1.0", "darktable": "1.0"}, provider.trusted_debian_main_versions(entries))
        provider._debian_main_cache.assert_called_once_with()
        cache.close.assert_called_once_with()

    def test_installed_state_reads_dpkg_status_and_version(self):
        def runner(command, timeout=15):
            return 0, "ii \t3.0.21\tamd64\n", ""

        provider = self.core.DebianAptProvider(catalog_root=CATALOG_ROOT, runner=runner)
        state = provider.installed_state("vlc")
        self.assertTrue(state["installed"])
        self.assertEqual("3.0.21", state["version"])
        self.assertEqual("amd64", state["architecture"])

    def test_provider_ignores_config_residue_and_reinst_required(self):
        for status in ("iiR", "hiR", "iF ", "iU ", "rc ", "iW ", "it ", "iH ", "hi ", "ii "):
            def runner(command, timeout=15):
                return 0, status+"\t1.0\tamd64\n", ""
            provider = self.core.DebianAptProvider(catalog_root=CATALOG_ROOT, runner=runner)
            self.assertEqual(provider.installed_state("vlc")["installed"], status in ("ii ", "hi "))

    def test_missing_candidate_is_reported_as_unavailable(self):
        provider = self.core.DebianAptProvider(
            catalog_root=CATALOG_ROOT,
            runner=lambda command, timeout=15: (0, "  Candidate: (none)\n", ""),
        )
        with self.assertRaises(self.core.ProviderUnavailable):
            provider.resolve("vlc")


@unittest.skipUnless(CORE_PATH.is_file(), "Ming Store core is not implemented yet")
class MingStoreTransactionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.core = load_module("ming_store_core_tx", CORE_PATH)

    def valid_request(self):
        return {
            "schema": "ming.store.transaction.v1",
            "request_id": "3dd63d98baf54ec0a0f44fdab623bde5",
            "uid": 1000,
            "action": "install",
            "provider": "debian-apt",
            "app_id": "vlc",
            "expected_version": "3.0.21-0+deb13u1",
            "created_at": "2026-08-27T12:00:00Z",
        }

    def test_transaction_request_accepts_only_structured_v1_fields(self):
        request = self.core.StoreTransactionRequest.from_dict(self.valid_request())
        self.assertEqual("vlc", request.app_id)
        self.assertEqual("install", request.action)

    def test_transaction_request_rejects_urls_commands_and_extra_fields(self):
        for key, value in (
            ("url", "https://evil.invalid/a.deb"),
            ("command", "sh -c id"),
            ("arguments", ["--anything"]),
        ):
            payload = self.valid_request()
            payload[key] = value
            with self.subTest(key=key), self.assertRaises(self.core.InvalidTransaction):
                self.core.StoreTransactionRequest.from_dict(payload)

    def test_transaction_request_rejects_spark_and_unsafe_identifiers(self):
        payload = self.valid_request()
        payload["provider"] = "spark"
        with self.assertRaises(self.core.InvalidTransaction):
            self.core.StoreTransactionRequest.from_dict(payload)
        payload = self.valid_request()
        payload["app_id"] = "vlc; sh -c id"
        with self.assertRaises(self.core.InvalidTransaction):
            self.core.StoreTransactionRequest.from_dict(payload)

    def test_state_machine_rejects_skipping_install_readback(self):
        machine = self.core.TransactionStateMachine()
        machine.transition("resolving")
        with self.assertRaises(self.core.InvalidTransition):
            machine.transition("succeeded")

    def test_refresh_warning_is_terminal_but_distinct_from_failure(self):
        machine = self.core.TransactionStateMachine()
        for state in (
            "resolving", "downloading", "verifying", "awaiting_authorization",
            "installing", "readback", "refreshing", "refresh_warning",
        ):
            machine.transition(state)
        self.assertTrue(machine.terminal)
        self.assertEqual("refresh_warning", machine.state)

    def test_jsonl_journal_redacts_secrets_and_machine_identifiers(self):
        with CanonicalTempDirectory() as directory:
            path = pathlib.Path(directory) / "store.jsonl"
            journal = self.core.TransactionJournal(path)
            journal.write({
                "state": "failed",
                "detail": (
                    "password=hunter2 token=abc123 /home/alice/file "
                    "192.168.1.20 aa:bb:cc:dd:ee:ff"
                ),
            })
            text = path.read_text(encoding="utf-8")
        self.assertNotIn("hunter2", text)
        self.assertNotIn("abc123", text)
        self.assertNotIn("alice", text)
        self.assertNotIn("192.168.1.20", text)
        self.assertNotIn("aa:bb:cc:dd:ee:ff", text.lower())
        self.assertIn("[REDACTED]", text)

    def test_jsonl_journal_redacts_values_under_sensitive_keys(self):
        with CanonicalTempDirectory() as directory:
            path = pathlib.Path(directory) / "store.jsonl"
            self.core.TransactionJournal(path).write({
                "password": "hunter2",
                "authorization": "Bearer private-token",
                "nested": {"cookie": "session-private"},
            })
            text = path.read_text(encoding="utf-8")
        self.assertNotIn("hunter2", text)
        self.assertNotIn("private-token", text)
        self.assertNotIn("session-private", text)
        self.assertEqual("[REDACTED]", json.loads(text)["password"])

    def test_jsonl_journal_rejects_a_symlink_log_path(self):
        with CanonicalTempDirectory() as directory:
            root = pathlib.Path(directory)
            outside = root / "outside.log"
            outside.write_text("keep\n", encoding="utf-8")
            path = root / "store.jsonl"
            try:
                path.symlink_to(outside)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are unavailable")
            with self.assertRaises(OSError):
                self.core.TransactionJournal(path).write({"state": "failed"})
            self.assertEqual("keep\n", outside.read_text(encoding="utf-8"))

    def test_jsonl_journal_checks_log_path_without_following_links(self):
        source = inspect.getsource(self.core.TransactionJournal.write)
        self.assertIn("O_NOFOLLOW", source)
        self.assertIn("os.fstat", source)
        self.assertIn("stat.S_ISREG", source)

    def test_jsonl_journal_rejects_a_symlinked_parent_before_creation(self):
        with CanonicalTempDirectory() as directory:
            root = pathlib.Path(directory)
            outside = root / "outside"
            outside.mkdir()
            alias = root / "alias"
            try:
                alias.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are unavailable")
            path = alias / "nested" / "store.jsonl"
            with self.assertRaises(OSError):
                self.core.TransactionJournal(path).write({"state": "failed"})
            self.assertFalse((outside / "nested").exists())


@unittest.skipUnless(CORE_PATH.is_file(), "Ming Store core is not implemented yet")
class MingStoreDownloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.core = load_module("ming_store_core_download", CORE_PATH)

    class Response:
        def __init__(self, payload, status=200, final_url=None):
            self.payload = payload
            self.status = status
            self.offset = 0
            self.final_url = final_url

        def read(self, size=-1):
            if self.offset >= len(self.payload):
                return b""
            if size < 0:
                size = len(self.payload) - self.offset
            chunk = self.payload[self.offset:self.offset + size]
            self.offset += len(chunk)
            return chunk

        def getcode(self):
            return self.status

        def geturl(self):
            return self.final_url or "https://download.example.invalid/app.deb"

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def test_official_release_cdn_is_a_redirect_target_only(self):
        control = load_module("store_cdn_control", ROOT / "assets/ming-store-control.py").StoreControl()
        downloader = control.official_downloader
        payload = b"release"
        cdn = "https://release-assets.githubusercontent.com/abc"
        downloader.opener = mock.Mock(return_value=self.Response(payload, final_url=cdn))
        digest = hashlib.sha256(payload).hexdigest()
        with CanonicalTempDirectory() as directory:
            target = pathlib.Path(directory) / "app.deb"
            with self.assertRaises(control.core.DownloadRejected):
                downloader.download(cdn, target, digest)
            downloader.opener.assert_not_called()
            downloader.download("https://github.com/bzm2008/ming-os/releases/download/v27/app.deb",
                                target, digest)
            self.assertEqual(payload, target.read_bytes())

    def test_download_retries_three_times_and_verifies_sha256(self):
        payload = b"trusted package bytes"
        attempts = []

        def opener(request, timeout=30):
            attempts.append(request.full_url)
            if len(attempts) < 3:
                raise OSError("temporary network failure")
            return self.Response(payload)

        with CanonicalTempDirectory() as directory:
            destination = pathlib.Path(directory) / "app.deb"
            result = self.core.SecureDownloader(opener=opener, sleeper=lambda _delay: None).download(
                "https://download.example.invalid/app.deb",
                destination,
                hashlib.sha256(payload).hexdigest(),
            )
            self.assertEqual(payload, destination.read_bytes())
        self.assertEqual(3, len(attempts))
        self.assertEqual("verified", result["state"])

    def test_download_resumes_from_partial_file_with_range_header(self):
        payload = b"0123456789"
        seen_range = []

        def opener(request, timeout=30):
            seen_range.append(request.get_header("Range"))
            return self.Response(payload[4:], status=206)

        with CanonicalTempDirectory() as directory:
            destination = pathlib.Path(directory) / "app.deb"
            destination.with_suffix(".deb.part").write_bytes(payload[:4])
            self.core.SecureDownloader(opener=opener).download(
                "https://download.example.invalid/app.deb",
                destination,
                hashlib.sha256(payload).hexdigest(),
            )
            self.assertEqual(payload, destination.read_bytes())
        self.assertEqual(["bytes=4-"], seen_range)

    def test_download_rejects_http_and_hash_mismatch(self):
        downloader = self.core.SecureDownloader(
            opener=lambda request, timeout=30: self.Response(b"wrong")
        )
        with CanonicalTempDirectory() as directory:
            destination = pathlib.Path(directory) / "app.deb"
            with self.assertRaises(self.core.DownloadRejected):
                downloader.download(
                    "http://download.example.invalid/app.deb",
                    destination,
                    "0" * 64,
                )
            with self.assertRaises(self.core.IntegrityError):
                downloader.download(
                    "https://download.example.invalid/app.deb",
                    destination,
                    "0" * 64,
                )
            self.assertFalse(destination.exists())

    def test_download_rejects_https_redirected_to_http(self):
        payload = b"package"
        downloader = self.core.SecureDownloader(
            opener=lambda request, timeout=30: self.Response(
                payload, final_url="http://mirror.example.invalid/app.deb"
            )
        )
        with CanonicalTempDirectory() as directory:
            with self.assertRaises(self.core.DownloadRejected):
                downloader.download(
                    "https://download.example.invalid/app.deb",
                    pathlib.Path(directory) / "app.deb",
                    hashlib.sha256(payload).hexdigest(),
                )

    def test_spark_metadata_fetch_rejects_https_redirect_to_untrusted_host(self):
        payload = b"package"
        provider = self.core.SparkPublicProvider()
        response = self.Response(
            payload, final_url="https://evil.example.invalid/app.json"
        )
        with mock.patch.object(self.core.urllib.request.OpenerDirector, "open", return_value=response):
            with self.assertRaises(self.core.DownloadRejected):
                provider._default_fetcher(
                    "https://cdn.d.store.deepinos.org.cn/store/tools/applist.json"
                )

    def test_download_rejects_https_redirect_to_untrusted_host_when_allowlist_is_set(self):
        payload = b"package"
        downloader = self.core.SecureDownloader(
            opener=lambda request, timeout=30: self.Response(
                payload, final_url="https://evil.example.invalid/app.deb"
            ),
            allowed_hosts={"download.example.invalid"},
        )
        with CanonicalTempDirectory() as directory:
            with self.assertRaises(self.core.DownloadRejected):
                downloader.download(
                    "https://download.example.invalid/app.deb",
                    pathlib.Path(directory) / "app.deb",
                    hashlib.sha256(payload).hexdigest(),
                )

    def test_download_rejects_a_preexisting_partial_symlink(self):
        payload = b"package"
        downloader = self.core.SecureDownloader(
            opener=lambda request, timeout=30: self.Response(payload)
        )
        with CanonicalTempDirectory() as directory:
            root = pathlib.Path(directory)
            destination = root / "app.deb"
            outside = root / "outside"
            outside.write_bytes(b"do not overwrite")
            partial = destination.with_suffix(".deb.part")
            try:
                partial.symlink_to(outside)
            except OSError:
                self.skipTest("symlinks are unavailable")
            with self.assertRaises(self.core.DownloadRejected):
                downloader.download(
                    "https://download.example.invalid/app.deb",
                    destination,
                    hashlib.sha256(payload).hexdigest(),
                )
            self.assertEqual(b"do not overwrite", outside.read_bytes())

    def test_download_rejects_a_symlinked_destination_parent(self):
        payload = b"package"
        downloader = self.core.SecureDownloader(
            opener=lambda request, timeout=30: self.Response(payload)
        )
        with CanonicalTempDirectory() as directory:
            root = pathlib.Path(directory)
            outside = root / "outside"
            outside.mkdir()
            alias = root / "alias"
            try:
                alias.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are unavailable")
            destination = alias / "app.deb"
            with self.assertRaises(self.core.DownloadRejected):
                downloader.download(
                    "https://download.example.invalid/app.deb",
                    destination,
                    hashlib.sha256(payload).hexdigest(),
                )
            self.assertFalse((outside / "app.deb").exists())

    def test_download_aborts_before_writing_past_the_size_limit(self):
        payload = b"0123456789"
        downloader = self.core.SecureDownloader(
            opener=lambda request, timeout=30: self.Response(payload),
            max_bytes=5,
        )
        with CanonicalTempDirectory() as directory:
            destination = pathlib.Path(directory) / "app.deb"
            with self.assertRaises(self.core.DownloadRejected):
                downloader.download(
                    "https://download.example.invalid/app.deb",
                    destination,
                    hashlib.sha256(payload).hexdigest(),
                )
            self.assertFalse(destination.exists())
            partial = destination.with_suffix(".deb.part")
            self.assertFalse(partial.exists())

    def test_spark_mirror_reuses_partial_and_only_installs_an_exact_match(self):
        data = b"abcdef"
        digest = hashlib.sha256(data).hexdigest()
        origin = self.core.SPARK_BASE_URL + "/store/tools/demo/demo_1_amd64.deb"
        urls = self.core.spark_artifact_urls(origin)
        calls = []

        def opener(request, timeout):
            calls.append((request.full_url, request.get_header("Range")))
            if len(calls) == 1:
                first = self.Response(data[:3], final_url=urls[0])
                first.headers = {"Content-Length": "6"}
                return first
            return self.Response(data[3:], status=206, final_url=urls[1])

        downloader = self.core.SecureDownloader(
            opener=opener, sleeper=lambda _: None, allowed_hosts=self.core.SPARK_ALLOWED_HOSTS)
        with CanonicalTempDirectory() as root:
            destination = pathlib.Path(root) / "包 1.deb"
            downloader.download(origin, destination, digest, mirrors=urls[1:])
            self.assertEqual(data, destination.read_bytes())
        self.assertEqual([(origin, None), (urls[1], "bytes=3-")], calls)
        self.assertEqual(origin, self.core.spark_artifact_urls(urls[1])[1])

    def test_spark_rejects_foreign_redirect_before_open_and_stops_on_bad_hash(self):
        handler = self.core._CheckedRedirect(self.core.SPARK_ALLOWED_HOSTS)
        with self.assertRaises(self.core.DownloadRejected):
            handler.redirect_request(None, None, 302, "", {}, "https://example.invalid/path")
        for url in ("https://other.invalid/store/a/b.deb",
                    self.core.SPARK_BASE_URL + "/store/tools/../b.deb",
                    self.core.SPARK_BASE_URL + "/store/tools/b.deb?url=other"):
            with self.assertRaises(self.core.DownloadRejected):
                self.core.spark_artifact_urls(url)
        urls = self.core.spark_artifact_urls(self.core.SPARK_BASE_URL + "/store/tools/demo/a.deb")
        seen = []

        def corrupt(request, timeout):
            seen.append(request.full_url)
            return self.Response(b"bad", final_url=request.full_url)

        downloader = self.core.SecureDownloader(opener=corrupt, attempts=2,
                                                allowed_hosts=self.core.SPARK_ALLOWED_HOSTS)
        with CanonicalTempDirectory() as root:
            destination = pathlib.Path(root) / "app.deb"
            with self.assertRaises(self.core.IntegrityError):
                downloader.download(urls[0], destination, "b" * 64, mirrors=urls[1:])
            self.assertFalse(destination.exists())
            self.assertFalse(destination.with_suffix(".deb.part").exists())
        self.assertEqual(list(urls), seen)

    def test_download_hashes_in_chunks_without_read_bytes(self):
        source = inspect.getsource(self.core.SecureDownloader.download)
        self.assertNotIn("partial.read_bytes()", source)
        self.assertIn("digest.update(chunk)", source)

    def test_download_opens_partial_files_without_following_symlinks(self):
        source = CORE_PATH.read_text(encoding="utf-8").split(
            "class SecureDownloader", 1)[1].split("def default_catalog", 1)[0]
        self.assertIn("O_NOFOLLOW", source)
        self.assertIn("os.fstat", source)
        self.assertIn("stat.S_ISREG", source)


class MingStoreUiPresenceTests(unittest.TestCase):
    def test_store_ui_asset_exists(self):
        self.assertTrue(UI_PATH.is_file())


@unittest.skipUnless(UI_PATH.is_file() and CORE_PATH.is_file(), "Ming Store UI is not implemented yet")
class MingStoreUiLogicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ui = load_module("ming_store_ui", UI_PATH)

    def test_navigation_and_ming_mint_style_are_explicit(self):
        self.assertEqual(
            ("home", "categories", "featured", "downloads", "installed", "updates", "local", "sources", "failures"),
            self.ui.NAVIGATION,
        )
        self.assertIn("Ming 应用商店", self.ui.APP_NAME)
        self.assertIn("#1f8a70", self.ui.MING_MINT_CSS.lower())

    def test_featured_list_filters_unique_apps_without_providers(self):
        controller = self.ui.StoreController(catalog=object())
        # Five reviewed official-download references (one was the previous
        # Typora placeholder) add four distinct display rows, not installable
        # entries. Source-backed includes website and hold variants.
        counts = {"社交":8, "办公":14, "浏览器":5, "开发":11, "影音":12, "工具":11,
                  "远程控制":4, "AI效率":12, "财经行情":4,
                  "网盘与下载":7, "输入法与系统工具":5, "学习教育":4, "游戏":2, "设计":7}
        entries = controller.featured_apps()
        self.assertEqual(93, len(entries))
        self.assertEqual(93, len({entry["name"] for entry in entries}))
        self.assertEqual(81, sum(bool(entry["sources"]) for entry in entries))
        self.assertEqual(["听岚音乐"], [entry["name"] for entry in controller.featured_apps("ming-music")])
        self.assertEqual(["CoCo Music"], [entry["name"] for entry in controller.featured_apps("cocomusic")])
        for category, count in counts.items():
            self.assertEqual(count, len(controller.featured_apps(category=category)))
        self.assertEqual(["微信"], [entry["name"] for entry in controller.featured_apps("  WECHAT  ", "社交")])
        self.assertEqual([], controller.featured_apps("wechat", "办公"))
        self.assertEqual(6, len(controller.featured_apps(wine_only=True)))
        self.assertEqual(["VS Code"], [entry["name"] for entry in controller.featured_apps("visual code")])
        self.assertEqual([], controller.featured_variants(controller.featured_apps("wegame")[0]))

    def test_featured_detail_keeps_vendor_and_wine_variants_separate(self):
        controller = self.ui.StoreController()
        variants = controller.featured_variants(controller.featured_apps("wechat")[0])
        self.assertEqual(["vendor-official", "wine-official"], [variant["source_id"] for variant in variants])
        self.assertEqual(["wechat", "wechat-wine"], [variant["item"]["app_id"] for variant in variants])

    def test_featured_references_match_static_catalogs_except_reviewed_appstream(self):
        controller = self.ui.StoreController()
        documents = {
            source_id: json.loads((CATALOG_ROOT / (source_id + ".json")).read_text(encoding="utf-8"))["applications"]
            for source_id in ("debian-apt", "vendor-official", "wine-official")
        }
        items = {(source_id, item["app_id"]): item for source_id, apps in documents.items() for item in apps}
        for entry in controller.featured_apps():
            for source_id, app_id in entry["sources"]:
                if (source_id, app_id) in (("debian-apt", "telegram-desktop"), ("debian-apt", "blender")):
                    continue
                item = items[(source_id, app_id)]
                if source_id == "vendor-official":
                    self.assertTrue(self.ui.official_link(item))
                    code = controller.core
                    fixed = set(code.PUBLISHER_DEB_PINS) | {"dbeaver","wechat","qq","tencent-meeting","xmind","utools"}
                    mode = "website" if app_id in code.VENDOR_PAGE_IDS | {"workbuddy"} else ("catalog" if app_id in fixed else "user-provided")
                    self.assertEqual(mode, item.get("installation_mode", "catalog"))

    def test_featured_apt_variant_checks_candidate_unless_already_installed(self):
        commands = []
        installed = {"value": False}
        candidate = {"version": "(none)"}

        def runner(command, timeout):
            commands.append(command[0])
            if command[0] == "dpkg-query":
                return (0, "ii\t2.0\tamd64", "") if installed["value"] else (1, "", "")
            if command[0] == "apt-cache":
                return 0, "  Candidate: %s\n" % candidate["version"], ""
            return 0, "amd64", ""

        core = self.ui._load_core()
        controller = self.ui.StoreController(catalog=core.default_catalog(CATALOG_ROOT, runner=runner))
        entry = controller.featured_apps("vlc")[0]
        unavailable = controller.featured_variants(entry)[0]
        self.assertIsNone(unavailable["item"])
        self.assertIn("没有可安装版本", unavailable["reason"])
        candidate["version"] = "2.1"
        self.assertEqual("2.1", controller.featured_variants(entry)[0]["item"]["resolved_version"])
        installed["value"] = True
        commands.clear()
        self.assertTrue(controller.featured_variants(entry)[0]["item"]["_installed_state"]["installed"])
        self.assertEqual(["dpkg-query"], commands)

    def test_controller_search_and_source_filter(self):
        class Catalog:
            def search(self, query, source_id=None):
                return [{"name": query, "source_id": source_id}]

        result = self.ui.StoreController(catalog=Catalog()).search("VLC", "debian-apt")
        self.assertEqual("VLC", result[0]["name"])
        self.assertEqual("debian-apt", result[0]["source_id"])

    def test_controller_groups_categories_and_reads_installed_state(self):
        class Catalog:
            def search(self, query, source_id=None):
                return [
                    {
                        "app_id": "vlc", "name": "VLC", "source_id": "debian-apt",
                        "categories": ["影音"],
                    },
                    {
                        "app_id": "gimp", "name": "GIMP", "source_id": "debian-apt",
                        "categories": ["图像"],
                    },
                ]

            def installed_state(self, source_id, app_id):
                return {
                    "installed": app_id == "vlc",
                    "version": "3.0" if app_id == "vlc" else None,
                    "architecture": "amd64" if app_id == "vlc" else None,
                }

        controller = self.ui.StoreController(catalog=Catalog())
        self.assertEqual({"影音", "图像"}, set(controller.categories()))
        installed = controller.installed_apps()
        self.assertEqual(["vlc"], [item["app_id"] for item in installed])
        self.assertEqual("3.0", installed[0]["installed_version"])

    def test_inventory_attaches_real_state_without_losing_unavailable_items(self):
        class Catalog:
            def search(self, query, source_id=None):
                return [
                    {"app_id": "vlc", "source_id": "debian-apt"},
                    {"app_id": "gimp", "source_id": "debian-apt"},
                ]

            def installed_state(self, source_id, app_id):
                if app_id == "gimp":
                    raise RuntimeError("dpkg busy")
                return {"installed": True, "version": "3.0", "architecture": "amd64"}

        inventory = self.ui.StoreController(catalog=Catalog()).inventory("")
        self.assertTrue(inventory[0]["_installed_state"]["installed"])
        self.assertEqual("3.0", inventory[0]["_installed_state"]["version"])
        self.assertFalse(inventory[1]["_installed_state"]["installed"])
        self.assertEqual("status_unavailable", inventory[1]["_installed_state"]["state"])

    def test_controller_reads_only_failed_journal_records(self):
        with CanonicalTempDirectory() as directory:
            path = pathlib.Path(directory) / "store.jsonl"
            path.write_text(
                '{"state":"succeeded","app_id":"vlc"}\n'
                '{"state":"failed","app_id":"gimp","error":"network"}\n'
                'not-json\n',
                encoding="utf-8",
            )
            failures = self.ui.StoreController.failure_records(path)
        self.assertEqual(1, len(failures))
        self.assertEqual("gimp", failures[0]["app_id"])

    def test_local_deb_is_inspected_but_never_executed(self):
        calls = []
        with CanonicalTempDirectory() as directory:
            source = pathlib.Path(directory) / "demo.deb"
            source.write_bytes(b"local deb")
            controller = self.ui.StoreController(
                catalog=object(),
                deb_inspector=lambda path: calls.append(path) or {
                    "package": "demo", "version": "1.0", "architecture": "amd64"
                },
            )
            result = controller.local_deb_detail(source)
        self.assertEqual("review_required", result["state"])
        self.assertEqual("demo", result["package"])
        self.assertEqual(1, len(calls))
        self.assertNotIn("command", result)

    def test_local_deb_reads_reordered_labels_and_description_continuations(self):
        with CanonicalTempDirectory() as directory:
            source = pathlib.Path(directory) / "metadata.deb"
            source.write_bytes(b"local deb")
            controller = self.ui.StoreController(catalog=object())
            output = (
                "Architecture: all\nDescription: Metadata test\n"
                " Package: description text\n .\n   Preformatted text\n"
                "Version: 2:1.0~rc1-1\nPackage: metadata+test\n"
            )
            completed = subprocess.CompletedProcess([], 0, output, "")
            with mock.patch.object(self.ui.subprocess, "run", return_value=completed):
                result = controller.local_deb_detail(source)

        self.assertEqual("metadata+test", result["package"])
        self.assertEqual("2:1.0~rc1-1", result["version"])
        self.assertEqual("all", result["architecture"])
        self.assertEqual("Metadata test\nPackage: description text\n\n  Preformatted text",
                         result["description"])

    def test_local_deb_rejects_incomplete_ambiguous_or_invalid_metadata(self):
        with CanonicalTempDirectory() as directory:
            source = pathlib.Path(directory) / "metadata.deb"
            source.write_bytes(b"local deb")
            controller = self.ui.StoreController(catalog=object())
            cases = {
                "Package: demo\nVersion: 1.0\n": "不完整",
                "Package: demo\nArchitecture: all\nDescription: Summary\n Version: 1.0\n": "不完整",
                "Package: demo\nPackage: other\nVersion: 1.0\nArchitecture: all\n": "格式无效",
                "Package: demo\n continued\nVersion: 1.0\nArchitecture: all\n": "格式无效",
                "Package: demo_unsafe\nVersion: 1.0\nArchitecture: all\n": "包名无效",
                "Package: demo\nVersion: bad version\nArchitecture: all\n": "版本无效",
                "Package: demo\nVersion: 1.0\nArchitecture: arm64\n": "架构不受支持",
            }
            for output, error in cases.items():
                completed = subprocess.CompletedProcess([], 0, output, "")
                with self.subTest(output=output), self.assertRaisesRegex(ValueError, error):
                    with mock.patch.object(self.ui.subprocess, "run", return_value=completed):
                        controller.local_deb_detail(source)

    def test_local_deb_reports_dpkg_deb_timeout(self):
        with CanonicalTempDirectory() as directory:
            source = pathlib.Path(directory) / "metadata.deb"
            source.write_bytes(b"local deb")
            controller = self.ui.StoreController(catalog=object())
            timeout = subprocess.TimeoutExpired("dpkg-deb", 15)
            with mock.patch.object(self.ui.subprocess, "run", side_effect=timeout):
                with self.assertRaisesRegex(ValueError, "无法读取 DEB 软件信息"):
                    controller.local_deb_detail(source)

    @unittest.skipUnless(shutil.which("dpkg-deb"), "requires dpkg-deb")
    def test_real_local_deb_review_and_authorized_staging(self):
        installer = load_module("ming_package_installer_for_store_test",
                                ROOT / "assets" / "ming-package-installer.py")
        with CanonicalTempDirectory() as directory:
            root = pathlib.Path(directory)
            build_dir = root / "build"
            control_dir = build_dir / "DEBIAN"
            control_dir.mkdir(parents=True)
            (control_dir / "control").write_text(
                "Architecture: all\n"
                "Description: Metadata regression fixture\n"
                " Package: this line is part of the description\n"
                " .\n"
                " Second paragraph\n"
                "Maintainer: Ming Test <test@example.invalid>\n"
                "Version: 2:1.0~rc1-1\n"
                "Package: ming+metadata-test\n",
                encoding="utf-8",
            )
            source = root / "sample package.deb"
            subprocess.run(["dpkg-deb", "--build", "--root-owner-group", str(build_dir), str(source)],
                           check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)

            staged_paths = []

            def authorize(command, **kwargs):
                self.assertEqual(["/usr/local/bin/ming-authorized-action", "package", "install"],
                                 command[:3])
                self.assertEqual(4, len(command))
                self.assertFalse(kwargs["shell"])
                staged = pathlib.Path(command[3])
                staged_paths.append(staged)
                self.assertEqual(root / "ming-os/store/local-deb", staged.parent)
                self.assertRegex(staged.name, r"^[0-9a-f]{32}\.deb$")
                self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o600)
                self.assertEqual(source.read_bytes(), staged.read_bytes())
                inspection = installer.PackageInstaller().inspect(staged)
                self.assertTrue(inspection["ok"], inspection)
                self.assertEqual(("ming+metadata-test", "2:1.0~rc1-1", "all"),
                                 tuple(inspection[name] for name in ("package", "version", "architecture")))
                return subprocess.CompletedProcess(command, 1, '{"state":"authorization_failed"}', "")

            controller = self.ui.StoreController(catalog=object(), command_runner=authorize)
            detail = controller.local_deb_detail(source)
            self.assertEqual("review_required", detail["state"])
            self.assertEqual("ming+metadata-test", detail["package"])
            self.assertEqual("2:1.0~rc1-1", detail["version"])
            self.assertEqual("all", detail["architecture"])
            self.assertEqual("Metadata regression fixture\nPackage: this line is part of the description"
                             "\n\nSecond paragraph", detail["description"])
            self.assertEqual([], staged_paths)
            with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(root)}), \
                    mock.patch.object(controller, "live_mode", return_value=False):
                install = controller.install_local_deb(source)
            self.assertEqual("authorization_failed", install["state"])
            self.assertEqual(1, len(staged_paths))
            self.assertFalse(staged_paths[0].exists())

    def test_local_deb_rejects_urls_symlinks_and_non_deb_files(self):
        controller = self.ui.StoreController(catalog=object(), deb_inspector=lambda path: {})
        with self.assertRaises(ValueError):
            controller.local_deb_detail("https://example.invalid/app.deb")
        with CanonicalTempDirectory() as directory:
            root = pathlib.Path(directory)
            text = root / "app.txt"
            text.write_text("x", encoding="utf-8")
            with self.assertRaises(ValueError):
                controller.local_deb_detail(text)
            target = root / "target.deb"
            target.write_bytes(b"x")
            link = root / "link.deb"
            try:
                link.symlink_to(target)
            except OSError:
                self.skipTest("symlinks are unavailable")
            with self.assertRaises(ValueError):
                controller.local_deb_detail(link)

    def test_authorization_command_is_structured_and_contains_no_shell(self):
        command = self.ui.StoreController.authorization_command(
            "install", "3dd63d98baf54ec0a0f44fdab623bde5"
        )
        self.assertEqual(
            ["/usr/local/bin/ming-authorized-action", "store", "install", "3dd63d98baf54ec0a0f44fdab623bde5"],
            command,
        )
        self.assertNotIn("sh", command)

    def test_missing_gtk_has_a_readable_status(self):
        status = self.ui.gtk_dependency_status(importer=lambda _name: (_ for _ in ()).throw(ImportError()))
        self.assertFalse(status["ok"])
        self.assertEqual("gtk_unavailable", status["state"])
        self.assertIn("图形", status["error"])

    def test_transaction_phase_labels_cover_each_user_visible_stage(self):
        self.assertEqual(
            {
                "resolving", "downloading", "verifying", "awaiting_authorization",
                "installing", "readback", "refreshing", "succeeded", "pausing", "paused",
                "refresh_warning", "failed", "toolbox_handoff_pending",
                "toolbox_handoff_timeout", "toolbox_result_invalid",
            },
            set(self.ui.TRANSACTION_PHASE_LABELS),
        )
        self.assertIn("校验", self.ui.TRANSACTION_PHASE_LABELS["verifying"])
        self.assertIn("授权", self.ui.TRANSACTION_PHASE_LABELS["awaiting_authorization"])

    def test_operation_presentation_never_turns_refresh_warning_into_full_success(self):
        warning = self.ui.operation_presentation({
            "ok": True, "state": "refresh_warning",
            "message": "软件已安装，但桌面入口刷新失败。",
        })
        self.assertEqual("warning", warning["tone"])
        self.assertEqual("重试刷新", warning["retry_label"])
        self.assertEqual("refresh", warning["retry_action"])
        failed = self.ui.operation_presentation({"ok": False, "state": "network_failed"})
        self.assertEqual("error", failed["tone"])
        self.assertEqual("重试", failed["retry_label"])

    def test_responsive_layout_collapses_sidebar_below_700_pixels(self):
        self.assertEqual("compact", self.ui.layout_mode(699))
        self.assertEqual("wide", self.ui.layout_mode(700))

    def test_packagekit_is_query_only_and_requires_daemon_and_aptcc(self):
        existing = {
            "/usr/libexec/packagekitd",
            "/usr/lib/packagekit-backend/libpk_backend_aptcc.so",
        }
        ready = self.ui.packagekit_capability(
            which=lambda name: "/usr/bin/pkcon" if name == "pkcon" else None,
            exists=lambda path: path in existing,
        )
        self.assertTrue(ready["available"])
        self.assertEqual("query_only", ready["mode"])
        self.assertTrue(ready["root_re_resolve_required"])
        missing = self.ui.packagekit_capability(
            which=lambda _name: "/usr/bin/pkcon",
            exists=lambda _path: False,
        )
        self.assertFalse(missing["available"])
        self.assertEqual("apt_provider", missing["fallback"])
        wrong_backend = self.ui.packagekit_capability(
            which=lambda _name: "/usr/bin/pkcon",
            exists=lambda path: path in {
                "/usr/libexec/packagekitd",
                "/usr/lib/packagekit-backend/libpk_backend_apt.so",
            },
        )
        self.assertFalse(wrong_backend["available"])

    def test_controller_lists_updates_from_exact_provider_candidates(self):
        class Provider:
            def get(self, app_id):
                return {"app_id": app_id, "package_name": app_id}

            def resolve(self, app_id):
                return {"resolved_version": "2.0" if app_id == "vlc" else "1.0"}

        class Registry:
            def get(self, _source_id):
                return Provider()

        class Catalog:
            registry = Registry()

            def search(self, query, source_id=None):
                return [
                    {"app_id": "vlc", "source_id": "debian-apt", "enabled": True},
                    {"app_id": "gimp", "source_id": "debian-apt", "enabled": True},
                ]

            def installed_state(self, source_id, app_id):
                return {"installed": True, "version": "1.0", "architecture": "amd64"}

        controller = self.ui.StoreController(
            catalog=Catalog(), version_comparator=lambda installed, candidate: installed != candidate,
        )
        updates = controller.available_updates()
        self.assertEqual(["vlc"], [item["app_id"] for item in updates])
        self.assertEqual("1.0", updates[0]["installed_version"])
        self.assertEqual("2.0", updates[0]["available_version"])

    def test_updates_list_batches_managed_debian_candidates(self):
        provider = mock.Mock()
        provider.trusted_debian_main_versions.return_value = {"cherrytree": "2.0", "darktable": "1.0"}
        catalog = types.SimpleNamespace(registry=types.SimpleNamespace(get=lambda _source: provider))
        controller = self.ui.StoreController(catalog=catalog, version_comparator=lambda a, b: a != b)
        items = [dict(app_id=name, source_id="debian-apt", origin="debian-main", enabled=True,
                      installed_version="1.0") for name in ("cherrytree", "darktable")]
        controller.installed_apps = mock.Mock(return_value=items)
        self.assertEqual(["cherrytree"], [item["app_id"] for item in controller.available_updates()])
        provider.trusted_debian_main_versions.assert_called_once_with(items)
        provider.resolve.assert_not_called()

    def test_failure_retry_uses_refresh_for_refresh_warning(self):
        controller = self.ui.StoreController(catalog=object())
        calls = []
        controller.run_transaction = lambda action, source, app: (
            calls.append((action, source, app)) or {"ok": True, "state": "succeeded"}
        )
        result = controller.retry_failure({
            "state": "refresh_warning", "action": "install",
            "provider": "debian-apt", "app_id": "vlc",
        })
        self.assertTrue(result["ok"])
        self.assertEqual([("refresh", "debian-apt", "vlc")], calls)
        with self.assertRaises(ValueError):
            controller.retry_failure({
                "state": "failed", "action": "sh -c", "provider": "debian-apt", "app_id": "vlc",
            })

    def test_diagnostic_upload_requires_explicit_confirmation(self):
        controller = self.ui.StoreController(catalog=object())
        self.assertEqual(
            ["/usr/local/bin/ming-diagnostic-bundle"],
            controller.diagnostic_command(upload=False),
        )
        with self.assertRaises(PermissionError):
            controller.diagnostic_command(upload=True, confirmed=False)
        self.assertEqual(
            ["/usr/local/bin/ming-diagnostic-upload"],
            controller.diagnostic_command(upload=True, confirmed=True),
        )

    def test_diagnostic_result_is_redacted_before_display(self):
        completed = type("Completed", (), {
            "returncode": 0,
            "stdout": "bundle ready password=hunter2 token=private",
            "stderr": "",
        })()
        controller = self.ui.StoreController(
            catalog=object(), command_runner=lambda *args, **kwargs: completed,
        )
        result = controller.run_diagnostic()
        self.assertTrue(result["ok"])
        self.assertNotIn("hunter2", result["message"])
        self.assertNotIn("private", result["message"])

    def test_log_reader_limits_records_and_uses_redaction(self):
        with CanonicalTempDirectory() as directory:
            path = pathlib.Path(directory) / "store.jsonl"
            path.write_text(
                "".join(
                    json.dumps({"state": "failed", "detail": "password=secret", "index": index}) + "\n"
                    for index in range(130)
                ),
                encoding="utf-8",
            )
            records = self.ui.StoreController.read_log(path, limit=20)
        self.assertEqual(20, len(records))
        self.assertEqual(129, records[-1]["index"])
        self.assertNotIn("secret", json.dumps(records))

    def test_background_transaction_reports_progress_and_runtime_failure(self):
        class Catalog:
            class Registry:
                def get(self, _source_id):
                    return type("Provider", (), {
                        "get": lambda self, _app: {"version": "1.0"},
                        "resolve": lambda self, _app: {"resolved_version": "1.0"},
                    })()
            registry = Registry()

        progress = []
        controller = self.ui.StoreController(
            catalog=Catalog(),
            command_runner=lambda *args, **kwargs: (_ for _ in ()).throw(OSError("missing helper")),
        )
        controller.live_mode = lambda: False
        with CanonicalTempDirectory() as directory:
            controller.create_transaction = lambda *args, **kwargs: {
                "request_id": "a" * 32,
            }
            controller.result_journal_path = lambda: pathlib.Path(directory) / "result.jsonl"
            result = controller.run_transaction(
                "install", "debian-apt", "vlc", progress_callback=progress.append,
            )
        self.assertFalse(result["ok"])
        self.assertEqual("runtime_missing", result["state"])
        self.assertEqual("awaiting_authorization", progress[0]["state"])
        self.assertEqual("failed", progress[-1]["state"])

    def test_journal_write_failure_does_not_hide_successful_transaction(self):
        class Catalog:
            class Registry:
                def get(self, _source_id):
                    return type("Provider", (), {
                        "get": lambda self, _app: {"version": "1.0"},
                        "resolve": lambda self, _app: {"resolved_version": "1.0"},
                    })()
            registry = Registry()

        completed = type("Completed", (), {
            "returncode": 0,
            "stdout": '{"ok":true,"state":"succeeded","message":"done"}',
            "stderr": "",
        })()
        controller = self.ui.StoreController(
            catalog=Catalog(), command_runner=lambda *args, **kwargs: completed,
        )
        controller.live_mode = lambda: False
        controller.create_transaction = lambda *args, **kwargs: {"request_id": "a" * 32}

        class BrokenJournal:
            def write(self, _result):
                raise OSError("disk full")

        controller.core.TransactionJournal = lambda _path: BrokenJournal()
        result = controller.run_transaction("install", "debian-apt", "vlc")
        self.assertTrue(result["ok"])
        self.assertEqual("succeeded", result["state"])

    def test_gtk_source_wires_navigation_breakpoint_detail_and_diagnostics(self):
        source = UI_PATH.read_text(encoding="utf-8")
        self.assertIn('sidebar.connect("row-selected"', source)
        self.assertIn("Adw.Breakpoint", source)
        self.assertIn("GLib.idle_add", source)
        self.assertIn("build_detail", source)
        self.assertIn("show_failures", source)
        self.assertIn("confirm_diagnostic_upload", source)
        self.assertIn("load_page_async", source)
        self.assertIn("load_local_deb_async", source)
        self.assertIn("page_generation", source)


if __name__ == "__main__":
    unittest.main()
