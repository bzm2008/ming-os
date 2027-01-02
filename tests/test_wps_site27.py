"""Only local data and synthetic controls. No browser, network or request file."""
import importlib.util
import json
from pathlib import Path
import sys
import unittest
from unittest import mock
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
QA = ROOT / "tools/qa/wps27"
FLOW = (ROOT / ".github/workflows/ming-27-wps-site.yml").read_text()


def load(name):
    spec = importlib.util.spec_from_file_location("wps27_" + name, QA / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


with mock.patch.object(sys, "path", [str(ROOT / "assets")] + sys.path):
    site = load("site")
    report = load("report")


class Website(unittest.TestCase):
    def setUp(self):
        item = site.Control
        self.head = item("text", "64位 Deb格式", 33, ())
        self.version = item("text", "版本12.1.2.30327  2026.12.15", 33, ())
        self.deb = item("link", "For X64", 33, (20, 30, 40, 80))
        self.rpm = item("link", "For X64", 99, (5, 2, 35, 40))
        self.controls = [self.rpm, item("text", "64位 Rpm格式", 99, ()),
                         self.head, self.version, self.deb]

    def test_unchanged_download_banner_never_counts_as_a_package_choice(self):
        with mock.patch.object(site, "mark") as mark:
            banner = [site.Control("link", "立即下载", 1, ()), site.Control("text", site.VERSION, 1, ())]
            self.assertIsNone(site.choose(banner, "deb"))
            mark.assert_called_once_with("banner_still_visible")
        self.assertIn("banner_still_visible", report.EVENTS)
        self.assertIn("document_busy", report.EVENTS)

    def test_reviewed_card_not_first_link(self):
        self.assertIs(site.choose(self.controls, "deb"), self.deb)
        self.assertIs(site.choose(list(reversed(self.controls)), "deb"), self.deb)
        self.version.label = "版本12.1.2.30328"
        self.assertIsNone(site.choose(self.controls, "deb"))

    def test_missing_group_or_wrong_version(self):
        self.version.group = 99
        self.assertIsNone(site.choose(self.controls, "deb"))
        self.version.group = 33
        self.version.label = "版本12.1.2.303270"
        self.assertIsNone(site.choose(self.controls, "deb"))
        self.assertIsNone(site.choose([self.rpm], "deb"))

    def test_prompt_or_ambiguous_link_blocks_click(self):
        for extra in (self.deb, site.Control("text", "阅读并同意协议", 88, ()),
                      site.Control("prompt", "OK", 0, ()), site.Control("text", "Accept", 0, ())):
            with self.assertRaises(site.Stop):
                site.choose(self.controls + [extra], "deb")

    def test_banner_needs_version_and_visible_link(self):
        banner = site.Control("link", "立即下载", 0, ())
        version = site.Control("text", "12.1.2.30327", 0, ())
        self.assertIsNone(site.choose([banner], "banner"))
        self.assertIs(site.choose([banner, version], "banner"), banner)
        banner.kind = "text"
        self.assertIsNone(site.choose([banner, version], "banner"))

    def test_scope(self):
        site_url = "https://linux.wps.cn/"
        self.assertTrue(site.page_allowed(site_url, site_url))
        for other in ("http://linux.wps.cn/", "https://www.wps.cn/login",
                      "https://linux.wps.cn@invalid.example/", "https://linux.wps.cn.evil/",
                      "https://linux.wps.cn:123/", "http://127.0.0.1:8080/"):
            self.assertFalse(site.page_allowed(other, site_url))
        self.assertFalse(site.page_allowed("https://evil.example/", "https://evil.example/"))
        self.assertTrue(site.page_allowed("http://127.0.0.1:8080/", "http://127.0.0.1:8080/"))

    def test_proxy_policy_and_destination_match_project(self):
        policy = json.loads((QA / "policies.json").read_text())["policies"]
        self.assertTrue(policy["Proxy"]["Locked"])
        self.assertEqual(policy["Proxy"]["SSLProxy"], "127.0.0.1:%s" % site.gate.PORT)
        urls = policy["WebsiteFilter"]["Exceptions"]
        self.assertEqual({urlsplit(url).hostname for url in urls if url.startswith("https://")},
                         site.gate.ALLOWED)
        self.assertEqual({url for url in urls if site.wps._CDN in url},
                         {"https://" + site.wps._CDN + site.wps._PATH + suffix for suffix in ("", "?*")})
        for host in site.gate.ALLOWED:
            self.assertEqual(site.gate.destination(b"CONNECT " + host.encode() + b":443 HTTP/1.1"), host)

    def test_non_https_arbitrary_hosts_and_addresses_denied(self):
        for line in (b"POST / HTTP/1.1", b"CONNECT localhost:443 HTTP/1.1",
                     b"CONNECT linux.wps.cn@evil:443 HTTP/1.1", b"CONNECT linux.wps.cn:80 HTTP/1.1",
                     b"CONNECT 127.0.0.1:443 HTTP/1.1", b"CONNECT linux.wps.cn:443 HTTP/1.1 X"):
            self.assertIsNone(site.gate.destination(line))
        with mock.patch.object(site.gate.socket, "getaddrinfo",
                               return_value=[(0, 0, 0, "", ("10.1.2.3", 443))]), \
                mock.patch.object(site.gate.socket, "socket") as sock, self.assertRaises(ConnectionError):
            site.gate.upstream("linux.wps.cn")
        sock.assert_not_called()

    def test_no_sandbox_exemption_or_extra_inputs(self):
        docker = (QA / "Dockerfile").read_text()
        self.assertIn("FROM debian:13@sha256:", docker)
        self.assertIn("USER 1000:1000", docker)
        self.assertIn("--network none", FLOW)
        self.assertIn("--security-opt=no-new-privileges", FLOW)
        self.assertIn("--cap-drop=ALL", FLOW)
        self.assertIn("persist-credentials: false", FLOW)
        self.assertIn("branches: [codex/ming-os-27-release]", FLOW)
        self.assertIn("paths: ['tools/qa/wps27/site-request']", FLOW)
        self.assertLess(FLOW.index("probe offline 100s"), FLOW.index("probe official 395s"))
        self.assertIn("wps-report/*.json", FLOW)
        for key in ("workflow_dispatch", "pull_request", "secrets.", "unconfined", "--privileged",
                    "MOZ_DISABLE_CONTENT_SANDBOX", "--no-sandbox", "geckodriver", "marionette"):
            self.assertNotIn(key, docker + FLOW + (QA / "site.py").read_text())


class SafeReport(unittest.TestCase):
    def success(self, official):
        return dict(site.REPORT, stage="complete", passed=True, browser_found=True,
                    document_found=True, control_found=True, page_checked=True,
                    sandbox_observed=True, download_clicked=True, website=official,
                    deb_clicked=official, private_save=True, cleaned=True, verified=official,
                    **(report.PINS if official else {}))

    def test_offline_not_official(self):
        offline = self.success(False)
        self.assertNotIn("sha256", report.clean(offline, False))
        with self.assertRaises(ValueError):
            report.clean(offline, True)

    def test_fixed_pins_and_no_raw_browser_details(self):
        value = self.success(True)
        value.update(path="/private/local", debug="https://invalid.example/?secret", cookies="abc")
        clean = report.clean(value, True)
        self.assertEqual(clean["sha256"], site.wps.SHA256)
        self.assertEqual(clean["bytes"], site.wps.SIZE)
        self.assertFalse(set(clean) & {"path", "debug", "cookies"})
        for field, wrong in (("sha256", "f"*64), ("installed", True), ("sandbox_observed", False),
                             ("control_found", 1), ("stage", "secret")):
            with self.assertRaises(ValueError):
                report.clean(dict(value, **{field: wrong}), True)

    def test_failure_reason_must_be_reviewed(self):
        data = dict(site.REPORT, stage="deb", reason="consent_or_prompt")
        self.assertEqual(report.clean(data, True)["reason"], "consent_or_prompt")
        with self.assertRaises(ValueError):
            report.clean(dict(data, reason="unreviewed error detail"), True)


class OfflineDiagnostics(unittest.TestCase):
    def test_outer_kill_keeps_only_enum_progress(self):
        import io
        data = (b"WPS27@container\nWPS27@private_home\nWPS27@profile_private\n"
                b"WPS27@fixture_page\nWPS27@fixture_page\nWPS27@unreviewed-secret\n"
                b"unreviewed-secret\nWPS27@container_timeout\n")
        result = report.collect(io.BytesIO(data), False)
        self.assertEqual(result["events"], ["container", "private_home", "profile_private",
                                            "fixture_page", "container_timeout"])
        self.assertEqual(result["reason"], "container_timeout")
        self.assertFalse(result["passed"])
        self.assertNotIn("unreviewed", json.dumps(result))

    def test_session_kill_cannot_convert_partial_success(self):
        import io
        complete = b"WPS27 " + json.dumps(SafeReport().success(False)).encode() + b"\n"
        for suffix in (b"", b"WPS27@session_timeout\nWPS27@container_error\n",
                       b"WPS27@session_exit\nWPS27@container_timeout\n",
                       complete + b"WPS27@session_exit\nWPS27@container_ok\n"):
            self.assertFalse(report.collect(io.BytesIO(complete + suffix), False)["passed"])
        ok = complete + b"WPS27@session_exit\nWPS27@container_ok\n"
        self.assertTrue(report.collect(io.BytesIO(ok), False)["passed"])
        self.assertFalse(report.collect(io.BytesIO(ok), True)["passed"])

    def test_single_idle_connection_cannot_block_fixture(self):
        self.assertTrue(site.ThreadingHTTPServer.daemon_threads)
        self.assertLessEqual(site.LocalPage.timeout, 5)

    def test_bootstrap_and_event_allowlist(self):
        import re
        launch = (QA / "launch.sh").read_text()
        self.assertIn('stat -c', launch)
        self.assertIn('mkdir -m700 "$XDG_RUNTIME_DIR"', launch)
        self.assertIn('timeout -k 3s', launch)
        self.assertIn('--init', FLOW)
        tokens = re.findall(r"WPS27@([a-z_]+)", launch + FLOW)
        tokens += re.findall(r'mark\("([a-z_]+)"', (QA / "site.py").read_text())
        self.assertFalse(set(tokens) - report.EVENTS)


class VisibleTarget(unittest.TestCase):
    def test_window_coordinates_need_real_origin(self):
        box = (10, 43, 142, 21)
        screen = (1680, 1050)
        client = (405, 180, 900, 650)
        self.assertIsNone(site.visible_point(box, client, screen, False))
        self.assertEqual(site.visible_point(box, client, screen, True), (486, 233))
        self.assertEqual(site.visible_point((415, 223, 142, 21), client, screen, False),
                         (486, 233))

    def test_invalid_or_clipped_geometry_never_yields_a_point(self):
        for box in ((0, 0, 0, 0), (500, 300, 16, 0), (-2147483648, 2, 20, 10),
                    (110, 115, 20, 60), (360, 240, 50, 25), (135, 390, 60, 16)):
            self.assertIsNone(site.visible_point(box, (120, 120, 270, 300), (500, 400), False))

    def test_hit_requires_link_or_descendant(self):
        doc, target, child = mock.Mock(), mock.Mock(), mock.Mock()
        doc.get_component_iface().get_accessible_at_point.return_value = child
        child.get_parent.return_value = target
        self.assertTrue(site.hit_link(doc, target, (41, 152), 0))
        child.get_parent.return_value = doc
        child.get_component_iface().get_accessible_at_point.return_value = None
        self.assertFalse(site.hit_link(doc, target, (41, 152), 0))

    def test_pointer_over_popup_or_moved_is_rejected(self):
        connection = mock.Mock()
        root = connection.screen().root
        root.id = 1
        target = mock.Mock(id=2)
        for node in (root, target):
            node.query_pointer.return_value.root_x = 210
            node.query_pointer.return_value.root_y = 130
        root.query_pointer.return_value.child = target
        self.assertTrue(site.pointer_owned(connection, 2, (210, 130)))
        self.assertFalse(site.pointer_owned(connection, 2, (211, 130)))
        root.query_pointer.return_value.child = 0
        self.assertFalse(site.pointer_owned(connection, 2, (210, 130)))


class NativeWebsiteLabels(unittest.TestCase):
    def test_anonymous_container_without_optional_role_is_skipped(self):
        from types import SimpleNamespace
        role = SimpleNamespace(TEXT=2, PARAGRAPH=3, HEADING=5)
        node = mock.Mock()
        node.get_name.return_value = ""
        self.assertEqual(site.native_label(node, 1, role), "")
        node.get_text_iface.assert_not_called()
        iface = node.get_text_iface.return_value
        iface.get_character_count.return_value = len(site.VERSION)
        with mock.patch.object(site, "Atspi", create=True) as api:
            api.Text.get_text.return_value = site.VERSION
            self.assertEqual(site.native_label(node, role.PARAGRAPH, role), site.VERSION)
            api.Text.get_text.assert_called_once_with(iface, 0, len(site.VERSION))
        iface.get_text.assert_not_called()

    def test_accessible_get_text_collision_uses_bounded_interface(self):
        from types import SimpleNamespace

        class Accessible:
            def get_text(self):
                return self

            def get_character_count(self):
                return 800

        iface = Accessible()
        with self.assertRaises(TypeError):
            iface.get_text(0, 160)
        node = SimpleNamespace(get_name=lambda: "", get_text_iface=lambda: iface)
        with mock.patch.object(site, "Atspi", create=True) as api, mock.patch.object(site, "mark") as mark:
            api.Text.get_text.return_value = "64位 Deb格式"
            self.assertEqual(site.native_label(node, 1, SimpleNamespace(HEADING=1)), "64位 Deb格式")
            api.Text.get_text.assert_called_once_with(iface, 0, 160)
        self.assertEqual([call.args[0] for call in mark.call_args_list][-3:],
                         ["label_iface", "label_range", "label_read"])

    def test_empty_or_missing_text_iface_does_not_poison_siblings(self):
        from types import SimpleNamespace
        node = mock.Mock()
        role = SimpleNamespace(STATIC_TEXT=9)
        node.get_name.return_value = None
        node.get_text_iface.return_value = None
        self.assertEqual(site.native_label(node, 9, role), "")
        text = mock.Mock()
        node.get_text_iface.return_value = text
        text.get_character_count.return_value = 0
        self.assertEqual(site.native_label(node, 9, role), "")
        text.get_text.assert_not_called()
        node.get_name.return_value = "立即下载"
        self.assertEqual(site.native_label(node, 9, role), "立即下载")

    def test_no_exception_or_page_content_in_diagnostic(self):
        node = mock.Mock()
        node.get_name.side_effect = AttributeError("sensitive query")
        with mock.patch.object(site, "mark") as mark:
            try:
                site.native_label(node, 1, None)
            except AttributeError as error:
                site.classify_error(error)
        tokens = [c.args[0] for c in mark.call_args_list]
        self.assertEqual(tokens, ["reading_name", "missing_attribute", "in_label"])
        self.assertTrue(set(tokens) <= report.EVENTS)
