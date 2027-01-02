import hashlib
import importlib.util
import inspect
import json
import os
import pathlib
import tempfile
import time
import types
import unittest
from contextlib import contextmanager
from unittest import mock


ROOT = pathlib.Path(__file__).resolve().parents[1]
CONTROL_PATH = ROOT / "assets" / "ming-store-control.py"


def non_root_posix():
    """True when the runner cannot create root-owned trusted directories.

    Claim locks are root-only. Artifact tests run in private per-test
    directories without writing to the system package cache.
    """
    return os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() != 0


NEEDS_ROOT = "requires root-owned trusted directories (passes when run as uid 0)"


def load_script(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MingStoreControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.control_module = load_script("ming_store_control_tests", CONTROL_PATH)

    def make_control(self, runner=None, claim_base=None):
        return self.control_module.StoreControl(
            environ={"PKEXEC_UID": "1000"},
            runner=runner or (lambda _command, timeout=300: (0, "", "")),
            catalog_root=ROOT / "assets/ming-store-catalog",
            claim_base=claim_base or pathlib.Path(tempfile.gettempdir()) / "ming-store-control-tests",
            euid_getter=lambda: 0,
        )

    def request(self, action="install"):
        return types.SimpleNamespace(
            request_id="a" * 32,
            uid=1000,
            action=action,
            provider="debian-apt",
            app_id="vlc",
            expected_version="3.0.21",
        )

    def prepare(self, control, request, temp_path):
        account = types.SimpleNamespace(pw_name="alice")
        control._live_mode = lambda: False
        control._caller = lambda: (1000, account)
        control._load_request = lambda uid, action, request_id: (temp_path, request)
        control._journal = lambda *_args: None
        control._refresh_desktop = lambda *_args: {
            "desktop_database": True, "icon_cache": True,
        }
        @contextmanager
        def claim(_uid, _request_id):
            yield
        control._claim_request = claim

    @staticmethod
    def enable_spark_policy(control):
        control._spark_policy = lambda: {
            "schema": "ming.store.spark-public.v1",
            "provider": "spark-public",
            "installation_enabled": True,
            "key_fingerprint": "9D9AA859F75024B1A1ECE16E0E41D354A29A440C",
        }

    def test_install_uses_exact_resolved_apt_candidate_and_reads_back(self):
        calls = []

        def runner(command, timeout=300):
            calls.append(tuple(command))
            return 0, "", ""

        control = self.make_control(runner)
        request = self.request()
        provider = types.SimpleNamespace(
            get=lambda _app_id: {"package_name": "vlc"},
            resolve=lambda _app_id: {
                "package_name": "vlc", "resolved_version": "3.0.21",
                "apt_target": "vlc=3.0.21",
            },
        )
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "request.json"
            path.write_text("{}", encoding="utf-8")
            self.prepare(control, request, path)
            control._provider = lambda _request: provider
            control._installed = lambda _package: {
                "installed": True, "version": "3.0.21", "architecture": "amd64",
            }
            result = control.execute("install", "a" * 32)
        self.assertTrue(result["ok"])
        apt = next(command for command in calls if command and command[0] == "apt-get")
        self.assertIn("vlc=3.0.21", apt)
        self.assertIn("Acquire::Retries=3", apt)
        self.assertNotIn("sh", apt)
        self.assertNotIn("-c", apt)

    def test_artifact_root_creation_failure_returns_control_error_without_apt(self):
        control = self.make_control()
        with tempfile.TemporaryDirectory() as directory:
            # Block with a regular file so creating the artifact root fails for
            # any uid: a root runner can create even a missing /-level directory,
            # which would silently defeat this fixture.
            blocker = pathlib.Path(directory) / "not-a-directory"
            blocker.write_text("blocker", encoding="utf-8")
            control.artifact_root = blocker / "ming-store"
            with self.assertRaises(self.control_module.StoreControlError) as caught:
                control._secure_artifact_dir("a" * 32)
        self.assertIn(caught.exception.state, {"runtime_missing", "runtime_untrusted"})

    def test_curated_debian_update_rejects_same_or_lower_candidate_before_mutation(self):
        control = self.make_control(lambda command, timeout=300: (1, "", ""))
        request = self.request("update")
        request.app_id = "cherrytree"
        item = {"package_name": "cherrytree", "origin": "debian-main"}
        control._provider = lambda _request: types.SimpleNamespace(
            get=lambda _app_id: item,
            resolve=lambda _app_id: dict(item, resolved_version="3.0.21", apt_target="cherrytree=3.0.21"),
        )
        control._installed = lambda _package: {"installed": True, "version": "4.0", "architecture": "amd64"}
        control._apt_install = mock.Mock()
        self.prepare(control, request, pathlib.Path("unused"))
        with self.assertRaises(self.control_module.StoreControlError) as caught:
            control.execute("update", request.request_id)
        self.assertEqual("candidate_not_newer", caught.exception.state)
        control._apt_install.assert_not_called()

    def test_install_rejects_architecture_mismatch_after_apt_readback(self):
        control = self.make_control(lambda command, timeout=300: (0, "", ""))
        request = self.request()
        provider = types.SimpleNamespace(
            get=lambda _app_id: {"package_name": "vlc"},
            resolve=lambda _app_id: {
                "package_name": "vlc", "resolved_version": "3.0.21",
                "resolved_architecture": "amd64", "apt_target": "vlc=3.0.21",
            },
        )
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "request.json"
            path.write_text("{}", encoding="utf-8")
            self.prepare(control, request, path)
            control._provider = lambda _request: provider
            control._installed = lambda _package: {
                "installed": True, "version": "3.0.21", "architecture": "i386",
            }
            with self.assertRaises(self.control_module.StoreControlError) as caught:
                control.execute("install", "a" * 32)
        self.assertEqual("readback_failed", caught.exception.state)

    def test_ming_official_install_downloads_release_deb_and_reads_back_architecture(self):
        payload = b"official deb"
        digest = hashlib.sha256(payload).hexdigest()
        request = self.request()
        request.provider = "ming-official"
        request.app_id = "ming-store"
        item = {"package_name": "ming-store", "install_method": "deb"}
        resolved = {
            "package_name": "ming-store", "resolved_version": "26.4.1~rc4",
            "resolved_architecture": "amd64", "apt_target": "ming-store=26.4.1~rc4",
            "download_url": "https://github.com/bzm2008/ming-os/releases/download/v26.4.1-rc4/ming-store_26.4.1~rc4_amd64.deb",
            "artifact_filename": "ming-store_26.4.1~rc4_amd64.deb",
            "sha256": digest, "identity": {"sha256": digest},
        }
        calls = []

        class Downloader:
            def download(self, url, destination, expected_sha256):
                calls.append((url, expected_sha256))
                pathlib.Path(destination).write_bytes(payload)
                return {"ok": True, "sha256": expected_sha256}

        def runner(command, timeout=300):
            calls.append(tuple(command))
            if command[0] == "dpkg-deb":
                return 0, "ming-store\n26.4.1~rc4\namd64\nDepends:\nPre-Depends:\n", ""
            return 0, "", ""

        control = self.make_control(runner)
        control.downloader = Downloader()
        control.official_downloader = Downloader()
        control._installed = lambda _package: {
            "installed": True, "version": "26.4.1~rc4", "architecture": "amd64",
        }
        with tempfile.TemporaryDirectory() as directory:
            control.artifact_root = pathlib.Path(directory) / "artifacts"
            result = control._official_install(request, item, resolved, "install")
        self.assertTrue(result["installed"])
        self.assertEqual("amd64", result["architecture"])
        self.assertEqual(resolved["download_url"], calls[0][0])

    def test_download_pause_preserves_partial_across_new_opaque_request(self):
        import io
        control = self.make_control()
        data = b"abcdef"
        digest = hashlib.sha256(data).hexdigest()
        url = control.core.SPARK_BASE_URL + "/store/tools/demo/app.deb"
        request = self.request()
        request.provider = "spark-public"
        seen = []

        def opener(req, timeout):
            offset = 3 if req.get_header("Range") else 0
            seen.append(offset)
            response = io.BytesIO(data[offset:])
            response.headers = {"Content-Length": str(len(data) - offset)}
            response.getcode = lambda: 206 if offset else 200
            response.geturl = lambda: url
            return response

        def pause(received, total, host):
            if received == 3:
                raise self.control_module.StoreControlError("paused", "已暂停")

        downloader = control.core.SecureDownloader(
            opener=opener, chunk_size=3, allowed_hosts=control.core.SPARK_ALLOWED_HOSTS)
        with tempfile.TemporaryDirectory() as directory:
            control.artifact_root = pathlib.Path(directory) / "private"
            destination = control._secure_artifact_dir(request.request_id) / "app.deb"
            control._download_status = pause
            with self.assertRaises(self.control_module.StoreControlError) as caught:
                control._artifact(request, downloader, url, destination, digest)
            self.assertEqual("paused", caught.exception.state)
            self.assertFalse(destination.exists())
            request.request_id = "b" * 32
            destination = control._secure_artifact_dir(request.request_id) / "app.deb"
            control._download_status = mock.Mock()
            control._artifact(request, downloader, url, destination, digest)
            self.assertEqual(data, destination.read_bytes())
            self.assertEqual([0, 3], seen)

    def test_primary_only_download_is_rechecked_after_user_confirmation(self):
        control = self.make_control(self.control_module.default_runner)
        control.supports_review = control.streaming = True
        policy = control.core.install_review()
        first = dict(primary={"source":"Debian trixie main"}, dependencies=[], needs_network=True,
                     download_bytes=80, digest="c"*64)
        control._confirm_dependencies = mock.Mock()
        control._apt_download = mock.Mock()
        control._call = mock.Mock()
        with mock.patch.object(control.core, "install_review", return_value=policy), \
                mock.patch.object(policy, "review", side_effect=[first, dict(first, download_bytes=81)]):
            with self.assertRaises(self.control_module.StoreControlError) as error:
                control._apt_install(self.request(), "vlc=1")
        self.assertEqual(error.exception.state, "candidate_changed")
        control._confirm_dependencies.assert_called_once_with(policy, first)
        control._apt_download.assert_not_called()
        control._call.assert_not_called()

    def test_apt_pause_cannot_enter_mutating_phase(self):
        control = self.make_control()
        control.streaming = True
        control._apt_download = mock.Mock(side_effect=self.control_module.StoreControlError("paused", "已暂停"))
        control._call = mock.Mock()
        with self.assertRaises(self.control_module.StoreControlError):
            control._apt_install(self.request(), "vlc=1")
        self.assertIn("--no-remove", control._apt_download.call_args[0][0])
        control._call.assert_not_called()

    def test_install_failure_checks_the_exact_object_and_suppresses_raw_output(self):
        for status, version, expected in (("iF ", "3", "configuration_pending"), ("iiR", "3", "configuration_pending"),
                                          ("iF ", "2", "install_failed"), ("rc ", "3", "install_failed")):
            calls = []
            def runner(command, timeout=15):
                calls.append(command[0])
                if command[0] == "apt-get":
                    return 1, "", "private fixture"
                return 0, "%s\t%s\tamd64\n" % (status, version), ""
            control = self.make_control(runner)
            control._journal = lambda *_: None
            with self.assertRaises(self.control_module.StoreControlError) as caught:
                control._apt_install(self.request(), "/local.deb", package="demo", version="3")
            self.assertEqual(caught.exception.state, expected)
            self.assertNotIn("private fixture", str(caught.exception))
            self.assertEqual(calls, ["apt-get", "dpkg-query"])

    def test_removal_rejects_partial_state_and_query_failure_but_preserves_config(self):
        prefix = "dpkg\tii \n"
        for code, raw in ((1, prefix), (0, ""), (0, "malformed"), (0, "demo\trc \n"),
                          (0, prefix+"demo\tiiR\n"), (0, prefix+"demo\tiF \n"),
                          (0, prefix+"demo\tih\n"), (0, prefix+"demo\trc \ndemo\thi \n")):
            control = self.make_control(lambda *a, **kw: (code, raw, ""))
            with self.assertRaises(self.control_module.StoreControlError) as caught:
                control._verify_removed("demo")
            self.assertEqual(caught.exception.state, "readback_failed")
        for raw in (prefix, prefix+"demo\trc \n", prefix+"demo\tun \n"):
            control = self.make_control(lambda *a, **kw: (0, raw, ""))
            self.assertFalse(control._verify_removed("demo")["installed"])

    def test_root_simulation_never_reconfigures_unrelated_pending_packages(self):
        for extra in ("Conf other", "Purg other", "Inst another", "Remv ming-calculator:i386"):
            calls = []
            def runner(command, timeout=15):
                calls.append(command)
                return 0, "Remv ming-calculator [27]\n" + extra + "\n", ""
            control = self.make_control(runner)
            request = self.request("remove")
            request.app_id = "ming-calculator"
            self.prepare(control, request, pathlib.Path("unused"))
            control._is_protected = lambda _: False
            control._provider = lambda _: types.SimpleNamespace(get=lambda _: {"package_name":request.app_id})
            with self.assertRaises(self.control_module.StoreControlError) as caught:
                control.execute("remove", request.request_id)
            self.assertEqual(caught.exception.state, "protected_package")
            self.assertEqual(len(calls), 1)

    def test_remove_aborts_before_touching_dependent_app(self):
        calls = []

        def runner(command, timeout=30):
            calls.append(command)
            return 0, "Remv ming-search [27]\nRemv ming-calculator [27]\n", ""

        control = self.make_control(runner)
        request = self.request("remove")
        request.app_id = "ming-calculator"
        self.prepare(control, request, pathlib.Path("unused"))
        control._is_protected = lambda _: False
        control._provider = lambda _: types.SimpleNamespace(get=lambda _: {"package_name": request.app_id})
        with self.assertRaises(self.control_module.StoreControlError) as caught:
            control.execute("remove", request.request_id)
        self.assertEqual("protected_package", caught.exception.state)
        self.assertEqual(1, len(calls))
        self.assertIn("-s", calls[0])
        self.assertNotIn("-y", calls[0])

    def test_changed_candidate_is_rejected_before_apt(self):
        calls = []
        def runner(command, timeout=300):
            calls.append(tuple(command))
            if command and command[0] == "dpkg-deb":
                return 0, "demo\n1.2.3\namd64\n", ""
            return 0, "", ""

        control = self.make_control(runner)
        request = self.request()
        provider = types.SimpleNamespace(
            get=lambda _app_id: {"package_name": "vlc"},
            resolve=lambda _app_id: {
                "package_name": "vlc", "resolved_version": "3.0.22",
                "apt_target": "vlc=3.0.22",
            },
        )
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "request.json"
            path.write_text("{}", encoding="utf-8")
            self.prepare(control, request, path)
            control._provider = lambda _request: provider
            with self.assertRaises(self.control_module.StoreControlError) as caught:
                control.execute("install", "a" * 32)
        self.assertEqual("candidate_changed", caught.exception.state)
        self.assertFalse(any(command and command[0] == "apt-get" for command in calls))

    def test_protected_package_remove_is_rejected_without_apt(self):
        calls = []
        def runner(command, timeout=300):
            calls.append(tuple(command))
            if command and command[0] == "dpkg-deb":
                return 0, "demo\n1.2.3\namd64\nDepends: libc6\n", ""
            return 0, "", ""

        control = self.make_control(runner)
        request = self.request(action="remove")
        provider = types.SimpleNamespace(
            get=lambda _app_id: {"package_name": "ming-store"},
        )
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "request.json"
            path.write_text("{}", encoding="utf-8")
            self.prepare(control, request, path)
            control._provider = lambda _request: provider
            with self.assertRaises(self.control_module.StoreControlError) as caught:
                control.execute("remove", "a" * 32)
        self.assertEqual("protected_package", caught.exception.state)
        self.assertFalse(any(command and command[0] == "apt-get" for command in calls))

    def test_catalog_protected_flag_blocks_remove_without_apt(self):
        calls = []
        def runner(command, timeout=300):
            calls.append(tuple(command))
            if command and command[0] == "dpkg-deb":
                return 0, "demo\n1.2.3\namd64\nDepends: libc6\n", ""
            return 0, "", ""

        control = self.make_control(runner)
        request = self.request(action="remove")
        provider = types.SimpleNamespace(
            get=lambda _app_id: {"package_name": "vlc", "protected": True},
        )
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "request.json"
            path.write_text("{}", encoding="utf-8")
            self.prepare(control, request, path)
            control._provider = lambda _request: provider
            control._is_protected = lambda _package: False
            with self.assertRaises(self.control_module.StoreControlError) as caught:
                control.execute("remove", "a" * 32)
        self.assertEqual("protected_package", caught.exception.state)
        self.assertFalse(any(command and command[0] == "apt-get" for command in calls))

    def test_desktop_retry_never_runs_apt_or_changes_packages(self):
        for pending in (False, True):
            request = self.request("refresh")
            control = self.make_control()
            self.prepare(control, request, None)
            control._provider = lambda _: types.SimpleNamespace(get=lambda _: {"package_name": "vlc"})
            control._call = mock.Mock(side_effect=AssertionError("unexpected external package command"))
            control._installed = mock.Mock(return_value={"installed": False, "pending": pending})
            control._refresh_desktop = mock.Mock(return_value={"desktop_state": True})
            if pending:
                with self.assertRaises(self.control_module.StoreControlError) as error:
                    control.execute("refresh", request.request_id)
                self.assertEqual(error.exception.state, "configuration_pending")
                control._refresh_desktop.assert_not_called()
            else:
                self.assertEqual(control.execute("refresh", request.request_id)["state"], "succeeded")
                control._refresh_desktop.assert_called_once_with(1000, "alice")
            control._installed.assert_called_once_with("vlc")
            control._call.assert_not_called()

    def test_refresh_failure_is_a_warning_after_verified_install(self):
        control = self.make_control()
        request = self.request()
        provider = types.SimpleNamespace(
            get=lambda _app_id: {"package_name": "vlc"},
            resolve=lambda _app_id: {
                "package_name": "vlc", "resolved_version": "3.0.21",
                "apt_target": "vlc=3.0.21",
            },
        )
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "request.json"
            path.write_text("{}", encoding="utf-8")
            self.prepare(control, request, path)
            control._provider = lambda _request: provider
            control._installed = lambda _package: {
                "installed": True, "version": "3.0.21", "architecture": "amd64",
            }
            control._refresh_desktop = lambda *_args: {
                "desktop_database": False, "icon_cache": True,
            }
            result = control.execute("install", "a" * 32)
        self.assertEqual("refresh_warning", result["state"])
        self.assertIn("桌面入口刷新失败", result["message"])

    def test_request_id_is_exactly_lowercase_hex(self):
        control = self.make_control()
        with self.assertRaises(self.control_module.StoreControlError):
            control._load_request(1000, "install", "../" + "a" * 32)
        with self.assertRaises(self.control_module.StoreControlError):
            control._load_request(1000, "install", "A" * 32)

    def test_request_is_opened_once_without_following_links(self):
        source = inspect.getsource(self.control_module.StoreControl._load_request)
        self.assertIn("os.O_NOFOLLOW", source)
        self.assertIn("os.fstat", source)
        self.assertNotIn("path.read_text", source)

    @unittest.skipIf(non_root_posix(), NEEDS_ROOT)
    def test_request_claim_rejects_concurrent_reuse_and_releases_afterward(self):
        with tempfile.TemporaryDirectory() as directory:
            control = self.make_control(claim_base=pathlib.Path(directory) / "claims")
            with control._claim_request(1000, "a" * 32):
                with self.assertRaises(self.control_module.StoreControlError) as caught:
                    with control._claim_request(1000, "a" * 32):
                        pass
            self.assertEqual("request_in_progress", caught.exception.state)
            with control._claim_request(1000, "a" * 32):
                pass

    def test_claimed_request_is_consumed_before_the_package_operation(self):
        source = inspect.getsource(self.control_module.StoreControl._execute_request)
        self.assertNotIn("path.unlink", source)
        loader = inspect.getsource(self.control_module.StoreControl._load_request)
        self.assertIn("os.replace", loader)
        self.assertIn("claimed", loader)
        self.assertLess(loader.index("os.replace"), loader.index("os.open"))

    @unittest.skipUnless(os.name == "posix", "POSIX desktop runtime")
    def test_request_consumed_on_user_tmpfs_with_separate_root_lock(self):
        control = self.make_control()
        uid = os.getuid()
        req_id = "a" * 32
        with tempfile.TemporaryDirectory() as directory:
            control.request_base = pathlib.Path(directory) / "user"
            control.claim_base = pathlib.Path(directory) / "root-lock"
            path = control._request_path(uid, req_id)
            path.parent.mkdir(parents=True)
            payload = dict(vars(self.request()), uid=uid, schema=control.core.TRANSACTION_SCHEMA,
                           created_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
            path.write_text(json.dumps(payload))
            path.chmod(0o600)
            replace = os.replace

            def same_mount(src, dest, *, src_dir_fd, dst_dir_fd):
                self.assertEqual(src_dir_fd, dst_dir_fd)
                self.assertFalse(os.path.isabs(dest))
                replace(src, dest, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
                path.write_text("next request")

            with mock.patch.object(os, "replace", side_effect=same_mount):
                claimed, request = control._load_request(uid, "install", req_id)
            self.assertEqual(payload, request.to_dict())
            self.assertFalse(claimed.exists())
            self.assertEqual("next request", path.read_text())

    @unittest.skipUnless(os.name == "posix", "POSIX desktop runtime")
    def test_request_parent_link_does_not_move_the_target(self):
        control = self.make_control()
        with tempfile.TemporaryDirectory() as directory:
            control.request_base = pathlib.Path(directory) / "user"
            path = control._request_path(os.getuid(), "a" * 32)
            path.parent.parent.mkdir(parents=True)
            path.parent.symlink_to(directory, target_is_directory=True)
            path.write_text("unchanged")
            with self.assertRaises(self.control_module.StoreControlError):
                control._load_request(os.getuid(), "install", "a" * 32)
            self.assertEqual("unchanged", path.read_text())

    def test_ming_shell_refresh_does_not_invoke_old_desktop_tools(self):
        runner = mock.Mock(return_value=(0, "", ""))
        control = self.make_control(runner)
        with mock.patch.object(pathlib.Path, "is_file", return_value=True):
            checks = control._refresh_desktop(1000, "alice")
        self.assertEqual({"desktop_database": True, "icon_cache": True}, checks)
        self.assertEqual(2, runner.call_count)

    def test_architecture_independent_apt_candidate_on_amd64(self):
        control = self.make_control()
        self.prepare(control, self.request(), None)
        control._provider = lambda request: types.SimpleNamespace(
            get=lambda _: {"package_name": "vlc"},
            resolve=lambda _: {"resolved_version": "3.0.21", "resolved_architecture": "amd64",
                               "apt_target": "vlc=3.0.21"})
        control._installed = lambda _: {"installed": True, "version": "3.0.21", "architecture": "all"}
        self.assertTrue(control.execute("install", "a" * 32)["ok"])

    def test_live_mode_blocks_before_loading_request(self):
        control = self.make_control()
        control._live_mode = lambda: True
        with self.assertRaises(self.control_module.StoreControlError) as caught:
            control.execute("install", "a" * 32)
        self.assertEqual("live_blocked", caught.exception.state)

    def test_spark_public_package_downloads_verified_artifact_without_url_in_apt_command(self):
        calls = []
        digest = hashlib.sha256(b"verified deb").hexdigest()

        class Downloader:
            def download(self, url, destination, expected_sha256):
                calls.append(("download", url, expected_sha256))
                pathlib.Path(destination).write_bytes(b"verified deb")
                return {"ok": True, "sha256": expected_sha256}

        def runner(command, timeout=300):
            calls.append(tuple(command))
            if command and command[0] == "dpkg-deb":
                return 0, "demo\n1.2.3\namd64\nDepends: libc6\n", ""
            return 0, "", ""

        control = self.make_control(runner)
        self.enable_spark_policy(control)
        control.downloader = Downloader()
        request = self.request()
        request.provider = "spark-public"
        request.app_id = "spark-demo"
        request.expected_version = "1.2.3"
        provider = types.SimpleNamespace(
            get=lambda _app_id: {"package_name": "demo", "install_method": "spark-deb"},
            resolve=lambda _app_id: {
                "package_name": "demo", "resolved_version": "1.2.3",
                "install_method": "spark-deb",
                "download_url": "https://cdn.d.store.deepinos.org.cn/store/tools/demo/demo_1.2.3_amd64.deb",
                "artifact_filename": "demo_1.2.3_amd64.deb",
                "resolved_architecture": "amd64",
                "identity": {"sha256": digest},
            },
        )
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "request.json"
            path.write_text("{}", encoding="utf-8")
            control.artifact_root = pathlib.Path(directory) / "cache"
            self.prepare(control, request, path)
            control._provider = lambda _request: provider
            control._is_protected = lambda _package: False
            control._installed = lambda _package: {
                "installed": True, "version": "1.2.3", "architecture": "amd64",
            }
            result = control.execute("install", "a" * 32)

        self.assertTrue(result["ok"])
        self.assertEqual("spark-public", result["provider"])
        download = next(call for call in calls if call[0] == "download")
        self.assertTrue(download[1].startswith("https://"))
        apt = next(command for command in calls if command and command[0] == "apt-get")
        self.assertTrue(any("demo" in argument for argument in apt))
        self.assertNotIn("http", apt)

    def test_spark_public_rejects_download_result_when_file_hash_is_wrong(self):
        calls = []

        class Downloader:
            def download(self, url, destination, expected_sha256):
                calls.append(("download", url, expected_sha256))
                pathlib.Path(destination).write_bytes(b"tampered deb")
                return {"ok": True, "sha256": expected_sha256}

        def runner(command, timeout=300):
            calls.append(tuple(command))
            if command and command[0] == "dpkg-deb":
                return 0, "demo\n1.2.3\namd64\nDepends: libc6\n", ""
            return 0, "", ""

        control = self.make_control(runner)
        self.enable_spark_policy(control)
        control.downloader = Downloader()
        request = self.request()
        request.provider = "spark-public"
        request.app_id = "spark-demo"
        request.expected_version = "1.2.3"
        provider = types.SimpleNamespace(
            get=lambda _app_id: {"package_name": "demo", "install_method": "spark-deb"},
            resolve=lambda _app_id: {
                "package_name": "demo", "resolved_version": "1.2.3",
                "install_method": "spark-deb",
                "download_url": "https://cdn.d.store.deepinos.org.cn/store/tools/demo/demo_1.2.3_amd64.deb",
                "artifact_filename": "demo_1.2.3_amd64.deb",
                "resolved_architecture": "amd64",
                "identity": {"sha256": "a" * 64},
            },
        )
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "request.json"
            path.write_text("{}", encoding="utf-8")
            control.artifact_root = pathlib.Path(directory) / "cache"
            self.prepare(control, request, path)
            control._provider = lambda _request: provider
            control._is_protected = lambda _package: False
            with self.assertRaises(self.control_module.StoreControlError) as caught:
                control.execute("install", "a" * 32)
        self.assertEqual("integrity_failed", caught.exception.state)
        self.assertFalse(any(command and command[0] == "apt-get" for command in calls))

    def test_spark_public_rejects_resolved_package_identity_change(self):
        calls = []

        class Downloader:
            def download(self, url, destination, expected_sha256):
                calls.append(("download", url, expected_sha256))
                pathlib.Path(destination).write_bytes(b"verified deb")
                return {"ok": True, "sha256": expected_sha256}

        control = self.make_control(lambda command, timeout=300: calls.append(tuple(command)) or (0, "", ""))
        self.enable_spark_policy(control)
        control.downloader = Downloader()
        request = self.request()
        request.provider = "spark-public"
        request.app_id = "spark-demo"
        request.expected_version = "1.2.3"
        provider = types.SimpleNamespace(
            get=lambda _app_id: {"package_name": "demo", "install_method": "spark-deb"},
            resolve=lambda _app_id: {
                "package_name": "other", "resolved_version": "1.2.3",
                "install_method": "spark-deb",
                "download_url": "https://cdn.d.store.deepinos.org.cn/store/tools/demo/demo_1.2.3_amd64.deb",
                "artifact_filename": "demo_1.2.3_amd64.deb",
                "resolved_architecture": "amd64",
                "identity": {"sha256": "a" * 64},
            },
        )
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "request.json"
            path.write_text("{}", encoding="utf-8")
            self.prepare(control, request, path)
            control._provider = lambda _request: provider
            with self.assertRaises(self.control_module.StoreControlError) as caught:
                control.execute("install", "a" * 32)
        self.assertEqual("identity_mismatch", caught.exception.state)
        self.assertFalse(any(call[0] == "download" for call in calls))

    def test_policy_false_blocks_root_install_before_refresh_download_or_apt(self):
        calls = []

        class Downloader:
            def download(self, *_args):
                calls.append(("download",))
                raise AssertionError("policy-disabled install reached downloader")

        provider = types.SimpleNamespace(
            catalog_state="ready", cache_trusted=True,
            refresh_catalog=lambda: calls.append(("refresh",)) or [],
            get=lambda _app_id: {"package_name": "demo", "install_method": "spark-deb"},
            resolve=lambda _app_id: {
                "package_name": "demo", "resolved_version": "1.2.3",
                "resolved_architecture": "amd64", "install_method": "spark-deb",
                "download_url": "https://cdn.d.store.deepinos.org.cn/store/tools/demo/demo_1.2.3_amd64.deb",
                "artifact_filename": "demo_1.2.3_amd64.deb",
                "identity": {"sha256": "a" * 64},
            },
        )
        control = self.make_control(
            lambda command, timeout=300: calls.append(tuple(command)) or (0, "", ""))
        control.downloader = Downloader()
        request = self.request()
        request.provider = "spark-public"
        request.app_id = "spark-demo"
        request.expected_version = "1.2.3"
        with tempfile.TemporaryDirectory() as directory:
            control.catalog_root = pathlib.Path(directory)
            control.catalog_root.mkdir(parents=True, exist_ok=True)
            (control.catalog_root / "spark-public.json").write_text(json.dumps({
                "schema": "ming.store.spark-public.v1",
                "provider": "spark-public",
                "key_fingerprint": "9D9AA859F75024B1A1ECE16E0E41D354A29A440C",
                "installation_enabled": False,
                "installation_disabled_reason": "测试：未启用可信公钥。",
            }), encoding="utf-8")
            path = pathlib.Path(directory) / "request.json"
            path.write_text("{}", encoding="utf-8")
            self.prepare(control, request, path)
            control._provider = lambda _request: provider
            with self.assertRaises(self.control_module.StoreControlError) as caught:
                control.execute("install", "a" * 32)

        self.assertEqual("installation_disabled", caught.exception.state)
        self.assertNotIn(("refresh",), calls)
        self.assertNotIn(("download",), calls)
        self.assertFalse(any(call and call[0] == "apt-get" for call in calls))

    def test_spark_install_requires_online_trusted_ready_refresh(self):
        calls = []

        def resolve(_app_id):
            calls.append(("resolve",))
            return {"package_name": "demo", "resolved_version": "1.2.3"}

        provider = types.SimpleNamespace(
            catalog_state="stale", cache_trusted=False,
            refresh_catalog=lambda: [{"app_id": "spark-demo"}],
            get=lambda _app_id: {"package_name": "demo", "install_method": "spark-deb"},
            resolve=resolve,
        )
        control = self.make_control(
            lambda command, timeout=300: calls.append(tuple(command)) or (0, "", ""))
        self.enable_spark_policy(control)
        request = self.request()
        request.provider = "spark-public"
        request.app_id = "spark-demo"
        request.expected_version = "1.2.3"
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "request.json"
            path.write_text("{}", encoding="utf-8")
            self.prepare(control, request, path)
            control._provider = lambda _request: provider
            with self.assertRaises(self.control_module.StoreControlError) as caught:
                control.execute("install", "a" * 32)

        self.assertEqual("provider_unavailable", caught.exception.state)
        self.assertNotIn(("resolve",), calls)
        self.assertFalse(any(call and call[0] == "apt-get" for call in calls))

    def test_legacy_package_name_and_spark_wine_method_are_blocked_before_download(self):
        calls = []

        class Downloader:
            def download(self, *_args):
                calls.append(("download",))
                raise AssertionError("blocked package reached downloader")

        for package_name, install_method, expected_state in (
                ("spark-store-helper", "spark-deb", "legacy_dependency"),
                ("demo", "spark-wine-deb", "toolbox_required")):
            with self.subTest(package_name=package_name, install_method=install_method):
                calls.clear()
                control = self.make_control(
                    lambda command, timeout=300: calls.append(tuple(command)) or (0, "", ""))
                self.enable_spark_policy(control)
                control.downloader = Downloader()
                request = self.request()
                request.provider = "spark-public"
                request.app_id = "spark-demo"
                request.expected_version = "1.2.3"
                item = {"package_name": package_name, "install_method": install_method}
                resolved = dict(item,
                    resolved_version="1.2.3", resolved_architecture="amd64",
                    download_url="https://cdn.d.store.deepinos.org.cn/store/tools/demo/demo_1.2.3_amd64.deb",
                    artifact_filename="demo_1.2.3_amd64.deb",
                    identity={"sha256": "a" * 64},
                )
                provider = types.SimpleNamespace(
                    catalog_state="ready", cache_trusted=True,
                    refresh_catalog=lambda: [item],
                    get=lambda _app_id: item,
                    resolve=lambda _app_id: resolved,
                )
                with tempfile.TemporaryDirectory() as directory:
                    path = pathlib.Path(directory) / "request.json"
                    path.write_text("{}", encoding="utf-8")
                    self.prepare(control, request, path)
                    control._provider = lambda _request: provider
                    with self.assertRaises(self.control_module.StoreControlError) as caught:
                        control.execute("install", "a" * 32)
                self.assertEqual(expected_state, caught.exception.state)
                self.assertNotIn(("download",), calls)

    def test_legacy_dependency_parser_uses_debian_package_tokens_not_substrings(self):
        control = self.make_control()
        self.assertTrue(control._has_legacy_spark_dependency(
            "libc6 (>= 2.34), aptss:any (>= 1) | helper"))
        self.assertTrue(control._has_legacy_spark_dependency(
            "amber-ce-runtime, bookworm-run"))
        self.assertFalse(control._has_legacy_spark_dependency(
            "libaptss-helper, mapm, spark-storefront"))
        self.assertFalse(control._has_legacy_spark_dependency(
            "Package: demo\nDescription: spark-store is only mentioned in prose\n"
            " This text must not be parsed as a dependency.\n"))

    def test_signed_architecture_must_match_deb_and_installed_readback_exactly(self):
        payload = b"verified deb"
        digest = hashlib.sha256(payload).hexdigest()

        class Downloader:
            def download(self, _url, destination, expected_sha256):
                pathlib.Path(destination).write_bytes(payload)
                return {"ok": True, "sha256": expected_sha256}

        request = self.request()
        request.provider = "spark-public"
        request.app_id = "spark-demo"
        item = {"package_name": "demo", "install_method": "spark-deb"}
        resolved = {
            "package_name": "demo", "resolved_version": "1.2.3",
            "resolved_architecture": "amd64", "install_method": "spark-deb",
            "download_url": "https://cdn.d.store.deepinos.org.cn/store/tools/demo/demo_1.2.3_amd64.deb",
            "artifact_filename": "demo_1.2.3_amd64.deb",
            "identity": {"sha256": digest},
        }

        with tempfile.TemporaryDirectory() as directory:
            calls = []

            def mismatched_deb(command, timeout=300):
                calls.append(tuple(command))
                if command[0] == "dpkg-deb":
                    return 0, "demo\n1.2.3\nall\nDepends: libc6\nPre-Depends:\n", ""
                return 0, "", ""

            control = self.make_control(mismatched_deb)
            control.artifact_root = pathlib.Path(directory) / "artifacts-one"
            control.downloader = Downloader()
            with self.assertRaises(self.control_module.StoreControlError) as caught:
                control._spark_install(request, item, resolved, "install")
            self.assertEqual("identity_mismatch", caught.exception.state)
            self.assertFalse(any(call and call[0] == "apt-get" for call in calls))

            calls.clear()

            def matched_deb(command, timeout=300):
                calls.append(tuple(command))
                if command[0] == "dpkg-deb":
                    return 0, "demo\n1.2.3\namd64\nDepends: libc6\nPre-Depends:\n", ""
                return 0, "", ""

            control = self.make_control(matched_deb)
            control.artifact_root = pathlib.Path(directory) / "artifacts-two"
            control.downloader = Downloader()
            control._installed = lambda _package: {
                "installed": True, "version": "1.2.3", "architecture": "all",
            }
            with self.assertRaises(self.control_module.StoreControlError) as caught:
                control._spark_install(request, item, resolved, "install")
            self.assertEqual("readback_failed", caught.exception.state)

    def test_pre_depends_on_retired_runtime_is_rejected_before_apt(self):
        payload = b"verified deb"
        digest = hashlib.sha256(payload).hexdigest()
        calls = []

        class Downloader:
            def download(self, _url, destination, expected_sha256):
                pathlib.Path(destination).write_bytes(payload)
                return {"ok": True, "sha256": expected_sha256}

        def runner(command, timeout=300):
            calls.append(tuple(command))
            if command[0] == "dpkg-deb":
                return 0, "demo\n1.2.3\namd64\nDepends: libc6\nPre-Depends: trixie-run:any (>= 1)\n", ""
            return 0, "", ""

        with tempfile.TemporaryDirectory() as directory:
            control = self.make_control(runner)
            control.artifact_root = pathlib.Path(directory) / "artifacts"
            control.downloader = Downloader()
            request = self.request()
            request.provider = "spark-public"
            item = {"package_name": "demo", "install_method": "spark-deb"}
            resolved = {
                "package_name": "demo", "resolved_version": "1.2.3",
                "resolved_architecture": "amd64", "install_method": "spark-deb",
                "download_url": "https://cdn.d.store.deepinos.org.cn/store/tools/demo/demo_1.2.3_amd64.deb",
                "artifact_filename": "demo_1.2.3_amd64.deb",
                "identity": {"sha256": digest},
            }
            with self.assertRaises(self.control_module.StoreControlError) as caught:
                control._spark_install(request, item, resolved, "install")
        self.assertEqual("legacy_dependency", caught.exception.state)
        self.assertFalse(any(call and call[0] == "apt-get" for call in calls))


if __name__ == "__main__":
    unittest.main()
