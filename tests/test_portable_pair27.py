"""No external traffic, credentials or vendor content. Run with unittest or pytest."""
import base64
from contextlib import contextmanager
from email.message import Message
import hashlib
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/qa/portable27"))
import collect as qa
import inspect_pair as static
sys.path.pop(0)

CDN = "https://release-assets.githubusercontent.com/github-production-release-asset/1/00000000-0000-0000-0000-000000000000?sig=private"


class Reply(io.BytesIO):
    def __init__(self, body=b"", status=200, redirect=None):
        super().__init__(body)
        self.status = status
        self.headers = Message()
        self.headers["Content-Length"] = str(len(body))
        if redirect:
            self.headers["Location"] = redirect


class Pairs(unittest.TestCase):
    def setUp(self):
        self.group = qa.catalog()["saber"]
        self.repo = self.group["repository"]
        self.pin = self.group["previous"]
        stop = patch.object(qa.http.client, "HTTPSConnection", side_effect=AssertionError("network disabled"))
        stop.start()
        self.addCleanup(stop.stop)

    def test_request_is_only_a_selector(self):
        request = dict(schema=qa.SCHEMA, brands=["saber", "vnote", "seafile"], run="dry-1")
        self.assertEqual(qa.select(request), list(request["brands"]))
        for bad in (dict(url="file:///tmp"), dict(run="../"), dict(brands=[]),
                    dict(brands=["saber"] * 2), dict(brands=["elsewhere"])):
            with self.assertRaises(qa.Refused):
                qa.select(dict(request, **bad))
        with patch.object(Path, "read_bytes", return_value=b"{}"), self.assertRaises(qa.Refused):
            qa.catalog()

    def test_pins_bind_both_versions_and_source_objects(self):
        groups = qa.catalog()
        self.assertEqual(set(groups), {"saber", "seafile", "vnote"})
        self.assertEqual(len({p[k]["sha256"] for p in groups.values() for k in qa.LABELS}), 6)
        for name, group in groups.items():
            for k in qa.LABELS:
                pin = group[k]
                self.assertEqual(pin["tag_object"] != pin["commit"], name == "saber")
                self.assertRegex(pin["license_sha256"], r"^[0-9a-f]{64}$")
                self.assertTrue(pin["filename"].endswith(".AppImage"))
                self.assertLess(pin["size"], 300 * 1024**2)
                self.assertTrue(qa.public_asset(group["repository"], pin).endswith(pin["filename"]))

    def test_metadata_has_no_redirect_or_arbitrary_request(self):
        pin = self.pin
        with patch.object(qa.http.client, "HTTPSConnection") as conn:
            conn.return_value.getresponse.return_value = Reply(status=302, redirect=CDN)
            with self.assertRaises(qa.Refused):
                qa.metadata(self.repo, pin, "releases/" + str(pin["release_id"]), "fixture")
            for repo, path in ((self.repo, "../"), ("other/repo", "git/ref/tags/" + pin["tag"])):
                with self.assertRaises(qa.Refused):
                    qa.metadata(repo, pin, path, "fixture")
            conn.assert_called_once_with("api.github.com", timeout=20)
            self.assertEqual(conn.return_value.request.call_count, 1)
            self.assertEqual(conn.return_value.request.call_args.kwargs["headers"]["Authorization"], "Bearer fixture")

    def release(self, pin):
        asset = dict(id=pin["asset_id"], state="uploaded", size=pin["size"], name=pin["filename"],
                     digest="sha256:" + pin["sha256"], browser_download_url=qa.public_asset(self.repo, pin),
                     url=f"https://api.github.com/repos/{self.repo}/releases/assets/{pin['asset_id']}")
        return dict(id=pin["release_id"], assets=[asset], tag_name=pin["tag"], draft=False, prerelease=False)

    def test_tag_peel_license_and_release_drift(self):
        doc = b"synthetic"
        pin = dict(self.pin, license_size=len(doc), license_sha256=hashlib.sha256(doc).hexdigest())
        for change in (None, "ref", "commit", "doc", "release", "asset"):
            ref = dict(ref="refs/tags/" + pin["tag"], object=dict(type="tag", sha=pin["tag_object"]))
            tag = dict(tag=pin["tag"], sha=pin["tag_object"], object=dict(type="commit", sha=pin["commit"]))
            license_file = dict(type="file", path=pin["license_file"], encoding="base64",
                                size=len(doc), content=base64.b64encode(doc).decode())
            release = self.release(pin)
            if change == "ref":
                ref["object"]["sha"] = "0" * 40
            if change == "commit":
                tag["object"]["sha"] = "0" * 40
            if change == "doc":
                license_file["content"] = ""
            if change == "release":
                release["draft"] = True
            if change == "asset":
                release["assets"][0]["digest"] = "sha256:" + "0" * 64
            with patch.object(qa, "metadata", side_effect=[ref, tag, license_file, release]):
                if change is None:
                    qa.verify_source(self.repo, pin, None)
                else:
                    with self.assertRaises(qa.Refused):
                        qa.verify_source(self.repo, pin, None)

    def test_actual_anonymous_transport_cdn_or_rate_limited_static_only(self):
        body = b"synthetic"
        pin = dict(self.pin, size=len(body), sha256=hashlib.sha256(body).hexdigest())
        for mode in ("ordinary", "quota", "denied", "redirect", "changed"):
            if mode in ("quota", "denied"):
                meta = Reply(status=403)
                if mode == "quota":
                    meta.headers["X-RateLimit-Remaining"] = "0"
            else:
                meta = Reply(json.dumps(self.release(pin)).encode())
            responses = [meta, Reply(status=302, redirect=CDN if mode != "redirect" else CDN + "#no"),
                         Reply(body if mode != "changed" else body.upper())]
            hosts = []

            @contextmanager
            def get(host, path, accept):
                hosts.append(host)
                with responses.pop(0) as reply:
                    yield reply

            with TemporaryDirectory() as tmp, patch.object(qa.channel, "_get", get):
                report, file = {}, Path(tmp) / "packet"
                if mode in ("ordinary", "quota"):
                    qa.fetch(self.repo, pin, file, report)
                    self.assertEqual(file.read_bytes(), body)
                    self.assertEqual(file.stat().st_mode & 0o777, 0o400)
                    self.assertEqual(report["anonymous_store_verified"], mode == "ordinary")
                    self.assertEqual(hosts, [qa.channel.API, qa.channel.API if mode == "ordinary" else "github.com",
                                             qa.channel.CDN])
                else:
                    with self.assertRaises(qa.Refused):
                        qa.fetch(self.repo, pin, file, report)
                    self.assertNotIn("github.com", hosts)
                self.assertNotIn("sig=", json.dumps(report))

    def test_inspector_reads_entry_and_records_review_flags_without_running_it(self):
        payload = {"usr/bin/demo": b"#!/bin/sh\nsudo example --no-sandbox\n",
                   "app.desktop": b"[Desktop Entry]\nName=Demo\nType=Application\nExec=demo %F\n",
                   "apprun-hooks/check.sh": b"systemctl start sample"}
        entries = {k: SimpleNamespace(mode="-rwxr-xr-x", size=len(data)) for k, data in payload.items()}
        entries["AppRun"] = SimpleNamespace(mode="lrwxrwxrwx", link="usr/bin/demo")
        entries["usr/lib/systemd/demo.service"] = SimpleNamespace(mode="-rwsr-xr-x")
        with patch.object(static, "bounded", side_effect=AssertionError("no external commands")):
            result = static.analyze(entries, lambda path, _: payload[path], "demo")
        self.assertEqual(result["app_run"], "usr/bin/demo")
        self.assertEqual(set(result["review_flags"]), {"privilege", "sandbox-disable", "set-id"})
        self.assertEqual(result["service_or_sandbox_count"], 1)
        self.assertIn("service", result["programs"][1]["signals"])
        self.assertFalse(result["startup_chain_verified"] or result["runtime_sandbox_verified"])
        for link in ("AppRun", "/bin/sh", "../../tmp/demo", "missing"):
            entries["AppRun"].link = link
            with self.assertRaises(qa.Refused):
                static.analyze(entries, lambda path, _: payload[path], "demo")

    def test_workflow_is_limited_to_reports(self):
        source = (ROOT / ".github/workflows/ming-27-portable-pair.yml").read_text()
        for item in ("tools/qa/portable27/request.json", "contents: read", "--network=none", "--read-only",
                     "--user", "--cap-drop=ALL", "no-new-privileges", "persist-credentials: false",
                     "env -i", "/packets:ro"):
            self.assertIn(item, source)
        self.assertEqual(source.count("github.token"), 1)
        self.assertEqual(source.count("actions/upload-artifact@"), 1)
        self.assertIn("path: ${{ runner.temp }}/portable27/report.json", source)
        self.assertNotIn("workflow_dispatch", source)
        self.assertNotIn(":rw\"", source)

    def test_reports_fail_closed_for_partial_transfer_or_untrusted_container(self):
        def accept(repo, pin, file, result):
            result.update(download_verified=True, anonymous_store_verified=True)

        with TemporaryDirectory() as tmp, patch.object(qa, "verify_source"), patch.object(qa, "fetch", accept):
            folder = Path(tmp)
            qa.run("source", "saber", folder, "f" * 40)
            qa.run("fetch", "saber", folder, "f" * 40)
            fake = {"previous": {"brand": "saber", "sha256": self.pin["sha256"], "inspected": True,
                                 "type": "AppImage-2", "architecture": "amd64", "runtime_sandbox_verified": True}}
            (folder / "inspection.json").write_text(json.dumps(fake))
            with self.assertRaises(qa.Refused):
                qa.run("finish", "saber", folder, "f" * 40)
            report = json.loads((folder / "report.json").read_bytes())
            self.assertTrue(report["pair_anonymous_store_verified"])
            self.assertFalse(report["pair_inspected"])
            self.assertFalse(report["release_approved"] or report["binary_license_cleared"]
                             or report["installed"] or report["launched"] or report["new_application_count"])

    def test_metadata_timeout_is_bounded_and_cannot_mask_pin_change(self):
        with patch.object(qa, "metadata", side_effect=[TimeoutError(), qa.Refused("changed")]) as lookup:
            with self.assertRaisesRegex(qa.Refused, "changed"):
                qa.verify_source(self.repo, self.pin, None)
            self.assertEqual(lookup.call_count, 2)

    def test_browser_only_pair_keeps_evidence_but_cannot_pass(self):
        for public_store in (True, False):
            def accepted(repo, pin, file, result):
                result.update(download_verified=True, anonymous_store_verified=public_store)

            with TemporaryDirectory() as tmp, patch.object(qa, "verify_source"), patch.object(qa, "fetch", accepted):
                folder = Path(tmp)
                qa.run("source", "saber", folder, "f" * 40)
                qa.run("fetch", "saber", folder, "f" * 40)
                rows = {label: dict(brand="saber", sha256=self.group[label]["sha256"], inspected=True,
                                    type="AppImage-2", architecture="amd64", runtime_sandbox_verified=False,
                                    service_activity_verified=False, startup_chain_verified=False,
                                    desktop=[{"command": "demo"}], app_run="demo", programs=[{"path": "demo"}],
                                    offset=123, runtime_signals=[], entries=2, service_or_sandbox_paths=[],
                                    service_or_sandbox_count=0, review_flags=[], sandbox="unknown",
                                    unsafe_extra="must-not-appear-in-report") for label in qa.LABELS}
                (folder / "inspection.json").write_text(json.dumps(rows))
                if public_store:
                    qa.run("finish", "saber", folder, "f" * 40)
                else:
                    with self.assertRaisesRegex(qa.Refused, "pair-not-verified"):
                        qa.run("finish", "saber", folder, "f" * 40)
                raw = (folder / "report.json").read_text()
                self.assertNotIn("must-not-appear-in-report", raw)
                report = json.loads(raw)
                self.assertTrue(report["pair_inspected"])
                self.assertEqual(report["pair_anonymous_store_verified"], public_store)
                self.assertFalse(report["release_approved"] or report["installed"] or report["launched"])

    def test_container_refuses_wrong_digest_before_parsing(self):
        installer = static.module("portable_synthetic", ROOT / "assets/ming-appimage-installer.py")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.AppImage"
            path.write_bytes(b"synthetic")
            path.chmod(0o400)
            with patch.object(static, "image_offset") as parser, self.assertRaisesRegex(qa.Refused, "wrong-hash"):
                static.inspect("saber", dict(self.pin, size=9), path, None, installer)
            parser.assert_not_called()
