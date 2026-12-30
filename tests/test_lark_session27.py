"""Pure local guards. No downloads, account access, QEMU or package commands."""
import ast
import copy
import json
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "tools/qa/lark27"
sys.path.insert(0, str(HERE))
import lark_host as host
import lark_scope as cases
from lark_host import guest, relay

IMAGE = "52569625289 " + "a"*40 + " " + "d"*64 + " 1873037312"


def plan(app="feishu"):
    pin = host.vm_scope.PINS[app]
    selector, url, size, _ = host.sources.STATIC[app]
    new = {"version": pin["version"], "size": size, "sha256": pin["sha256"],
           "payload": {"desktop": {"sha256": pin["desktop_sha256"]}}}
    return dict(app=app, package=pin["package"], desktop=pin["desktop"], selector=selector,
                url=url, mode="fresh", new=new, old=new)


def counts(app):
    result = {name: {} for name in cases.HOSTS[app]}
    for name in cases.HOSTS[app][:2]:
        result[name] = dict(started=1, hello=1, origin=1, connected=1, sent=1, received=1)
    result[cases.HOSTS[app][1]].update(mib=1, bulk=1)
    return result


class StoreSafety(unittest.TestCase):
    def test_schema_and_no_request_side_effect(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "test.json"
            valid = dict(apps=list(cases.TITLES), image=IMAGE, attempt=1)
            path.write_text(json.dumps(valid))
            self.assertEqual(cases.request(path), valid)
            for change in (dict(apps=[]), dict(apps=["feishu"]*2), dict(apps=["workbuddy"]),
                           dict(attempt=True), dict(attempt=0), dict(secret="x"), dict(mode="update"),
                           dict(image=IMAGE + "\n"), dict(image=IMAGE.rsplit(" ", 1)[0]),
                           dict(image=IMAGE.replace("52569625289", "52569625288"))):
                path.write_text(json.dumps(dict(valid, **change)))
                with self.assertRaises(RuntimeError):
                    cases.request(path)
            path.write_text('{"attempt":1,' + json.dumps(valid)[1:])
            with self.assertRaises(RuntimeError):
                cases.request(path)
            alias = path.with_name("link")
            alias.symlink_to(path)
            with self.assertRaises(RuntimeError):
                cases.request(alias)

    def test_reviewed_product_resolution(self):
        core = runpy.run_path(str(ROOT / "assets/ming-store-core.py"))
        impl = core["VendorOfficialProvider"]
        core["VendorOfficialProvider"] = lambda: impl(ROOT / "assets/ming-store-catalog")
        for app in cases.TITLES:
            p = plan(app)
            item = guest.catalog(p, core)
            self.assertEqual(item["name"], cases.TITLES[app])
            self.assertTrue(item["enabled"])
            for field in ("selector", "url"):
                with self.assertRaises(RuntimeError):
                    guest.catalog(dict(p, **{field: "https://invalid.example/"}), core)
            with self.assertRaises(RuntimeError):
                guest.catalog(dict(p, new=dict(p["new"], sha256="0"*64)), core)

    def test_notice_cannot_hide_risk_or_change_version(self):
        for app, title in cases.TITLES.items():
            p = plan(app)
            heading = "从厂商下载并安装%s？" % title
            body = p["new"]["version"] + " · amd64 · 350 MB\n" + cases.HOSTS[app][1] + "\nHTTPS SHA256 未验证厂商签名"
            self.assertTrue(cases.notice(heading, body, p, "cancel", "cancel"))
            for change in ("amd64", "未验证厂商签名", cases.HOSTS[app][1], "HTTPS", p["new"]["version"]):
                self.assertFalse(cases.notice(heading, body.replace(change, ""), p, "cancel", "cancel"))
            self.assertFalse(cases.notice(heading, body, p, "accept", "cancel"))

    def test_exact_grant(self):
        for app, hosts in cases.HOSTS.items():
            grant = "".join(h + " 1.1.1.1\n" for h in hosts)
            for i, h in enumerate(hosts):
                self.assertEqual(relay["ticket"](h, "1.1.1.1", grant), (hosts, "content" if i else "selector"))
            for bad in (grant + "attacker.example 1.1.1.1\n", grant.replace("1.1.1.1", "127.0.0.1"),
                        grant.replace(hosts[0], "bad." + hosts[0]), grant.replace(hosts[1], hosts[0])):
                with self.assertRaises((ValueError, RuntimeError)):
                    relay["ticket"](hosts[0], "1.1.1.1", bad)
            for ip in ("10.0.2.2", "169.254.169.254", "::1", "127.0.0.1", "224.0.0.1"):
                with self.assertRaises(ValueError):
                    relay["address"](hosts[0], ip, "/tmp/ming27-12345678/vendor-access")

    def test_one_selector_one_cdn(self):
        for app, hosts in cases.HOSTS.items():
            ok = counts(app)
            self.assertTrue(cases.transfers(app, ok))
            for field in ("bulk", "received", "origin", "connected", "sent"):
                copy_counts = copy.deepcopy(ok)
                del copy_counts[hosts[1]][field]
                self.assertFalse(cases.transfers(app, copy_counts))
            if len(hosts) > 2:
                ok[hosts[2]] = ok[hosts[1]]
                self.assertFalse(cases.transfers(app, ok))
                ok[hosts[1]] = {}
                self.assertTrue(cases.transfers(app, ok))
            ok[hosts[0]]["connected"] = 2
            self.assertFalse(cases.transfers(app, ok))

    def test_qmp_receipt_cut_and_replay(self):
        with tempfile.TemporaryDirectory() as folder:
            serial = Path(folder) / "vendor-session.serial"
            vm = SimpleNamespace(work=Path(folder), report={"new": {"enabled_after_claim": True}})
            serial.write_bytes(b"MING_DOMESTIC:session;MING_LARK:received;")
            with patch.object(host.lab, "disconnect") as disconnect:
                self.assertEqual(host.guarded_records(vm, "vendor-session"), ["session"])
                disconnect.assert_called_once_with(vm)
                serial.write_bytes(b"MING_LARK:received;MING_LARK:installing;")
                with self.assertRaises(RuntimeError):
                    host.guarded_records(vm, "vendor-session")
                vm.report["new"]["enabled_after_claim"] = False
                serial.write_bytes(b"MING_LARK:received;")
                with self.assertRaises(RuntimeError):
                    host.guarded_records(vm, "vendor-session")

    def test_packaging_no_purge_and_one_package_delta(self):
        for app in cases.TITLES:
            p = plan(app)
            previous = {"base": ["1", "all"]}
            for phase in cases.STEPS:
                expected, actions = host.desk.expectations(previous, p, phase)
                self.assertEqual(set(expected)-set(previous), {p["package"]} if phase in ("new", *cases.OPEN) else set())
                self.assertEqual(len(actions), int(phase in ("new", "remove")))
                raw = "".join("date time %s %s:amd64 %s %s\n" % a for a in actions).encode()
                self.assertTrue(host.desk.actions_exact(raw, actions))
                self.assertFalse(host.desk.actions_exact(raw+b"date time purge other 1 <none>\n", actions))
                self.assertFalse(host.desk.actions_exact(raw+b"date time upgrade base 1 2\n", actions))

    def test_forged_results_refused(self):
        for key, value in (("cmd", "example"), ("profile_files", -1), ("open_clicked", 1), ("unknown", True)):
            with self.assertRaises(RuntimeError):
                host.lab.lab.checked({"outcome": "done", key: value})
        proof = dict(sandbox_observed=True, renderer_restricted=True, descendants_without_exe=0,
                     descendants_unreadable=0, descendant_unsafe=False, renderer_unreadable=0,
                     renderer_count=2, filtered=2, no_new_privs=2, webkit_count=0, webkit_filtered=0, webkit_nnp=0)
        self.assertTrue(host.common.renderer_evidence(proof))
        for change in (dict(renderer_unreadable=1), dict(descendant_unsafe=True),
                       dict(renderer_count=0), dict(no_new_privs=1), dict(filtered=0)):
            self.assertFalse(host.common.renderer_evidence(dict(proof, **change)))

    def test_unconfirmed_does_not_pass(self):
        result = {phase: dict(operation_verified=True, normal_exit=True, renderer_verified=True, profile_verified=True)
                  for phase in cases.STEPS}
        result.update(release_hold=True, release_approved=False, new_application_count=0, update_verified=False)
        self.assertEqual(host.conclude(result), "verified")
        for phase, field in (("remove", "profile_verified"), ("first", "normal_exit"), ("reopen", "renderer_verified"),
                             ("cancel", "operation_verified"), ("new", "operation_verified")):
            bad = copy.deepcopy(result)
            bad[phase][field] = False
            self.assertEqual(host.conclude(bad), "partial")
            self.assertFalse(bad["passed"])
        self.assertTrue(result["release_hold"])
        self.assertFalse(result["release_approved"] or result["new_application_count"] or result["update_verified"])

    def test_static_checks_and_workflow_scope(self):
        for script in [*HERE.glob("*.py"), Path(__file__)]:
            ast.parse(script.read_text(), feature_version=(3, 6))
        workflow = (ROOT / ".github/workflows/ming-27-lark-session.yml").read_text()
        self.assertIn("branches: [codex/ming-os-27-release]", workflow)
        self.assertIn("paths: ['tools/qa/lark27/request.json']", workflow)
        self.assertIn("--network none --read-only", workflow)
        self.assertIn("test -c /dev/kvm", workflow)
        self.assertNotIn("workflow_dispatch", workflow)
        self.assertNotIn("pull_request", workflow)
        self.assertNotIn("secrets.", workflow)
        upload = workflow.split("uses: actions/upload-artifact@")[1]
        self.assertIn("path: ${{ runner.temp }}/store-report.json", upload)
        self.assertNotIn("packet", upload)
        self.assertFalse(host.lab.ci())


if __name__ == "__main__":
    unittest.main()
