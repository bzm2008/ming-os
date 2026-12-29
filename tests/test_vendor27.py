"""No installed apps, credentials, network access or privileges required."""
import hashlib
import importlib.util
import io
import json
import pathlib
import tempfile
import types
import unittest
import urllib.request
from unittest import mock


ROOT = pathlib.Path(__file__).resolve().parents[1]
CATALOG = ROOT / "assets/ming-store-catalog"
IDS = {
    "wechat": ("wechat", "4.1.13.29", "wechat.desktop", "dldir1v6.qq.com"),
    "qq": ("linuxqq", "3.2.36-55723", "qq.desktop", "qqdl.gtimg.cn"),
    "tencent-meeting": ("wemeet", "3.26.10.401", "wemeetapp.desktop", "updatecdn.meeting.qq.com"),
}
ADDITIONAL_IDS = {
    "xmind": ("xmind-vana", "27.2.4042-202612282018", "xmind.desktop", "dl3.xmind.app"),
    "utools": ("utools", "8.1.1", "utools.desktop", "open.u-tools.cn"),
}


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, ROOT / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


control = load("vendor27_control", "assets/ming-store-control.py")
probe = load("vendor27_probe", "tools/qa/vendor27/probe.py")
core = control._load_core()


def response(url, data):
    stream = io.BytesIO(data)
    stream.getcode = lambda: 200
    stream.geturl = lambda: url
    stream.headers = {"Content-Length": str(len(data))}
    return stream


class Vendor27Tests(unittest.TestCase):
    def test_exact_paths_bind_program_version_architecture_and_desktop(self):
        provider = core.VendorOfficialProvider(CATALOG)
        for app, (package, version, desktop, host) in IDS.items():
            with self.subTest(app=app):
                item = provider.resolve(app)
                self.assertEqual((package, item["download_url"]), probe.SOURCES[app])
                self.assertEqual(package, item["package_name"])
                self.assertEqual(version, item["resolved_version"])
                self.assertEqual("amd64", item["resolved_architecture"])
                self.assertEqual([desktop], item["desktop_ids"])
                self.assertEqual("catalog", item["installation_mode"])
                self.assertNotIn("requires_user_artifact", item)
                self.assertRegex(item["sha256"], r"^[0-9a-f]{64}$")
                url = item["download_url"]
                self.assertTrue(url.startswith("https://" + host + "/"))
                self.assertNotIn("?", url)
                self.assertEqual(url.rsplit("/", 1)[1], item["artifact_filename"])
                for change in ({"download_url": url + "?new=1"},
                               {"download_url": url.replace(host, host + ".example")},
                               {"download_url": url.replace(".deb", ".arm64.deb")},
                               {"version": "1.0"}, {"package_name": "fake"},
                               {"architectures": ["arm64"]}, {"identity": {"sha256": None}},
                               {"download_size": 0}, {"enabled": False}):
                    with mock.patch.object(provider, "get", return_value=dict(item, **change)):
                        with self.assertRaises(core.ProviderUnavailable):
                            provider.resolve(app)

    def test_qq_public_ticket_scoped_to_the_reviewed_deb_and_resume(self):
        base = probe.SOURCES["qq"][1]
        client = mock.Mock()

        def serve(req, timeout):
            if req.get_method() == "POST":
                self.assertTrue(req.full_url.startswith("https://im.qq.com/"))
                self.assertEqual({"url": base}, json.loads(req.data))
                self.assertIsNone(req.get_header("Range"))
                return response(req.full_url, json.dumps({
                    "retcode": 0, "data": {"url": base + "?temporary=1"}}).encode())
            self.assertEqual(base + "?temporary=1", req.full_url)
            self.assertEqual("bytes=32-", req.get_header("Range"))
            self.assertIsNone(req.get_header("Cookie"))
            return response(req.full_url, b"fixture")

        client.open.side_effect = serve
        with mock.patch.object(urllib.request, "build_opener", return_value=client):
            opener = core.vendor_opener("qq")
        with self.assertRaises(core.DownloadRejected):
            opener(urllib.request.Request(base + "?other=1"), timeout=20)
        client.open.assert_not_called()
        req = urllib.request.Request(base, headers={"Range": "bytes=32-", "Cookie": "fixture"})
        with opener(req, timeout=20) as result:
            self.assertEqual(b"fixture", result.read())
        self.assertEqual(2, client.open.call_count)
        self.assertEqual(base, req.full_url)

    def test_qq_official_denial_or_bad_link_never_falls_back(self):
        base = probe.SOURCES["qq"][1]
        for blob in [b"invalid", b'{"retcode":1}', b"x" * 16385, b'{"retcode":false}'] + [
                json.dumps({"retcode": 0, "data": {"url": bad}}).encode() for bad in
                [base, base + "/other?test", base + "?fragment#x", base.replace("https:", "http:") + "?test",
                 base.replace(".cn/", ".cn.example/") + "?test", base + "?x\ny"]]:
            with self.subTest(blob_size=len(blob)):
                client = mock.Mock()
                client.open.side_effect = lambda req, timeout: response(req.full_url, blob)
                with mock.patch.object(urllib.request, "build_opener", return_value=client):
                    opener = core.vendor_opener("qq")
                with self.assertRaises(core.StoreError):
                    opener(urllib.request.Request(base), timeout=10)
                client.open.assert_called_once()
        with self.assertRaises(core.DownloadRejected):
            core._NoVendorRedirect().redirect_request(None, None, 302, "", {}, base)

    def exercise(self, app, failure=None):
        payload = b"!<arch>\nfixture"
        request = types.SimpleNamespace(uid=1000, provider="vendor-official", app_id=app, request_id="a" * 32)
        package, version, _, _ = (dict(IDS, **ADDITIONAL_IDS))[app]
        calls = []

        def runner(command, timeout):
            calls.append(command)
            if command[0] == "dpkg":
                return 0, ("arm64" if failure == "host" else "amd64") + "\n", ""
            if command[0] == "dpkg-deb":
                arch = "arm64" if failure == "arch" else "amd64"
                name = "wrong" if failure == "package" else package
                ver = "0" if failure == "version" else version
                return 0, f"Package: {name}\nVersion: {ver}\nArchitecture: {arch}\nDepends: libgtk-3-0\n", ""
            if command[0] == "apt-get":
                self.assertIn("--no-remove", command)
                self.assertEqual("install", command[-2])
                self.assertEqual(payload, pathlib.Path(command[-1]).read_bytes())
                if failure == "apt":
                    return 100, "", "E: Unmet dependencies"
                return 0, "", ""
            if command[0] == "dpkg-query":
                self.assertEqual(package, command[-1])
                return 0, "ii \t%s\tamd64" % ("0" if failure == "readback" else version), ""
            self.fail(command)

        with tempfile.TemporaryDirectory() as temp:
            ctl = control.StoreControl(catalog_root=CATALOG, runner=runner,
                                       artifact_root=pathlib.Path(temp) / "cache")
            ctl._journal = mock.Mock()
            provider = ctl._provider(request)
            # The two held packages stay unavailable in production. This
            # synthetic test exercises only the verified download pipeline.
            raw = provider.get(app)
            with mock.patch.object(provider, "get", return_value=dict(raw, enabled=True)):
                item = provider.resolve(app)
            item["sha256"] = hashlib.sha256(payload).hexdigest()
            item["download_size"] = len(payload)
            data = payload if failure != "content" else b"modified"
            url = core.VENDOR_EXACT_REDIRECTS.get(app)
            get = mock.Mock(return_value=response(url + "?temporary=1" if url else item["download_url"], data))
            with mock.patch.object(ctl.core, "vendor_opener", return_value=get):
                if failure:
                    with self.assertRaises(control.StoreControlError) as caught:
                        ctl._official_install(request, item, item, "install")
                    if failure in {"content", "host", "package", "version", "arch"}:
                        self.assertFalse(any(cmd[0] == "apt-get" for cmd in calls))
                    if failure == "host":
                        get.assert_not_called()
                    if failure == "content":
                        self.assertFalse(any(cmd[0] == "dpkg-deb" for cmd in calls))
                    self.assertFalse(list(ctl.artifact_root.rglob("*.deb")))
                    return caught.exception.state
                state = ctl._official_install(request, item, item, "install")
                self.assertEqual({"installed": True, "version": version, "architecture": "amd64"}, state)
                self.assertEqual(["dpkg", "dpkg-deb", "apt-get", "dpkg-query"], [cmd[0] for cmd in calls])
                self.assertEqual(item["download_url"], get.call_args.args[0].full_url)
                self.assertFalse(list(ctl.artifact_root.rglob("*.deb")))

    def test_additional_pins_and_store_transactions(self):
        provider = core.VendorOfficialProvider(CATALOG)
        for app, (package, version, desktop, host) in ADDITIONAL_IDS.items():
            raw = provider.get(app)
            self.assertFalse(raw["enabled"])
            with self.assertRaisesRegex(core.ProviderUnavailable, "暂停"):
                provider.resolve(app)
            with mock.patch.object(provider, "get", return_value=dict(raw, enabled=True)):
                item = provider.resolve(app)
            self.assertEqual((package, version, [desktop], "amd64"),
                             (item["package_name"], item["resolved_version"], item["desktop_ids"],
                              item["resolved_architecture"]))
            self.assertTrue(item["download_url"].startswith("https://" + host + "/"))
            self.assertRegex(item["sha256"], r"^[0-9a-f]{64}$")
            for change in ({"download_url": item["download_url"] + "?unexpected=1"},
                           {"version": "other"}, {"package_name": "other"},
                           {"identity": {"sha256": None}}, {"architectures": ["arm64"]}):
                with mock.patch.object(provider, "get", return_value=dict(item, **change)):
                    with self.assertRaises(core.ProviderUnavailable):
                        provider.resolve(app)
            self.exercise(app)
            for fault, state in {"content": "integrity_failed", "package": "identity_mismatch",
                                 "arch": "identity_mismatch", "version": "identity_mismatch"}.items():
                self.assertEqual(state, self.exercise(app, fault))

    def test_utools_public_download_redirect_is_exact_with_range_only(self):
        base = core.VENDOR_AMD64_DEBS["utools"][2]
        target = core.VENDOR_EXACT_REDIRECTS["utools"]
        handler = core._ExactVendorRedirect(base, target)
        request = urllib.request.Request(base, headers={"Range": "bytes=21-", "Cookie": "fixture"})
        redirected = handler.redirect_request(request, None, 302, "", {}, target + "?temporary=1")
        self.assertEqual(target + "?temporary=1", redirected.full_url)
        self.assertEqual("bytes=21-", redirected.get_header("Range"))
        self.assertIsNone(redirected.get_header("Cookie"))
        for bad in (target.replace("https:", "http:"), target.replace(".cn/", ".cn.invalid/"),
                    target + "?x#fragment", target + "/other", target + "?x\ny"):
            with self.assertRaises(core.DownloadRejected):
                handler.redirect_request(request, None, 302, "", {}, bad)
        with self.assertRaises(core.DownloadRejected):
            handler.redirect_request(redirected, None, 302, "", {}, target + "?second=1")
        client = mock.Mock()
        client.open.return_value = response(target + "?temporary=1", b"fixture")
        with mock.patch.object(urllib.request, "build_opener", return_value=client):
            opener = core.vendor_opener("utools")
            self.assertEqual(b"fixture", opener(request, timeout=10).read())
            client.open.return_value = response(target + "/other", b"fixture")
            with self.assertRaises(core.DownloadRejected):
                opener(request, timeout=10)

    def test_three_installs_and_negative_paths(self):
        for app in IDS:
            with self.subTest(app=app):
                self.exercise(app)
            for fault, expected in {"content": "integrity_failed", "host": "unsupported_architecture",
                                    "package": "identity_mismatch", "arch": "identity_mismatch",
                                    "version": "identity_mismatch", "readback": "readback_failed",
                                    "apt": "dependency_failed"}.items():
                with self.subTest(app=app, fault=fault):
                    self.assertEqual(expected, self.exercise(app, fault))

    def test_probe_fails_closed_on_stale_or_incorrect_catalog(self):
        provider = core.VendorOfficialProvider(CATALOG)
        for app in IDS:
            item = provider.resolve(app)
            report = dict(url=item["download_url"], download_size=item["download_size"],
                          fields={"Version": item["version"], "Package": item["package_name"],
                                  "Architecture": "amd64"},
                          sha256=item["sha256"], desktop_ids=item["desktop_ids"])
            self.assertTrue(probe.matches(item, report))
            for changed in ({"sha256": "0" * 64}, {"url": "https://example.com"},
                            {"desktop_ids": ["hidden.desktop"]}, {"download_size": 1},
                            {"fields": dict(report["fields"], Architecture="arm64")}):
                self.assertFalse(probe.matches(item, dict(report, **changed)))


session = load("vendor27_session", "tools/qa/vendor27/check_session.py")


class SessionEvidenceTests(unittest.TestCase):
    def test_other_app_window_or_hidden_tray_does_not_count(self):
        def run(*command, **_kwargs):
            outputs = {"xprop": "_NET_CLIENT_LIST(WINDOW): window id # 0x1a",
                       "getwindowpid": "123", "search": "26",
                       "getwindowgeometry": "WIDTH=350\nHEIGHT=400"}
            return outputs[command[0] if command[0] == "xprop" else command[1]]

        with mock.patch.object(session, "vendor_processes", return_value={123: "/opt/QQ/qq"}), \
                mock.patch.object(session, "run", side_effect=run):
            self.assertEqual([350, 400], session.visible_window("qq", {"/opt/QQ/qq"})[2])
            with self.assertRaisesRegex(RuntimeError, "no_visible_package_window"):
                session.visible_window("qq", {"/usr/bin/other"})
            with mock.patch.object(session, "run",
                                   side_effect=lambda *a, **kw: "" if a[1] == "search" else run(*a, **kw)):
                with self.assertRaisesRegex(RuntimeError, "no_visible_package_window"):
                    session.visible_window("qq", {"/opt/QQ/qq"})

    def test_rejects_stale_store_receipt_wrong_version_or_process_left_in_tray(self):
        item = core.VendorOfficialProvider(CATALOG).resolve("qq")
        installed = dict(installed=True, version=item["version"], architecture="amd64")
        previous = [{"store_events": 1}]
        receipt = dict(action="install", ok=True, state="succeeded", installed_state=installed)
        with mock.patch.object(session, "package_state", return_value=installed), \
                mock.patch.object(pathlib.Path, "is_file", return_value=True), \
                mock.patch.object(session, "run", return_value="/usr/share/applications/qq.desktop"), \
                mock.patch.object(session, "journal", return_value=[receipt]) as receipts:
            with self.assertRaisesRegex(RuntimeError, "no_new_store_transaction"):
                session.readback("qq", "installed", item, previous)
            receipts.return_value = [receipt, receipt]
            self.assertEqual("install", session.readback("qq", "installed", item, previous)["store_action"])
            with mock.patch.object(session, "vendor_processes", return_value={123: "/opt/QQ/qq"}):
                with self.assertRaisesRegex(RuntimeError, "application_still_running"):
                    session.readback("qq", "closed", item, previous)
            with self.assertRaisesRegex(RuntimeError, "dpkg_identity_mismatch"):
                session.readback("qq", "installed", dict(item, version="0"), previous)


class IsolatedDriverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        if os.name != "posix":
            raise unittest.SkipTest("Debian disposable session helpers require POSIX")
        cls.driver = load("vendor27_driver", "tools/qa/vendor27/fixture_user.py")
        cls.disposable = load("vendor27_container", "tools/qa/vendor27/run_disposable.py")

    def test_unsafe_host_or_existing_ming_system_cannot_enter_fixture(self):
        with mock.patch.object(self.disposable.os, "geteuid", return_value=1000):
            with self.assertRaisesRegex(RuntimeError, "fresh_debian13_amd64_docker_required"):
                self.disposable.prepare()
        with mock.patch.object(self.disposable.os, "geteuid", return_value=0), \
                mock.patch.object(pathlib.Path, "exists", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "fresh_debian13_amd64_docker_required"):
                self.disposable.prepare()

    def test_desktop_fixture_uses_the_entry_without_adding_flags_and_rejects_tray_only_exit(self):
        desktop = pathlib.Path("/usr/share/applications/qq.desktop")
        result = {}
        window = ("101", "0x1a", [480, 300])
        with mock.patch.dict(self.driver.CHECK, {"vendor_processes": lambda _app: {}}), \
                mock.patch.object(self.driver.subprocess, "run") as launch, \
                mock.patch.object(self.driver, "window", return_value=window), \
                mock.patch.object(self.driver, "RUN", return_value="101") as send, \
                mock.patch.object(self.driver, "wait_for", side_effect=[window, None]), \
                mock.patch.object(self.driver.time, "monotonic", side_effect=range(12)), \
                mock.patch.object(self.driver.time, "sleep"), \
                mock.patch.object(self.driver, "terminate_leftovers") as kill:
            with self.assertRaisesRegex(RuntimeError, "application_still_running"):
                self.driver.launch_once("qq", desktop, {"/opt/QQ/qq"}, result, None)
        self.assertEqual(["gio", "launch", str(desktop)], launch.call_args.args[0])
        self.assertEqual(("wmctrl", "-i", "-c", "0x1a"), send.call_args.args)
        kill.assert_not_called()
        self.assertFalse(result["normal_exit"])
        self.assertFalse(result["processes_gone"])

    def test_diagnostics_never_include_program_log_or_query(self):
        with tempfile.TemporaryFile() as log:
            log.write(b"login?token=example\nlibQtFoo.so.5: cannot open shared object file\n")
            log.flush()
            signals = self.driver.classify(log)
        self.assertEqual({"missing_libraries": ["libQtFoo.so.5"], "signals": []}, signals)

    def test_renderer_check_requires_all_observed_renderers_to_be_restricted(self):
        def args(path):
            return {1: b"qq\0", 2: b"qq\0--type=renderer\0",
                    3: b"qq\0--type=renderer\0--no-sandbox\0",
                    4: b"/opt/QQ/qq --type=renderer --lang=zh-CN\0",
                    5: b"/opt/QQ/qq --type=renderer --no-sandbox\0",
                    6: b"/opt/QQ/qq --type=renderer-test\0"}[int(path.parent.name)]

        status = "Name:\tqq\nNoNewPrivs:\t1\nSeccomp:\t2\n"
        with mock.patch.object(pathlib.Path, "read_bytes", autospec=True, side_effect=args), \
                mock.patch.object(pathlib.Path, "read_text", return_value=status) as fields:
            self.assertFalse(self.driver.renderer_status([1])["renderer_restricted"])
            self.assertEqual({"renderer_count": 1, "renderer_restricted": True}, self.driver.renderer_status([1, 2]))
            self.assertFalse(self.driver.renderer_status([2, 3])["renderer_restricted"])
            probe = self.driver.renderer_status([4, 6], details=True)
            self.assertTrue(probe["renderer_restricted"])
            self.assertEqual(1, probe["renderer_count"])
            self.assertEqual(1, probe["process_diagnostics"]["flattened"])
            self.assertFalse(self.driver.renderer_status([4, 5])["renderer_restricted"])
            fields.return_value = status.replace("Seccomp:\t2", "Seccomp:\t0")
            self.assertFalse(self.driver.renderer_status([2])["renderer_restricted"])
