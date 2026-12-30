"""Pure local guards. No downloads, account access, QEMU or package commands."""
import ast
import copy
import hashlib
import io
import json
import tarfile
from pathlib import Path
import runpy
import stat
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


def observation():
    ob = host.observer
    helper = ob.FILES + "sealed/chrome-sandbox"
    app = ob.FILES + "sealed/client"
    p = plan("dingtalk")
    p.update(observe_ding_helper=True, observation_image=cases.IMAGE09, commit=cases.IMAGE09.split()[1],
             command=ob.WRAPPER + " %u", executable=ob.WRAPPER,
             inventory={"elf": {helper: cases.HELPER, app: "1"*64}}, archive_modes={helper: 0o755, app: 0o755})
    p["new"]["payload"]["program"] = dict(path=ob.WRAPPER, wrapper=True, unsafe=False, sha256="a"*64)
    p["new"]["payload"]["desktop"]["path"] = ob.NATIVE
    return p


class StrictObservation(unittest.TestCase):
    def test_explicit_single_image_single_brand(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "synthetic.json"
            valid = dict(apps=["dingtalk"], image=cases.IMAGE09, attempt=13, observe_ding_helper=True)
            path.write_text(json.dumps(valid))
            self.assertEqual(cases.request(path), valid)
            for change in (dict(apps=["feishu"]), dict(apps=["feishu", "dingtalk"]), dict(image=IMAGE),
                           dict(observe_ding_helper=1), dict(observe_ding_helper=False), dict(path="bad")):
                path.write_text(json.dumps(dict(valid, **change)))
                with self.assertRaises(RuntimeError):
                    cases.request(path)

    def test_unique_archived_helper_and_exact_identity(self):
        ob, p = host.observer, observation()
        key = ob.helper(p)
        self.assertTrue(key.endswith("/chrome-sandbox"))
        self.assertEqual(ob.identities(p)[key], (cases.HELPER, 0o4755))
        for field, value in (("app", "feishu"), ("command", key), ("executable", key),
                             ("commit", "a"*40), ("observation_image", IMAGE), ("observe_ding_helper", False)):
            with self.assertRaises(RuntimeError):
                ob.helper(dict(p, **{field: value}))
        for digest in ("e"*64, cases.HELPER):
            altered = copy.deepcopy(p)
            if digest == cases.HELPER:
                other = ob.FILES + "duplicate"
                altered["archive_modes"][other] = 0o755
                altered["inventory"]["elf"][other] = digest
            else:
                altered["inventory"]["elf"][key] = digest
            with self.assertRaises(RuntimeError):
                ob.helper(altered)
        for field, value in (("version", "unknown"), ("size", 1), ("sha256", "a"*64)):
            altered = copy.deepcopy(p)
            altered["new"][field] = value
            with self.assertRaises(RuntimeError):
                ob.helper(altered)

    def test_ancestry_owner_group_perms_and_link_checks(self):
        check = host.observer.secure_meta
        self.assertTrue(check(stat.S_IFDIR | 0o755, 0, 0, 2, set(), None))
        self.assertTrue(check(stat.S_IFREG | 0o4755, 0, 0, 1, set(), 0o4755))
        for uid, gid, nlink in ((1,0,1), (0,1,1), (0,0,2)):
            self.assertFalse(check(stat.S_IFREG | 0o4755, uid, gid, nlink, set(), 0o4755))
        for mode in (stat.S_IFLNK | 0o4755, stat.S_IFREG | 0o6755, stat.S_IFREG | 0o4757, stat.S_IFREG | 0o755):
            self.assertFalse(check(mode, 0, 0, 1, set(), 0o4755))
        for mode in (stat.S_IFLNK | 0o755, stat.S_IFDIR | 0o775, stat.S_IFDIR | 0o1755):
            self.assertFalse(check(mode, 0, 0, 1, set(), None))
        for attr in host.observer.FORBIDDEN:
            self.assertFalse(check(stat.S_IFDIR | 0o755, 0, 0, 1, {attr}, None))

    def test_privilege_delta_rejects_all_other_changes_and_residues(self):
        ob, p = host.observer, observation()
        path = ob.helper(p)
        before = {"/prior": (0o104755, 0, 0, 1, None, "a"*64)}
        after = dict(before)
        after[path] = (stat.S_IFREG | 0o4755, 0, 0, 1, None, cases.HELPER)
        self.assertTrue(ob.exact_delta(before, after, p, True))
        self.assertTrue(ob.exact_delta(before, before, p, False))
        self.assertFalse(ob.exact_delta(before, after, p, False))
        self.assertFalse(ob.exact_delta(after, after, p, True))
        self.assertFalse(ob.exact_delta(before, {path: after[path]}, p, True))
        self.assertFalse(ob.exact_delta(before, dict(after, extra=after[path]), p, True))
        for index, value in enumerate((0o106755, 1, 1, 2, b"unsafe", "a"*64)):
            changed = list(after[path])
            changed[index] = value
            self.assertFalse(ob.exact_delta(before, {**after, path:tuple(changed)}, p, True))

    def test_inventory_uses_shared_parent_and_leaf_only_batches(self):
        paths=["etc","etc/passwd","home","home/mingtester","usr/bin/a","usr/local/bin/a"]
        paths += ["home/mingtester/item%d"%i for i in range(1025)]
        actual=[]
        for parent, entries in host.observer.directory_groups(paths):
            self.assertTrue(parent.startswith("/") and 1<=len(entries)<=512)
            self.assertTrue(all("/" not in e for e in entries))
            actual.extend(parent.lstrip("/") + ("" if parent=="/" else "/") + e for e in entries)
        self.assertCountEqual(actual,paths)
        for bad in ("","/tmp/elsewhere","bin//item","a/../b","skip/."):
            with self.assertRaises(RuntimeError):
                list(host.observer.directory_groups([bad]))

    def test_unreadable_extended_attributes_fail_closed(self):
        decode = host.observer.attributes
        empty = {"attrname": "", "attrval": b"0\x00"}
        one = {"attrname": "", "attrval": b"1\x00"}
        item = {"attrname":"security.capability", "attrval":b"synthetic"}
        self.assertEqual(decode([empty,one,item], 2), [{}, {"security.capability":b"synthetic"}])
        for bad in ([], [one], [empty,empty], [item], [dict(empty, attrval=b"")]):
            with self.assertRaises(RuntimeError):
                decode(bad, 1)

    def test_observation_cannot_become_product_pass(self):
        report = {stage: dict(operation_verified=False, observation_verified=True, privilege_delta_exact=True,
                              renderer_verified=True, normal_exit=True, profile_verified=True) for stage in cases.STEPS}
        report.update(app="dingtalk", archive_sha256=cases.DING_DEB, build_id=host.observer.BUILD,
                      privilege_baseline=True, observe_ding_helper=True, passed=False, security_approved=False,
                      release_hold=True, release_approved=False, new_application_count=0, update_verified=False)
        self.assertEqual(host.conclude(report), "observation-complete")
        self.assertTrue(report["experiment_passed"])
        self.assertFalse(report["passed"])
        for key, value in (("passed",True), ("security_approved",True), ("release_hold",False),
                           ("app","feishu"), ("new_application_count",1)):
            with self.assertRaises(RuntimeError):
                host.conclude(dict(report, **{key:value}))
        for key in ("normal_exit", "renderer_verified", "privilege_delta_exact", "observation_verified"):
            bad = copy.deepcopy(report)
            bad["first"][key] = False
            self.assertEqual(host.conclude(bad), "observation-incomplete")
            self.assertFalse(bad["experiment_passed"] or bad["passed"])
        self.assertFalse(host.acceptable("new", {"files_verified":True}, observation()))


class FeishuTrayReadOnly(unittest.TestCase):
    @staticmethod
    def probe(owners, views):
        tray = host.feishu_tray
        flags = dict.fromkeys(tray.FLAGS, False)
        flags["sni_readonly"] = True
        member = {726:tray.MAIN}
        ids = ("org.example.Synthetic/StatusNotifierItem",)
        index = iter(views)
        registry = SimpleNamespace(watcher=lambda: ("synthetic", ids),
                                   snapshot=lambda pid: ("synthetic", ids, "opaque", "do-not-export",
                                                         SimpleNamespace(kind="quit", revision=next(index))))
        probe = lambda visible, resolve, current: owners
        with patch.object(tray.time, "sleep"):
            tray.observed(registry, probe, 726, lambda: member, flags)
        return dict(flags, close_remaining=1, exited_after_close=False, window_closed=True, renderer_restricted=True)

    def test_matching_stable_entry_is_not_exit(self):
        record = self.probe(({726},1), [1,1])
        self.assertTrue(host.feishu_tray.confirmed(record))
        self.assertFalse(record["exited_after_close"])
        self.assertNotIn("do-not-export", json.dumps(record))
        self.assertTrue(all(type(record[key]) is bool for key in host.feishu_tray.FLAGS))
        for change in (dict(sni_unavailable=True), dict(sni_no_exact_quit=True),
                       dict(renderer_restricted=False), dict(sni_window_owner=False)):
            self.assertFalse(host.feishu_tray.confirmed(dict(record, **change)))

    def test_another_owner_duplicate_or_changed_revision_is_not_proof(self):
        for ownership in ((set(),0), ({727},1), ({726},2), ({726,727},2)):
            self.assertFalse(host.feishu_tray.confirmed(self.probe(ownership, [])))
        changed = self.probe(({726},1), [1,2])
        self.assertTrue(changed["sni_changed"])
        self.assertFalse(host.feishu_tray.confirmed(changed))

    def test_only_existing_read_methods(self):
        source = (HERE / "feishu_tray.py").read_text()
        for term in ("AboutToShow", ".dispatch(", ".do_action(", "_navigate(", ".activate(",
                     "Event", "wmctrl", "xdotool", "subprocess", "exercise("):
            self.assertNotIn(term, source)
        self.assertIn("registry.snapshot(pid)", source)
        self.assertIn("registry.watcher()", source)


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
            if app == "dingtalk":
                # The observed 9.0.0.261201001 helper and launch flags
                # disqualify it even when every static pin matches.
                self.assertNotIn(p["new"]["sha256"], core["APPROVED_BRAND_DEBS"])
                self.assertTrue(core["VendorOfficialProvider"]().resolve(app)["requires_user_artifact"])
                with self.assertRaisesRegex(RuntimeError, "untrusted-provider"):
                    guest.catalog(p, core)
            else:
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

    def test_brand_observer_still_checks_out_of_package_webkit(self):
        # Run the real transport setup and real brand observer against an
        # empty process set. No software is launched. Missing renderers must
        # return failed evidence, never an unrelated dispatch exception.
        with patch.dict(vars(guest.base)), patch.dict(vars(guest.daily)), \
                patch.dict(vars(guest.desktop)), patch.dict(vars(guest.desktop.tx)):
            guest.configure()
            guest.base.driver = runpy.run_path(str(ROOT / "tools/qa/vendor27/fixture_user.py"))
            self.assertNotIn("wps", cases.TITLES)
            self.assertNotIn("wps", guest.base.ELECTRON)
            data = {}
            guest.local.renderer(data, {})
            self.assertEqual(data["renderer_count"], 0)
            self.assertEqual(data["webkit_count"], 0)
            self.assertFalse(data["renderer_restricted"])
            self.assertFalse(host.common.renderer_evidence(data))
            with patch.object(guest.base, "WEBKIT", set(guest.desktop.tx.PINS)):
                with self.assertRaisesRegex(RuntimeError, "^renderer$"):
                    guest.local.renderer({}, {})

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

    def test_ding_static_census_treats_autostart_as_data(self):
        ding = host.ding
        data = {path: b"x" * size for path, size in ding.ENTRIES.items()}
        content = b"NoDisplay=true\n"
        data[ding.HIDDEN] = content + b"x" * (ding.ENTRIES[ding.HIDDEN] - len(content))
        program = ding.ROOT + "files/test/DingTalk"
        data[program] = b"\x7fELF\x02\x01" + bytes(12) + b"\x3e\x00" + bytes(100)

        def scan(inputs):
            raw = io.BytesIO()
            with tarfile.open(fileobj=raw, mode="w") as tmp:
                for name, body in inputs.items():
                    info = tarfile.TarInfo(name.lstrip("/"))
                    info.size = len(body)
                    info.mode = 0o755 if name == program else 0o644
                    tmp.addfile(info, io.BytesIO(body))
            raw.seek(0)
            return ding.scan(raw)

        actual = scan(data)
        self.assertEqual(set(actual["entries"]), set(ding.ENTRIES))
        self.assertEqual(actual["elf"], {program: hashlib.sha256(data[program]).hexdigest()})
        for extra in ({"../fake": b"x"}, {ding.APP + "another.desktop": b"x"},
                      {ding.HIDDEN: b"x" * ding.ENTRIES[ding.HIDDEN]}):
            with self.assertRaises(RuntimeError):
                scan({**data, **extra})

    def test_ding_duplicate_proxy_or_stale_binary_is_not_accepted(self):
        ding = host.ding
        pin = host.vm_scope.PINS["dingtalk"]
        entries = {ding.NATIVE: pin["desktop_sha256"], ding.APP + ding.ID: pin["desktop_sha256"],
                   ding.HIDDEN: ding.HIDDEN_HASH, ding.AUTOSTART: "d"*64}
        exe = ding.ROOT + "files/app"
        inventory = ding.validate(dict(entries=entries, elf={exe: "a"*64}), pin)
        files = {**entries, **inventory["elf"]}
        disk = SimpleNamespace(is_symlink=lambda p: False, is_file=lambda p: p in files,
                               exists=lambda p: p in files, realpath=lambda p: p,
                               filesize=lambda p: ding.ENTRIES.get(p, 1024), checksum=lambda _, p: files[p],
                               statns=lambda p: dict(st_uid=0, st_gid=0, st_mode=0o644, st_nlink=1))
        self.assertTrue(host.ding_paths(disk, inventory, True))
        for source in (ding.AUTOSTART, ding.APP + ding.ID, ding.HIDDEN):
            name = "/usr/local/share/applications/ming-opt-" + hashlib.sha256(source.encode()).hexdigest() + ".desktop"
            files[name] = files[source]
            self.assertFalse(host.ding_paths(disk, inventory, True))
            del files[name]
        files.clear()
        self.assertTrue(host.ding_paths(disk, inventory, False))
        files[exe] = "a"*64
        self.assertFalse(host.ding_paths(disk, inventory, False))
        with self.assertRaises(RuntimeError):
            ding.validate(dict(entries=entries, elf={"/usr/bin/unrelated": "a"*64}), pin)

    def test_ding_conflicts_are_bounded_and_still_block_operations(self):
        ding = host.ding
        helper = ding.ROOT + "files/private-name/chrome-sandbox"
        other = ding.ROOT + "files/never-export-this"
        inventory = dict(entries={p: "a"*64 for p in ding.ENTRIES}, elf={helper: "b"*64, other: "c"*64})
        files = {**inventory["entries"], **inventory["elf"]}
        modes = dict.fromkeys(files, 0o644)
        disk = SimpleNamespace(is_symlink=lambda p: False, is_file=lambda p: p in files,
                               exists=lambda p: p in files, realpath=lambda p: p,
                               filesize=lambda p: ding.ENTRIES.get(p, 1024), checksum=lambda _, p: files[p],
                               statns=lambda p: dict(st_uid=0, st_gid=0, st_mode=modes[p], st_nlink=1))
        row = {}
        self.assertTrue(host.ding_paths(disk, inventory, True, row))
        self.assertFalse(row)
        modes[helper] = 0o4755
        files[other] = "untrusted"
        files[ding.HIDDEN] = "private"
        modes[ding.NATIVE] = 0o666
        proxy = "/usr/local/share/applications/ming-opt-" + hashlib.sha256(ding.AUTOSTART.encode()).hexdigest() + ".desktop"
        files[proxy] = "not-safe"
        self.assertFalse(host.ding_paths(disk, inventory, True, row))
        conflict = row["ding_conflict"]
        self.assertEqual(set(conflict), {"native", "internal", "opt_menu", "autostart", "entry_count", "first_elf_conflict"})
        self.assertEqual(conflict["entry_count"], 4)
        self.assertFalse(conflict["internal"]["digest_matches"])
        self.assertTrue(conflict["autostart"]["proxy_exists"])
        self.assertEqual(conflict["native"]["mode"], 0o666)
        issue = conflict["first_elf_conflict"]
        self.assertEqual(issue["category"], "chromium_sandbox")
        self.assertTrue(issue["setuid"])
        self.assertFalse(issue["digest_changed"])
        self.assertEqual(issue["archive_sha256"], "b"*64)
        for token in ("/", "untrusted", "never-export", "private", "not-safe", "c"*64):
            self.assertNotIn(token, json.dumps(row))
        modes[helper] = 0o755
        self.assertFalse(host.ding_paths(disk, inventory, True, row))
        self.assertTrue(row["ding_conflict"]["first_elf_conflict"]["digest_changed"])
        self.assertNotIn("untrusted", json.dumps(row))

    def test_ding_link_and_size_fail_closed_without_hashing_an_alias(self):
        disk = SimpleNamespace(is_symlink=lambda _: True)
        self.assertEqual(host.ding_elf_issue(disk, "/opaque", "0"*64, True), {"symlink": True})
        disk = SimpleNamespace(is_symlink=lambda _: False, exists=lambda _: True, is_file=lambda _: True,
                               realpath=lambda p: p, filesize=lambda _: 513*1024**2,
                               statns=lambda _: dict(st_uid=0, st_mode=0o755))
        self.assertTrue(host.ding_elf_issue(disk, "/opaque", "0"*64, True)["size_outside_bounds"])
        self.assertTrue(host.ding_elf_issue(disk, "/opaque", "0"*64, False)["residual"])

    def test_raw_rows_do_not_authorize_anything(self):
        catalog = json.loads((ROOT / "assets/ming-store-catalog/vendor-official.json").read_bytes())
        for app in cases.TITLES:
            item, = [v for v in catalog["applications"] if v["app_id"] == app]
            self.assertFalse(host.base.reviewed_removal_entry(item, plan(app)))

    def test_new_transaction_needs_independent_receipt(self):
        for app in cases.TITLES:
            p = plan(app)
            flags = ("input_verified media_readonly app_absent exact_provider marker_retained audit_clean staging_clean "
                     "no_capture_device fresh_without_deb authenticated request_bound package_readback store_journal "
                     "rx_covers_object install_clicked vendor_notice localized_card disconnected no_app_while_downloading")
            guest_result = dict.fromkeys(flags.split(), True)
            guest_result.update(outcome="done", guest_rx_mib=500, update_clicked=False, version_changed=False)
            row = dict.fromkeys(("marker exact_packages dpkg_verified policy_unchanged files_verified fixture_unchanged "
                                 "readonly_input profile_consistent root_journal empty_greeter_verified submitted "
                                 "enabled_after_claim link_down").split(), True)
            row.update(guest=guest_result, events=list(cases.STEPS["new"]), network="restricted",
                       transfers=counts(app), receipt=list(host.receipt.ORDER))
            self.assertTrue(host.acceptable("new", row, p))
            for change in (dict(receipt=["received"]), dict(link_down=False), dict(fixture_unchanged=False),
                           dict(submitted=False), dict(root_journal=False), dict(policy_unchanged=False),
                           dict(files_verified=False), dict(dpkg_verified=False), dict(enabled_after_claim=False),
                           dict(guest=dict(guest_result, guest_rx_mib=0)), dict(events=cases.STEPS["new"][:-1])):
                self.assertFalse(host.acceptable("new", dict(row, **change), p))

    def test_uid_and_operation_bound_packets(self):
        for app in cases.TITLES:
            p = plan(app)
            packet = dict(action="install", request_id="a"*32, app_id=app, provider="vendor-official",
                          expected_version=p["new"]["version"], uid=1000)
            self.assertTrue(guest.desktop.packet_matches(packet, p, 1000, "install", "a"*32))
            for change in (dict(action="remove"), dict(uid=0), dict(request_id="b"*32),
                           dict(expected_version="other"), dict(provider="website")):
                self.assertFalse(guest.desktop.packet_matches(dict(packet, **change), p, 1000, "install", "a"*32))

    def test_real_transport_is_restricted_and_has_no_listener(self):
        for app, hosts in cases.HOSTS.items():
            settings = SimpleNamespace(HOSTS=hosts)
            transport = SimpleNamespace(HOSTS=hosts, address=relay["address"])
            with patch.multiple(host.lab, HERE=HERE, scope=settings, https_relay=transport):
                args, mappings = host.lab.nic(dict.fromkeys(hosts, "1.1.1.1"), Path("/tmp/ming27-12345678/vendor-access"))
                self.assertEqual(args[1].count("guestfwd="), len(hosts))
                self.assertNotIn("hostfwd=", args[1])
                self.assertIn("restrict=on,ipv6=off", args[1])
                self.assertIn(str(HERE / "https_relay.py"), args[1])
                self.assertEqual(tuple(r.split()[1] for r in mappings.splitlines()), hosts)
                with self.assertRaises(RuntimeError):
                    host.lab.nic({"example.com": "1.1.1.1"}, Path("/tmp/ming27-12345678/vendor-access"))

    def test_shell_launch_policy_is_read_back(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(host.common, "protected", return_value={}):
            root = Path(tmp).resolve()
            code = root / "desktop/shell/ming_shell"
            code.mkdir(parents=True)
            for name in ("catalog27.py", "web_launch27.py"):
                (code / name).write_bytes(b"original")
            vm = SimpleNamespace(source=root)
            disk = SimpleNamespace(is_file=lambda _: True, realpath=lambda p: p,
                                   statns=lambda p: dict(st_uid=0, st_mode=0o644), read_file=lambda _: b"original",
                                   checksum=lambda *args: "x")
            self.assertEqual(len(host.product_identity(vm, disk)), 2)
            disk.read_file = lambda _: b"modified"
            with self.assertRaises(RuntimeError):
                host.product_identity(vm, disk)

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
