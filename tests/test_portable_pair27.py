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
        self.assertEqual(set(groups), {"saber", "seafile", "vnote", "localsend", "ghost-downloader", "readest"})
        self.assertEqual(len({p[k]["sha256"] for p in groups.values() for k in qa.LABELS}), 12)
        for name, group in groups.items():
            for k in qa.LABELS:
                pin = group[k]
                self.assertEqual(pin["tag_object"] != pin["commit"], name == "saber")
                self.assertRegex(pin["license_sha256"], r"^[0-9a-f]{64}$")
                self.assertTrue(pin["filename"].endswith(".AppImage"))
                self.assertLess(pin["size"], 300 * 1024**2)
                self.assertTrue(qa.public_asset(group["repository"], pin).endswith(pin["filename"]))

    def test_localsend_candidate_is_isolated_from_historical_evidence(self):
        original = (qa.HERE / "pins.json").read_bytes()
        self.assertEqual(qa.PINS, "a6065bb1a7f598efa11a5637a4a50bb43e180c17004eb6957f3ec0a9504beb14")
        self.assertEqual(hashlib.sha256(original).hexdigest(), qa.PINS)
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "pins.json").write_bytes(original)
            (folder / "localsend.json").write_bytes(b"{}")
            with patch.object(qa, "HERE", folder), self.assertRaisesRegex(qa.Refused, "candidate-pins"):
                qa.catalog()
        self.assertEqual(qa.select(dict(schema=qa.SCHEMA, brands=["localsend"], run="manual-1")), ["localsend"])
        for name, digest in (("localsend", qa.LOCALSEND_PINS), ("saber", qa.PINS)):
            with TemporaryDirectory() as tmp, patch.object(qa, "verify_source"):
                folder = Path(tmp)
                qa.run("source", name, folder, "f" * 40)
                path = folder / "report.json"
                report = json.loads(path.read_bytes())
                self.assertEqual(report["manifest_sha256"], digest)
                self.assertTrue(report["static_only"])
                self.assertFalse(report["release_approved"] or report["new_application_count"])
                report["manifest_sha256"] = qa.PINS if name == "localsend" else qa.LOCALSEND_PINS
                path.write_text(json.dumps(report))
                with self.assertRaisesRegex(qa.Refused, "wrong-report"):
                    qa.run("fetch", name, folder, "f" * 40)

    def test_localsend_review_is_only_the_desktop_amd64_appimage_pair(self):
        group = qa.catalog()["localsend"]
        self.assertEqual(group["repository"], "localsend/localsend")
        self.assertEqual(group["license"], "Apache-2.0")
        review = group["source_review"]
        self.assertEqual(review["new_application_count"], 0)
        self.assertFalse(review["release_approved"] or review["installation_verified"]
                         or review["application_runtime_verified"] or review["debian_13_abi_verified"])
        for key, version in (("previous", "1.19.0"), ("current", "1.19.1")):
            pin = group[key]
            self.assertEqual(pin["filename"], "LocalSend-" + version + "-linux-x86-64.AppImage")
            self.assertEqual(pin["tag"], "v" + version)
            self.assertEqual(pin["license_file"], "LICENSE")
            self.assertEqual(pin["tag_object"], pin["commit"])
            self.assertRegex(pin["commit"], "^[a-f0-9]{40}$")
        for field in ("release_id", "asset_id", "commit", "sha256"):
            self.assertNotEqual(group["previous"][field], group["current"][field])

    def test_ghost_candidate_is_an_independent_official_pair(self):
        group = qa.catalog()["ghost-downloader"]
        self.assertEqual(group["repository"], "XiaoYouChR/Ghost-Downloader-3")
        self.assertEqual(group["license"], "GPL-3.0")
        self.assertEqual(qa.select(dict(schema=qa.SCHEMA, brands=["ghost-downloader"], run="ghost-1")),
                         ["ghost-downloader"])
        identities = (
            ("previous", "4.7.1", 497077851, 939445476, 79948280,
             "029a2b8ad00cf3974f436db051a0708f66b513f3",
             "57f061df3252c125446d98cd5d139312221dd47ebea163b8f082b34b043f3d59"),
            ("current", "4.7.3", 499677224, 952904567, 81558008,
             "ac5047e553b9839f15816072f0ba463286b96642",
             "09c0c610d8b5bd81d59b81710a9224cd628e9cc3237eadf89bd4a6e9c5d3ba2d"),
        )
        for label, version, release, asset, size, commit, digest in identities:
            pin = group[label]
            self.assertEqual(pin, dict(tag="v" + version, release_id=release, asset_id=asset, size=size,
                                       commit=commit, tag_object=commit, sha256=digest,
                                       filename=f"Ghost-Downloader-v{version}-Linux-x86_64.AppImage",
                                       license_file="LICENSE", license_size=35149,
                                       license_sha256="3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986"))
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for filename in ("pins.json", "localsend.json"):
                (folder / filename).write_bytes((qa.HERE / filename).read_bytes())
            (folder / "ghost-downloader.json").write_bytes(b"{}")
            with patch.object(qa, "HERE", folder), self.assertRaisesRegex(qa.Refused, "ghost-pins-changed"):
                qa.catalog()

    def test_ghost_static_report_retains_pending_feature_pack_review(self):
        brand = "ghost-downloader"
        group = qa.catalog()[brand]
        review = group["source_review"]
        self.assertTrue(review["feature_pack_market_in_current_release"])
        for key in ("feature_pack_default_behavior_verified", "feature_pack_network_behavior_verified",
                    "feature_pack_plugin_authorization_verified", "complete_binary_license_clearance",
                    "application_runtime_verified", "installation_verified", "upgrade_verified", "release_approved"):
            self.assertFalse(review[key])
        self.assertEqual(review["new_application_count"], 0)
        with TemporaryDirectory() as tmp, patch.object(qa, "verify_source") as verify, patch.object(qa, "fetch") as fetch:
            folder = Path(tmp)
            path = folder / "report.json"
            qa.run("source", brand, folder, "f" * 40)
            self.assertEqual(verify.call_count, 2)
            report = json.loads(path.read_bytes())
            self.assertEqual(report["manifest_sha256"], qa.GHOST_DOWNLOADER_PINS)
            self.assertEqual(report["source_review"], review)
            self.assertTrue(report["static_only"])
            self.assertFalse(report["release_approved"] or report["binary_license_cleared"]
                             or report["installed"] or report["new_application_count"])
            report["manifest_sha256"] = qa.LOCALSEND_PINS
            path.write_text(json.dumps(report))
            with self.assertRaisesRegex(qa.Refused, "wrong-report"):
                qa.run("fetch", brand, folder, "f" * 40)
            fetch.assert_not_called()
            report["manifest_sha256"] = qa.GHOST_DOWNLOADER_PINS
            report["source_review"]["feature_pack_network_behavior_verified"] = True
            path.write_text(json.dumps(report))
            fetch.side_effect = lambda repo, pin, file, result: result.update(
                download_verified=True, anonymous_store_verified=True)
            qa.run("fetch", brand, folder, "f" * 40)
            report = json.loads(path.read_bytes())
            self.assertEqual(report["source_review"], review)
            self.assertTrue(report["pair_anonymous_store_verified"])
            self.assertFalse(report["release_approved"] or report["installed"] or report["new_application_count"])

    def test_readest_is_confined_to_dedicated_qa_branch_and_static_report(self):
        rows = dict(schema=qa.SCHEMA, brands=["readest"], run="readest-review-1")
        qa_ref = "refs/heads/dot/ming-27-ecosystem18"
        regular_ref = "refs/heads/codex/ming-os-27-release"
        # The original and the experimental runner cannot launch one another's cases.
        self.assertEqual(qa.select_for_ref(rows, qa_ref), ["readest"])
        for ref, values in ((regular_ref, rows), ("refs/heads/master", rows),
                            (qa_ref, dict(rows, brands=["readest", "localsend"])),
                            (qa_ref, dict(rows, brands=["localsend"]))):
            with self.assertRaises(qa.Refused):
                qa.select_for_ref(values, ref)
        review = qa.catalog()["readest"]
        self.assertEqual(review["repository"], "readest/readest")
        self.assertEqual(review["license"], "AGPL-3.0")
        self.assertEqual(review["previous"]["sha256"],
                         "6c0dc3af96f989006b10d9680cd1ee928b3ee577af6befdab4ae18cff083b262")
        self.assertEqual(review["current"]["sha256"],
                         "52e36a5c8c38ed4d37e593a78da6825f3231a55db1fcdbd2564c1107ac86a25a")
        with TemporaryDirectory() as tmp, patch.object(qa, "verify_source"):
            folder = Path(tmp)
            qa.run("source", "readest", folder, "f" * 40)
            report = json.loads((folder / "report.json").read_bytes())
            self.assertEqual(report["manifest_sha256"], qa.READEST_PINS)
            self.assertFalse(report["release_approved"] or report["installed"] or report["upgrade_tested"])
            self.assertEqual(report["new_application_count"], 0)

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

    def test_archive_modes_distinguish_launch_chain_ancestors_and_other_data(self):
        entries = {
            "AppRun": SimpleNamespace(mode="lrwxrwxrwx", link="wrapper/link"),
            "wrapper": SimpleNamespace(mode="drwxrwxrwt"),
            "wrapper/link": SimpleNamespace(mode="lrwxrwxrwx", link="../usr/bin/demo"),
            "usr": SimpleNamespace(mode="drwxr-xr-x"),
            "usr/bin": SimpleNamespace(mode="drwxrwxrwx"),
            "usr/bin/demo": SimpleNamespace(mode="-rwxrwxrwx"),
            "lib": SimpleNamespace(mode="drwxrwxrwx"),
            "lib/libdemo.so.1": SimpleNamespace(mode="-rw-rw-rw-"),
            "app.desktop": SimpleNamespace(mode="-rw-r--r--"),
            "theme/icon.png": SimpleNamespace(mode="-rw-rw-rw-"),
        }
        via = set()
        self.assertEqual(static.resolve(entries, "AppRun", via)[0], "usr/bin/demo")
        self.assertEqual(via, {"AppRun", "wrapper/link", "usr/bin/demo"})
        result = static.writable(entries, via, {"app.desktop"}, "drwxrwxrwx")
        self.assertEqual(result["count"], 7)
        self.assertEqual(result["category_counts"]["launch-parent"], 3)
        self.assertEqual(result["category_counts"]["launch"], 1)
        self.assertEqual(result["category_counts"]["executable"], 1)
        self.assertEqual(result["category_counts"]["library"], 1)
        groups = result["paths_by_mode_and_role"]
        self.assertEqual(groups["-rw-rw-rw- other"], ["theme/icon.png"])
        self.assertNotIn("lrwxrwxrwx", json.dumps(groups))
        self.assertFalse(result["truncated"] or result["effective_access_verified"])

    def test_bounded_archive_report_prioritizes_launch_paths(self):
        entries = {f"assets/{i}" + "q" * 150: SimpleNamespace(mode="-rw-rw-rw-") for i in range(900)}
        entries["zzz"] = SimpleNamespace(mode="-rwxrwxrwx")
        result = static.writable(entries, {"zzz"}, set(), "drwxr-xr-x")
        self.assertTrue(result["truncated"])
        self.assertEqual(result["count"], 901)
        self.assertIn("zzz", result["paths_by_mode_and_role"]["-rwxrwxrwx launch,executable"])
        self.assertLess(len(json.dumps(result)), 30000)

    def test_shell_lexical_evidence_distinguishes_actual_tokens_without_executing(self):
        text = (b"#!/bin/bash\n# --no-sandbox\necho '--no-sandbox'\n"
                b"export QTWEBENGINE_DISABLE_SANDBOX=1\n"
                b"QTWEBENGINE_DISABLE_SANDBOX=0 tool\n"
                b"export QTWEBENGINE_CHROMIUM_FLAGS='--no-sandbox'\n"
                b"exec \"$APPDIR/usr/bin/demo\" --no-sandbox --secret=redact\n")
        result = static.trace(text)
        self.assertEqual(result["format"], "shell")
        self.assertEqual([(h["line"], h["context"]) for h in result["hits"]], [
            (2, "comment"), (3, "text-or-check"), (4, "export-1"), (5, "prefix-0"),
            (6, "chromium-flags-assignment"), (7, "shell-exec-argument")])
        self.assertNotIn("redact", json.dumps(result))
        self.assertFalse(result["runtime_verified"])
        desktop = static.trace(b"Name=--no-sandbox\nExec=demo --disable-gpu-sandbox\n", desktop=True)
        self.assertEqual([h["context"] for h in desktop["hits"]], ["desktop-text", "desktop-exec-argument"])

    def test_elf_literals_and_runtime_are_not_reported_as_commands(self):
        runtime = b"\x7fELF\0setuid\0appimageupdate\0"
        elf = b"\x7fELF\x02\x01\x01" + bytes(11) + b"\x3e\x00" + b"sudo\0" * 13 + b"--no-sandbox\0"
        data = {"AppRun": b"#!/bin/sh\nexec ./AppRun.wrapped\n", "AppRun.wrapped": elf,
                "demo": elf, "demo.desktop": b"[Desktop Entry]\nType=Application\nExec=demo\nName=Demo\n"}
        entries = {k: SimpleNamespace(mode="-rwxr-xr-x", size=len(v)) for k, v in data.items()}
        result = static.analyze(entries, lambda name, _: data[name], "demo", "drwxr-xr-x", runtime, len(runtime))
        wrapper, binary, hook = result["programs"]
        self.assertTrue(wrapper["image_audit"]["runtime_complete"])
        self.assertEqual(wrapper["image_audit"]["runtime"]["hits"][0]["context"], "elf-literal")
        self.assertEqual(hook["kind"], "hook")
        for program in (binary, hook):
            evidence = program["evidence"]
            self.assertTrue(evidence["truncated"])
            self.assertEqual(evidence["hits"][0], dict(token="--no-sandbox", context="elf-literal",
                                                        byte=elf.index(b"--no-sandbox")))
            self.assertFalse(evidence["runtime_verified"])
