"""Local contract tests only. No network, vendor programs, credentials or VM."""
import hashlib
import io
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tarfile
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "tools/qa/brands27"
with patch.object(sys, "path", sys.path.copy()), patch.dict(sys.modules):
    sys.modules.pop("vm_evidence", None)
    sys.modules.pop("vm_guest", None)
    sys.modules.pop("vm_scope", None)
    runner = runpy.run_path(str(HERE / "vm_run.py"))
    feishu = runpy.run_path(str(HERE / "vm_feishu.py"))
scope = runner["scope"]
guest = runner["vm_guest"]


class BrandVM(unittest.TestCase):
    def test_relay_identity_and_entry_argv(self):
        # Execute the real shared identity gate with synthetic QEMU facts.
        # A wrong script binding must fail before any relay or user action.
        base = guest.base
        helper = base.ROOT / "domestic_guest.py"
        entry = base.ROOT / "vm_guest.py"
        app = "workbuddy"
        build = "2700-release-" + scope.OLD[:12] + "-20261229T134453Z"
        receipt = dict(source_commit=scope.OLD, build_id=build, profile="release-candidate",
                       architecture="amd64", release_eligible=True, xiahai_included=False, version="27.0.0")
        uname = SimpleNamespace(pw_name="mingtester", pw_dir=str(base.HOME))
        facts = {"sys_vendor":"QEMU", "product_name":"MingQADomestic", "ming-ota-slot":"A",
                 "product_version":"old"}
        files = {"ming-os-build.json":receipt, "plan.json":{"app":app}}
        args = [str(entry), build, app, "relay"]
        with patch.dict(vars(base)), patch.object(guest, "__file__", str(entry)), \
                patch.object(base, "__file__", str(helper)), \
                patch.object(base, "os", SimpleNamespace(getuid=lambda:1000, geteuid=lambda:1000,
                                                        listdir=lambda _: ["lo"])), \
                patch.object(base, "pwd", SimpleNamespace(getpwuid=lambda _: uname)), \
                patch.object(base, "sys", SimpleNamespace(flags=SimpleNamespace(isolated=True), platform="linux")), \
                patch.object(Path, "resolve", lambda path: path), patch.object(Path, "is_file", lambda _: True), \
                patch.object(Path, "exists", lambda _: False), \
                patch.object(Path, "stat", lambda _: SimpleNamespace(st_uid=0, st_mode=0o644)), \
                patch.object(Path, "read_text", lambda p: facts[p.name]), \
                patch.object(Path, "read_bytes", lambda p: json.dumps(files[p.name]).encode()), \
                patch.object(base, "relay", side_effect=lambda *_:base.PROBE) as relay, \
                patch.object(sys, "argv", args), patch("builtins.print"):
            self.assertEqual(guest.main(), entry)
            relay.assert_called_once_with(build, app)
            with self.assertRaises(RuntimeError):
                base.guarded(build, app)  # reproduces the original incorrect binding
            base.PROBE = helper
            self.assertEqual(guest.guarded(build, app)[0], "old")
            with patch.object(guest, "__file__", str(helper)), self.assertRaises(RuntimeError):
                guest.guarded(build, app)
            facts["product_name"] = "wrong"
            with self.assertRaises(RuntimeError):
                guest.guarded(build, app)

    def test_boot_diagnostics_allowlist(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fake.serial"
            status = runner["boot_status"]
            self.assertEqual(status(path), "not-observed")
            path.write_bytes(b"MING_BRAND_BOOT:unknown; unrelated text")
            self.assertEqual(status(path), "not-observed")
            for signal in ("guard-verified", "guard-rejected"):
                path.write_bytes(b"unrelated text MING_BRAND_BOOT:" + signal.encode() + b";")
                self.assertEqual(status(path), signal)
            path.write_bytes(path.read_bytes() + bytes(2*1024**2))
            self.assertEqual(status(path), "not-observed")

    def test_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "example"
            good = dict(image=scope.IMAGE, attempt=1, brands=["workbuddy", "wps", "dingtalk"])
            path.write_text(json.dumps(good))
            self.assertEqual(scope.request(path), good)
            for change in [dict(brands=[]), dict(brands=["workbuddy"]*2), dict(brands=["todesk"]), dict(brands=["uuyc"]),
                           dict(attempt=True), dict(network=True), dict(image=scope.IMAGE+"\nx=123"),
                           dict(image=scope.IMAGE[:-1]+"0")]:
                path.write_text(json.dumps(dict(good, **change)))
                with self.assertRaises(ValueError):
                    scope.request(path)

    def test_feishu_static_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "example"
            good = dict(mode="static", brands=["feishu"], attempt=1)
            path.write_text(json.dumps(good))
            self.assertEqual(scope.request(path), good)
            for change in (dict(brands=["codebuddy"]), dict(brands=["feishu", "wps"]),
                           dict(image=scope.IMAGE), dict(attempt=True)):
                path.write_text(json.dumps(dict(good, **change)))
                with self.assertRaises(ValueError):
                    scope.request(path)
            with self.assertRaises(ValueError):
                scope.plan("codebuddy", None, scope.OLD)

    def test_feishu_only_for_new_image_and_deployment_redaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "request"
            old = dict(brands=["feishu"], image=scope.IMAGE, attempt=1)
            path.write_text(json.dumps(old))
            with self.assertRaises(ValueError):
                scope.request(path)
            new = dict(old, image="52560000000 " + "7"*40 + " " + "1"*64 + " 1900000000")
            path.write_text(json.dumps(new))
            self.assertEqual(scope.request(path), new)
        signals = runner["evidence"].deploy_signals(
            b"event=command_start step=alchemy_plugin_deploy command=alchemy_deploy PRIVATE\nreason=deploy_timed_out")
        self.assertTrue(signals["attempted"] and signals["timed_out"])
        self.assertFalse(signals["completed"])
        self.assertNotIn("PRIVATE",json.dumps(signals))

    def test_feishu_exact_hosts_and_no_publisher_hash_claim(self):
        pin = feishu["PIN"]
        fields = {"Package": pin["package"], "Version": pin["version"], "Architecture": "amd64"}
        entry = dict(name=pin["desktop"], regular=True, root=True, writable=False,
                     fields={"Exec":pin["command"]}, sha256=pin["desktop_sha256"])
        report = dict(pin, app="feishu", metadata_read=True, download_verified=True, launchers=[entry],
                      installed=False, launched=False, release_approved=False, stage="inspected", fields=fields,
                      project_pin_checked=True, publisher_sha256=None, primary_signature_verified=False, nonroot_files=0)
        for host in ("lf26-ug-sign.feishucdn.com","lf9-ug-sign.feishucdn.com", "lf3-ug-sign.feishucdn.com", "lf6-ug-sign.feishucdn.com"):
            self.assertEqual(feishu["verify"](dict(report,host=host))["host"],host)
        for change in (dict(host="lf10-ug-sign.feishucdn.com"),dict(host=pin["host"]+".other"),
                       dict(sha256="8"*64),dict(project_pin_checked=False),dict(publisher_digest_checked=True)):
            with self.assertRaises(ValueError):
                feishu["verify"](dict(report, **change))
        result = feishu["signals"](b"apt-config shell SECRET\n chmod 4755 example\n# not exported")
        self.assertEqual(result, {"repo":[1], "chmod":[2]})

    def test_ide_both_versions_held(self):
        hold = json.loads((HERE / "ide-hold.json").read_bytes())
        self.assertEqual(hold["package"],"codebuddy-cn")
        self.assertEqual(hold["admission"], "deny-apt-trust-mutation")
        self.assertEqual(hold["maintainer_sha256"]["postinst"],
                         "59967330957edd432c9e3aa0aff0c2b3abeffec83fa4bd368d9fe1bf5e168a74")
        self.assertEqual([p["version"] for p in hold["releases"]], ["5.0.1","5.1.0"])
        for row in hold["releases"]:
            self.assertNotIn(row["selector"], scope.LIVE_BRANDS)
            self.assertNotIn(row["selector"], guest.BRANDS)
            with self.assertRaises(ValueError):
                scope.plan(row["selector"], None, "0"*40)

    def test_feishu_dynamic_admission_requires_exact_reviewed_inventory(self):
        pin = feishu["PIN"]
        entries = {feishu["DESKTOP"]:dict(sha256=pin["desktop_sha256"]),
                   feishu["ENTRY"]:dict(kind="link",target=feishu["WRAPPER"]),
                   feishu["WRAPPER"]:dict(kind="script",mode="0o755",sha256="8"*64),
                   feishu["MAIN"]:dict(kind="elf",mode="0o755",
                            sha256="39820825af2af2c79f9bae94cb33d4dc3285e590725945def51ca349fdb6e3c5")}
        controls = {k:dict(sha256=v["sha256"],lines={}) for k,v in pin["maintainers"].items()}
        report = dict(app="feishu",host=pin["host"],static_only=True,version=pin["version"],
                      project_sha256=pin["sha256"],bytes=pin["bytes"],project_pin_checked=True,beta=True,
                      publisher_sha256=None,publisher_digest_checked=False,primary_signature_verified=False,
                      installed=False,launched=False,approved=False,control=controls,
                      payload=dict(selected=entries,protected_entries=0,special_files=0))
        digest = feishu["audit_digest"](report)
        admit = feishu["admit"]
        with self.assertRaises(ValueError):
            admit(report,None)
        self.assertEqual(admit(report,digest)["program"]["path"],feishu["WRAPPER"])
        for bad in (dict(special_files=1),dict(protected_entries=1)):
            with patch.dict(report["payload"],bad), self.assertRaises(ValueError):
                admit(report,feishu["audit_digest"](report))
        with patch.dict(entries[feishu["ENTRY"]],target="/tmp/other"), self.assertRaises(ValueError):
            admit(report,feishu["audit_digest"](report))
        with patch.dict(entries[feishu["WRAPPER"]],lines={"safety":[2]}), self.assertRaises(ValueError):
            admit(report,feishu["audit_digest"](report))
        with patch.dict(controls["postinst"],lines={"privilege":[180]}), self.assertRaises(ValueError):
            admit(report,feishu["audit_digest"](report))
        with patch.dict(controls["postinst"],lines={"repo":[3]}), self.assertRaises(ValueError):
            admit(report,feishu["audit_digest"](report))
        with patch.dict(controls["postinst"],lines={"symlink":[4]}), self.assertRaises(ValueError):
            admit(report,digest)

    def test_pinned_evidence(self):
        for app, pin in scope.PINS.items():
            fields = {"Package": pin["package"], "Version": pin["version"], "Architecture": "amd64"}
            launcher = dict(name=pin["desktop"], regular=True, root=True, writable=False,
                            fields={"Exec": pin["command"]}, sha256=pin["desktop_sha256"])
            report = dict(pin, app=app, launchers=[launcher], metadata_read=True, download_verified=True,
                          installed=False, launched=False, release_approved=False, stage="inspected", fields=fields)
            self.assertEqual(scope.verified(app, report), pin)
            for change in [dict(bytes=0), dict(sha256="0"*64), dict(fields=dict(fields, Architecture="arm64")),
                           dict(maintainers={}), dict(launchers=[dict(launcher, writable=True)]),
                           dict(launchers=[dict(launcher, fields={"Exec": "other"})])]:
                with self.assertRaises(ValueError):
                    scope.verified(app, dict(report, **change))

    def test_archive_wrapper_read_without_execution(self):
        desktop = b"[Desktop Entry]\nExec=/usr/bin/fixture %U\n"
        pin = dict(command="/usr/bin/fixture %U", desktop="fixture.desktop",
                   desktop_sha256=hashlib.sha256(desktop).hexdigest())
        for flags in (b"", b"--no-sandbox"):
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as tar:
                for name, body in (("usr/share/applications/fixture.desktop", desktop),
                                   ("opt/fixture/start", b"#!/bin/sh\nexit 1\n" + flags)):
                    info = tarfile.TarInfo("./" + name)
                    info.size = len(body)
                    tar.addfile(info, io.BytesIO(body))
                link = tarfile.TarInfo("./usr/bin/fixture")
                link.type = tarfile.SYMTYPE
                link.linkname = "../../opt/fixture/start"
                tar.addfile(link)
            with patch.object(subprocess, "Popen") as mocked:
                proc = mocked.return_value.__enter__.return_value
                type(proc).stdout = property(lambda _: io.BytesIO(buf.getvalue()))
                proc.wait.return_value = 0
                payload = scope.launch_files("unused", pin)
                self.assertTrue(payload["program"]["wrapper"])
                self.assertEqual(payload["program"]["unsafe"], bool(flags))

    def test_staged_approval(self):
        nonce, digest = "a"*32, "3"*64
        self.assertTrue(guest.approved_name(nonce, True, ""))
        self.assertFalse(guest.approved_name(nonce, False, digest))
        self.assertTrue(guest.approved_name(nonce+"-"+digest, False, digest))
        self.assertFalse(guest.approved_name(nonce+"-"+digest, False, "4"*64))
        self.assertFalse(guest.approved_name(nonce+"-"+digest, True, digest))

    def test_restricted_retry(self):
        plan = dict(app="wps", legacy=True, old=dict(size=574534378))
        row = dict(memory_mib=4096, events=["session", "review"], failure="runtime-full",
                   guest=dict(outcome="runtime-full", runtime_free_mib=392, observed_runtime_error=True,
                              audit_clean=True, marker_retained=True),
                   expected_installed_set=True, unchanged_package_files=True, policy_unchanged=True, installed_on_disk=False)
        self.assertTrue(runner["can_retry"](plan, row))
        for change in [dict(memory_mib=6656), dict(submitted=True), dict(policy_unchanged=False),
                       dict(unchanged_package_files=False), dict(installed_on_disk=True), dict(failure="agent")]:
            self.assertFalse(runner["can_retry"](plan, dict(row, **change)))
        self.assertFalse(runner["can_retry"](dict(plan, legacy=False), row))
        self.assertFalse(runner["can_retry"](dict(plan, app="uuyc"), row))

    def test_evidence(self):
        data = dict(outcome="done", offline=True, media_readonly=True, input_verified=True, marker_retained=True,
                    audit_clean=True, staging_clean=True, owner_executable=True, entry_verified=True, window_stable=True,
                    sandbox_disabled=False, unplanned_process=False, width=900, height=650, process_count=5,
                    sandbox_observed=True, renderer_restricted=True, renderer_unreadable=0,
                    descendants_without_exe=0, descendants_unreadable=0, descendant_unsafe=False,
                    renderer_count=2, filtered=2, no_new_privs=2, webkit_count=0, webkit_filtered=0, webkit_nnp=0)
        self.assertTrue(runner["window_evidence"](data))
        self.assertTrue(runner["renderer_evidence"](data))
        for key in ("staging_clean", "owner_executable", "window_stable", "entry_verified", "offline", "media_readonly"):
            self.assertFalse(runner["window_evidence"](dict(data, **{key: False})))
        for change in [dict(filtered=1), dict(no_new_privs=0), dict(webkit_count=1), dict(renderer_unreadable=1),
                       dict(descendants_without_exe=1), dict(descendant_unsafe=True),
                       dict(renderer_count=0, filtered=0, no_new_privs=0)]:
            self.assertFalse(runner["renderer_evidence"](dict(data, **change)))
        self.assertEqual(runner["order"]("reopen"), ["session", "launched", "done"])
        with self.assertRaises(RuntimeError):
            runner["lab"].checked(dict(data, token="private"))

    def test_readback_after_store_success_does_not_fabricate_a_transaction(self):
        baseline = {"apt":["1", "amd64"]}
        plan = dict(package="fixture", old={"version":"2"},
                    dependencies=[dict(package="libtest", version="3", architecture="all")])
        deps, target = runner["installed_sets"](baseline, plan)
        row = dict(guest=dict(store_journal=True, authenticated=True), submitted=True,
                   events=["session", "review", "authorization"])
        delta = runner["installation_delta"]
        self.assertTrue(delta(row, baseline, plan, "old", target))
        self.assertTrue(row["planned_install_set_exact"])
        self.assertFalse(row["transaction_marked"])
        self.assertFalse(delta(row, baseline, plan, "old", dict(target, unexpected=["1", "amd64"])))
        self.assertFalse(delta(row, baseline, plan, "old", dict(target, apt=["2", "amd64"])))
        self.assertFalse(delta(row, baseline, plan, "old", deps))
        self.assertTrue(delta(row, baseline, plan, "remove", deps))
        row["submitted"] = False
        self.assertFalse(delta(row, baseline, plan, "old", target))
        self.assertTrue(delta(row, baseline, plan, "old", baseline))
        self.assertTrue(delta(row, baseline, plan, "reopen", target))

    def test_uu_static_only(self):
        record = json.loads((HERE / "uuyc-static.json").read_bytes())
        self.assertEqual(record["sha256"], scope.PINS["uuyc"]["sha256"])
        self.assertEqual(record["control"], {k:v["sha256"] for k,v in scope.PINS["uuyc"]["maintainers"].items()})
        self.assertEqual(len(record["data"]), 15)
        self.assertNotIn("uuyc", guest.BRANDS)
        self.assertEqual(scope.LIVE_BRANDS, guest.BRANDS)
        with self.assertRaises(ValueError):
            scope.plan("uuyc", None, scope.OLD)

    def test_preview_bound_to_local_object_and_verified_cache(self):
        dep = dict(package="libfixture", version="3", architecture="amd64", sha256="1"*64)
        plan = dict(package="fixture", old={"version":"2", "sha256":"0"*64, "size":1234}, dependencies=[dep])
        primary = dict(name="fixture", version="2", architecture="amd64", sha256="0"*64, archive_bytes=1234)
        item = dict(dep, name=dep["package"], cached=True)
        row = dict(ok=True, primary=primary, dependencies=[item], needs_network=False, download_bytes=0, digest="a"*64)
        self.assertTrue(guest.plan_matches(row, plan))
        for bad in (dict(download_bytes=1), dict(needs_network=True), dict(primary=dict(primary, sha256="f"*64)),
                    dict(dependencies=[]), dict(dependencies=[dict(item, cached=False)]),
                    dict(dependencies=[dict(item, architecture="all")])):
            self.assertFalse(guest.plan_matches(dict(row, **bad), plan))

    def test_clean_private_stages(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            runtime = root / "run/ming-os/store/local-deb"
            cache = root / "user-cache"
            result = {}
            with patch.dict(guest.os.environ, {"XDG_RUNTIME_DIR":str(root / "run")}), patch.object(guest,"CACHE",cache):
                guest.staging(result)
                self.assertTrue(result["staging_clean"])
                runtime.mkdir(mode=0o700, parents=True)
                cache.mkdir(mode=0o700)
                guest.staging(result)
                self.assertTrue(result["staging_clean"])
                (cache / "leftover.deb").touch()
                guest.staging(result)
                self.assertFalse(result["cache_stage_clean"])
                self.assertTrue(result["runtime_stage_clean"])
                self.assertFalse(result["staging_clean"])

    def test_dynamic_catalog_rechecks_pinned_identity(self):
        provider = SimpleNamespace()
        plan = dict(legacy=False, app="workbuddy", package="workbuddy", desktop="workbuddy.desktop",
                    old=dict(size=13, payload={"desktop":{"sha256":"1"*64}}),
                    new=dict(version="2",sha256="0"*64))
        row = dict(app_id="workbuddy", package_name="workbuddy", version="2", desktop_ids=["workbuddy.desktop"],
                   architectures=["amd64"], enabled=True, protected=False, download_size=13,
                   desktop_sha256="1"*64, identity=dict(type="sha256",sha256="0"*64))
        provider.get = lambda _: row
        core = dict(_approved_brand=lambda _: True, VendorOfficialProvider=lambda:provider,
                    matches_brand_deb=lambda *_:True)
        with patch.object(guest.runpy,"run_path",return_value=core):
            self.assertEqual(guest.approved_catalog(plan), row)
            for key, value in dict(version=None, installation_mode="user-provided", desktop_sha256="f"*64,
                                   download_size=12, protected=True, requires_remote_service_consent=True).items():
                with patch.dict(row,{key:value}), self.assertRaises(RuntimeError):
                    guest.approved_catalog(plan)
            core["_approved_brand"] = lambda _: False
            self.assertIsNone(guest.approved_catalog(plan))

    def test_diagnostic_journal_and_apt_are_fixed_categories(self):
        evidence = runner["evidence"]
        plan = dict(package="wps-office", old=dict(version="1"))
        record = dict(provider="local-deb", action="install", app_id="wps-office", version="1",
                      state="installed_without_launcher", message="SECRET")
        logs = dict(apt=b"wps-office post-installation script subprocess returned error exit status 1 SECRET",
                    dpkg=b"time status unpacked wps-office:amd64 1\ntime status half-configured wps-office:amd64 1",
                    installer=b"launcher verification failed for wps-office\nSECRET",
                    journal=json.dumps(record).encode())
        report = evidence.summarize(logs, plan)
        self.assertNotIn("SECRET", json.dumps(report))
        self.assertEqual(report["dpkg_states"], ["unpacked", "half-configured"])
        self.assertEqual(report["installer_signals"], ["launcher"])
        self.assertEqual(report["apt_signals"], ["postinst-failed"])
        self.assertEqual(report["store_results"][0]["state"], "installed_without_launcher")
        logs["journal"] = json.dumps(dict(record, state="SECRET")).encode()
        logs["installer"] = b"desktop refresh failed for wps-office: desktop_database, icon_cache"
        report = evidence.summarize(logs, plan)
        self.assertNotIn("SECRET", json.dumps(report))
        self.assertEqual(report["refresh_failures"], ["desktop_database", "icon_cache"])
        self.assertEqual(report["installer_signals"], ["refresh"])

    def test_dpkg_partial_classification(self):
        classify = runner["evidence"].package_status
        for state in ("installed", "half-installed", "unpacked", "half-configured", "triggers-pending"):
            raw = ("Package: fixture\nStatus: install ok " + state + "\nVersion: 2\nArchitecture: amd64").encode()
            self.assertEqual(classify(raw, "fixture", "2"), dict(state=state, healthy=state=="installed",
                             amd64=True, version_matches=True))
        self.assertEqual(classify(raw, "other", "1"), {"state":"absent"})
        self.assertEqual(classify(raw+b"\n\n"+raw, "fixture", "2"), {"state":"ambiguous"})

    def test_no_untrusted_static_text_or_rotated_log(self):
        evidence = runner["evidence"]
        signals = evidence.script_categories(b"# curl\nchmod 0700 fixture\nexit 1\n")
        self.assertEqual(signals["permissions"], [2])
        self.assertEqual(signals["network-command"], [])
        pin = dict(maintainers={"preinst":{}})
        self.assertTrue(evidence.checked_static({"preinst":signals}, pin))
        with self.assertRaises(ValueError):
            evidence.checked_static({"preinst":dict(signals, raw=[1])},pin)
        with patch.object(evidence, "private_read", return_value=b"old-new"):
            self.assertEqual(evidence.appended(None, {"apt":(3,hashlib.sha256(b"old").digest())},"apt"),b"-new")
            self.assertIsNone(evidence.appended(None, {"apt":(3,hashlib.sha256(b"bad").digest())},"apt"))

    def test_signed_cache(self):
        deps = runner["DEPS"]
        with patch.dict(deps["TARGETS"], scope.TARGETS):
            self.assertEqual(deps["planned"]("Inst libglu1-mesa (1 trixie [amd64])", {}, "wps"), {"libglu1-mesa": "1"})
            for value in ("Inst apt (1 trixie [amd64])", "Remv libc6", "Inst libglu1-mesa [1] (2)"):
                with self.assertRaises(RuntimeError):
                    deps["planned"](value, {}, "wps")
        self.assertEqual(scope.TARGETS["uuyc"], ("apparmor", "libxres1", "qttranslations5-l10n", "libwebkit2gtk-4.1-0"))

    def test_restricted_workflow(self):
        text = (ROOT / ".github/workflows/ming-27-brand-vm.yml").read_text()
        self.assertIn("branches: [codex/ming-os-27-release]", text)
        self.assertIn("paths: ['tools/qa/brands27/vm-request.json']", text)
        self.assertNotIn("workflow_dispatch", text)
        self.assertIn("unshare --net -- env -i", text)
        self.assertIn("docker run --rm --network none", text)
        self.assertIn("python3 -IB tools/qa/brands27/probe.py retrieve", text)
        self.assertIn("docker run --rm --init --platform linux/amd64", text)
        self.assertIn("persist-credentials: false", text)
        self.assertEqual(text.count("uses: actions/upload-artifact@"), 1)
        upload = text.split("uses: actions/upload-artifact@")[1]
        self.assertIn("path: ${{ runner.temp }}/brand-report.json", upload)
        for forbidden in (".deb", ".iso", ".qcow", ".serial", ".png", ".log", "/packet", "/deps"):
            self.assertNotIn(forbidden, upload)


if __name__ == "__main__":
    unittest.main()
