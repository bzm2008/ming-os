"""Local, side-effect-free contracts. Actual installation belongs only in the CI guest."""
import copy
import hashlib
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
QA = ROOT / "tools/qa/apt27"


def load(name):
    spec = importlib.util.spec_from_file_location(name, QA / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


case = load("vm_case")
guest = load("vm_guest")


class AptVMTests(unittest.TestCase):
    def test_control_only_uses_synthetic_mount_and_reports_finite_fields(self):
        m=load("mount_view")
        original="/opt/kingsoft/.auth"
        base=("PrivatePIDs=yes","ProtectHome=tmpfs")
        mask="TemporaryFileSystem="+original+":ro,nosuid,nodev,noexec,mode=0700"
        spec={"COMMON":base, "STATE":original, "PROPERTIES":base+(mask,)}
        variants=m.properties(spec)
        self.assertEqual(set(variants),{"current","combined","separate"})
        self.assertTrue(all(original not in v and (v in base or str(m.DEMO) in v or str(m.EMPTY) in v)
                            for seq in variants.values() for v in seq))
        self.assertEqual(variants["current"],base+(mask.replace(original,str(m.DEMO)),))
        self.assertNotIn(str(m.EMPTY)," ".join(variants["current"]))
        self.assertTrue(all("ProtectHome=tmpfs" in row for row in variants.values()))
        shapes={k:dict(dict.fromkeys(m.KEYS,True),mode=0o700) for k in variants}
        self.assertEqual(m.schema(shapes),shapes)
        for bad in (dict(mode="private"),dict(mode=True),dict(state="private"),dict(accepted=1)):
            with self.assertRaises(ValueError):
                m.schema(dict(shapes,current=dict(shapes["current"],**bad)))
        with self.assertRaises(ValueError):
            m.properties(dict(spec,PROPERTIES=spec["PROPERTIES"][:-1]))

    def test_installer_log_is_private_on_the_stopped_disk(self):
        good = dict(st_mode=0o100600, st_nlink=1, st_uid=0)
        self.assertTrue(case.private_installer_journal(good))
        for change in (dict(st_mode=0o100664),dict(st_mode=0o100644),dict(st_mode=0o120600),
                       dict(st_mode=0o104600),dict(st_uid=1000),dict(st_nlink=2)):
            self.assertFalse(case.private_installer_journal(dict(good,**change)))

    def test_local_install_log_requires_one_matching_source_format(self):
        helper=(ROOT/"assets/ming-package-installer.py").read_bytes()
        good=b"[2026-12-30 01:10:59] installed "+case.APP.encode()
        old=b'self._log("installed %s from %s" % (inspected["package"], inspected["file"]))'
        dated=good+b" from /example/fixture.deb"
        self.assertTrue(case.installed_marker(good+b"\n",helper))
        self.assertTrue(case.installed_marker(dated,old))
        self.assertFalse(case.installed_marker(good,old))
        self.assertFalse(case.installed_marker(good,old+helper))
        for value in (b"",good+b"-different",dated,b"success "+good,good+b"\n"+good,
                      good.replace(b"installed",b"not installed"),good+b" extra",good+b"\n"+dated):
            self.assertFalse(case.installed_marker(value,helper))


    def test_failure_evidence_excludes_guest_messages_and_unrelated_apps(self):
        import json
        event = dict(provider="local-deb",action="install",app_id=case.APP,message="暂存位置无效。private")
        raw = json.dumps(event).encode()
        self.assertEqual(case.journal_reason(raw), "staging-path")
        for changed in (dict(provider="other"),dict(message="/private"),dict(app_id="other")):
            self.assertEqual(case.journal_reason(json.dumps(dict(event,**changed)).encode()), "other")
        self.assertEqual(case.journal_reason(raw+b"\n"+raw), "other")
        self.assertEqual(case.journal_reason(b"private"), "malformed")

    def test_request_is_exact_and_has_no_dynamic_target(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp).resolve() / "pin"
            valid = "123456 " + "a"*40 + " " + "b"*64 + " 1234567890"
            path.write_text(valid + "\n")
            self.assertEqual(case.pin(path), valid)
            link = path.parent / "linked"
            link.symlink_to(path)
            with self.assertRaises(RuntimeError):
                case.pin(link)
            for wrong in (valid + " hello", valid.replace("b", "x"), valid[:-3],
                          valid + "\n" + valid, valid.replace(" ", "\t"), "0" + valid):
                path.write_text(wrong)
                with self.assertRaises(RuntimeError):
                    case.pin(path)

    def test_single_missing_target_and_inert_archives(self):
        for i, name in enumerate(case.DEPS):
            self.assertEqual(case.choose(case.DEPS[:i]), name)
            fixture = case.fixtures(name)
            self.assertEqual(fixture["architecture"], ("arm64", "Depends: " + name))
            self.assertEqual(fixture["missing"], ("amd64", "Depends: " + case.ABSENT))
            self.assertEqual(fixture["conflict"], ("amd64", "Conflicts: dpkg"))
            self.assertEqual(fixture["valid"], ("amd64", "Depends: " + name))
            payload = case.payload(name)
            self.assertEqual(set(payload), {case.PROGRAM, case.DESKTOP})
            self.assertIn(("Exec=" + case.PROGRAM + "\n").encode(), payload[case.DESKTOP])
            code = payload[case.PROGRAM].decode()
            compile(code, case.PROGRAM, "exec")
            self.assertLess(code.index('"/usr/bin/' + name + '"'), code.index("window.present()"))
            self.assertIn("os.geteuid() == 0", code)
        for existing in (case.DEPS, [case.APP], [case.ABSENT]):
            with self.assertRaises(RuntimeError):
                case.choose(existing)
        for invalid in ("sudo", "hello;echo", "../bad"):
            with self.assertRaises(RuntimeError):
                case.payload(invalid)

    def test_plan_binds_exact_archive_origin_dependency_volume_and_network(self):
        local = dict(size=100, sha256="f"*64)
        dep = dict(package="hello", version="2.0", architecture="amd64", size=2048, sha256="c"*64)
        for cached in (True, False):
            amount = 0 if cached else 2048
            primary = dict(name=case.APP, version=case.VERSION, architecture="amd64", sha256=local["sha256"],
                           archive_bytes=100, installed_bytes=8192, download_bytes=0)
            entry = dict(name="hello", version="2.0", architecture="amd64", cached=cached,
                         source="Debian trixie main", sha256="c"*64, archive_bytes=2048,
                         download_bytes=amount, installed_bytes=65536)
            plan = dict(primary=primary, dependencies=[entry], ok=True, digest="a"*64, needs_network=not cached,
                        installed_bytes=73728, download_bytes=amount)
            self.assertEqual(case.plan_check(plan, local, dep, cached)["digest"], "a"*64)
            for changed in (dict(plan, dependencies=[entry, entry]), dict(plan, installed_bytes=1),
                            dict(plan, primary=dict(primary, version="5.0")), dict(plan, digest=""),
                            dict(plan, needs_network=cached), dict(plan, download_bytes=amount + 1),
                            *(dict(plan, dependencies=[dict(entry, **changes)]) for changes in
                              [dict(sha256="e"*64), dict(source="unknown"), dict(cached=not cached), dict(name="tree")])):
                with self.assertRaises(RuntimeError):
                    case.plan_check(changed, local, dep, cached)

    def test_path_audit_is_fixed_shape_and_has_no_guest_paths(self):
        record = {k:[0o755,True] for k in ("run","run_users","run_account","run_ming","run_store","run_deb","staged","home")}
        record.update(reason="refused",run_store=[0o775,True])
        self.assertEqual(case.path_evidence(record)["run_store"],["0o775",True])
        for change in (dict(staged=[True,True]),dict(reason="private"),dict(home=[0o777,0]),
                       dict(cache=["private",True]),dict(extra="other")):
            with self.assertRaises(RuntimeError):
                case.path_evidence(dict(record, **change))

    def test_actual_review_text_must_show_expected_cost_and_source(self):
        plan = dict(needs_network=True, download_bytes=2048, installed_bytes=73728)
        text = "依赖检查\n需补齐 1 个依赖包  ·  需要联网\n下载 2.0 KiB  ·  预计新增占用 72.0 KiB"
        self.assertTrue(case.summary_matches(text, plan))
        for changed in ("2.0 KiB", "72.0 KiB", "需要联网", "需补齐", "依赖检查"):
            self.assertFalse(case.summary_matches(text.replace(changed, "未知"), plan))
        detail = "hello  2.0\nDebian trixie main  ·  本地已校验  ·  新增 64.0 KiB"
        row = dict(package="hello", version="2.0")
        self.assertTrue(case.detail_matches(detail, row, 0, 65536))
        self.assertFalse(case.detail_matches(detail, row, 2048, 65536))
        self.assertFalse(case.detail_matches(detail.replace("Debian", "mirror"), row, 0, 65536))
        self.assertFalse(case.detail_matches(detail, dict(row, version="3.0"), 0, 65536))
        self.assertFalse(case.detail_matches(detail, row, 0, 2))
        for label, message, required in (
                ("architecture", "架构 arm64，目标 amd64", "arm64"),
                ("conflict", "dpkg 存在冲突", "dpkg"),
                ("missing", case.ABSENT + " 缺少依赖", case.ABSENT)):
            self.assertTrue(guest.error_text(label, message))
            self.assertFalse(guest.error_text(label, message.replace(required, "")))

    def test_only_exact_private_stage_can_trigger_prompt(self):
        plan = dict(digest="d"*64, download_bytes=0)
        digest = hashlib.sha256((plan["digest"] + ":0").encode()).hexdigest()
        uid = os.getuid()
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp).resolve() / ("1"*32 + "-" + digest + ".deb")
            target.write_bytes(b"synthetic")
            target.chmod(0o600)
            archive = dict(size=9, sha256=hashlib.sha256(b"synthetic").hexdigest())
            self.assertTrue(case.matches_stage(target, uid, plan, archive))
            for change in (dict(digest="f"*64), dict(download_bytes=1)):
                self.assertFalse(case.matches_stage(target, uid, dict(plan, **change), archive))
            self.assertFalse(case.matches_stage(target, uid + 1, plan, archive))
            self.assertFalse(case.matches_stage(target, uid, plan, dict(archive, sha256="a"*64)))
            target.chmod(0o644)
            self.assertFalse(case.matches_stage(target, uid, plan, archive))
            target.chmod(0o600)
            link = target.parent / ("2"*32 + "-" + digest + ".deb")
            link.symlink_to(target)
            self.assertFalse(case.matches_stage(link, uid, plan, archive))
            os.link(target, target.parent / "unexpected")
            self.assertFalse(case.matches_stage(target, uid, plan, archive))

    def test_prompt_requires_owned_request_before_and_after_agent_identity(self):
        events = []
        review = guest.Review.__new__(guest.Review)
        owner = dict(focused_agent=lambda: 1234, inspect_prompt=lambda message: "ready", session=lambda bus: ("", False))
        with patch.object(guest, "owner", owner, create=True), \
                patch.object(guest, "bus", object(), create=True), \
                patch.object(guest, "helpers", dict(prompt_message=lambda stage: "helper"), create=True), \
                patch.object(guest, "mark", events.append, create=True):
            with patch.object(guest, "matching_request", return_value=False):
                review.challenge(1)
                self.assertEqual(events, [])
            with patch.object(guest, "matching_request", side_effect=[True, False]):
                with self.assertRaises(RuntimeError):
                    review.challenge(1)
                self.assertEqual(events, [])
            with patch.object(guest, "matching_request", return_value=True):
                owner["inspect_prompt"] = lambda message: "no-user"
                review.challenge(1)
                self.assertEqual(events, [])
                owner["inspect_prompt"] = lambda message: "ready"
                review.challenge(1)
                self.assertEqual(events, ["authorization"])
                self.assertEqual(review.step, "transaction")

    def test_missing_install_or_ui_evidence_cannot_pass(self):
        record = {}
        for phase in case.ORDERS:
            record[phase] = dict(events=list(case.ORDERS[phase]), submitted=phase == "install", disk_verified=True,
                                 audit_clean=True, outcome="done", exact_installed_set=True, no_write=True,
                                 retried=True, authenticated=True, root_journal=True, normal_exit=True, private_installer_journal=True,
                                 user_journal=True, installed_set="f"*64,
                                 screenshots={label: "a"*64 for label in case.SHOTS[phase]})
        summary = dict(download_bytes=10, installed_bytes=16384, digest="c"*64, needs_network=True)
        record["reject"]["plans"] = dict(offline=summary)
        cached = dict(summary, download_bytes=0, needs_network=False)
        record["install"]["plans"] = dict(review=cached, cancel=dict(cached))
        record["dependency_cache"] = dict(archives=[dict(size=10)])
        self.assertTrue(case.completed(record))
        for stage, field in (("reject", "retried"), ("reject", "no_write"), ("reject", "disk_verified"),
                             ("install", "authenticated"), ("install", "submitted"), ("install", "root_journal"),
                             ("install", "user_journal"), ("install", "no_write"), ("install", "normal_exit"),
                             ("install", "private_installer_journal"), ("relogin", "private_installer_journal"),
                             ("relogin", "root_journal"), ("relogin", "audit_clean"), ("relogin", "normal_exit"), ("relogin", "exact_installed_set")):
            broken = copy.deepcopy(record)
            broken[stage][field] = False
            with self.assertRaises(RuntimeError):
                case.completed(broken)
        for stage, mutation in (("reject", dict(submitted=True)), ("install", dict(events=["done"])),
                                ("install", dict(screenshots={})), ("relogin", dict(installed_set="d"*64))):
            broken = copy.deepcopy(record)
            broken[stage].update(mutation)
            with self.assertRaises(RuntimeError):
                case.completed(broken)
        with self.assertRaises(RuntimeError):
            case.unchanged([(1, 2, 3, "a")], [(1, 2, 4, "b")])

    def test_ci_is_pinned_disconnected_and_exports_only_the_allowlisted_directory(self):
        workflow = (ROOT / ".github/workflows/ming-27-apt-vm.yml").read_text()
        self.assertIn("branches: [codex/ming-os-27-release]", workflow)
        self.assertIn("paths: ['tools/qa/apt27/vm-request', 'tools/qa/apt27/vm-recheck']", workflow)
        self.assertNotIn("workflow_dispatch", workflow)
        self.assertNotIn("pull_request", workflow)
        self.assertIn("unshare --net -- env -i", workflow)
        self.assertIn("domestic27/dependencies.py extract", workflow)
        self.assertIn("path: ${{ runner.temp }}/apt-vm/", workflow)
        self.assertNotIn("--privileged", workflow)
        for source in QA.glob("vm_*.py"):
            compile(source.read_text(), str(source), "exec")


if __name__ == "__main__":
    unittest.main()
