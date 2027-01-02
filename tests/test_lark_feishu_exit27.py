"""All GTK controls, timing, bus peers and processes below are synthetic."""
import ast
import copy
import hashlib
import json
from pathlib import Path
import runpy
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "tools/qa/lark27"
sys.path.insert(0, str(HERE))
import lark_host as host
from lark_host import feishu_exit as fx, cases
import feishu_tray

ACTION = runpy.run_path(str(ROOT / "tools/qa/brands27/tray_action.py"))
TRAY = NS(**{k:v for k,v in ACTION.items() if not k.startswith("__")})


def sample():
    data = {k: i < 7 for i,k in enumerate(feishu_tray.FLAGS)}
    data.update({k: i < 9 for i,k in enumerate(fx.FLAGS)})
    data.update(close_remaining=10, window_closed=True, exited_after_close=False, renderer_restricted=True,
                renderer_count=2, filtered=2, no_new_privs=2, helper_modes=0, window_stable=True, window_elf=True,
                single_visible_entry=True, entry_verified=True, alias_verified=True, descendant_unsafe=False,
                descendants_unreadable=0, descendants_without_exe=0, renderer_unreadable=0, sandbox_disabled=False,
                tray_gui_quiet_ms=2200, tray_gui_clean_samples=8, tray_gui_remaining=0)
    return data


def case():
    payload = dict(main=dict(sha256=feishu_tray.MAIN_DIGEST, path=feishu_tray.MAIN),
                   desktop=dict(sha256=fx.DESKTOP_SHA, path="/usr/share/applications/" + fx.DESKTOP),
                   program=dict(path="/opt/bytedance/feishu/bytedance-feishu", wrapper=True, unsafe=False),
                   deployment_plugin=None)
    new = dict(payload=payload, size=434777920, sha256=feishu_tray.ARCHIVE, version="8.4.23-0")
    return dict(app="feishu", command=fx.ENTRY + " %U", executable=fx.ENTRY, desktop=fx.DESKTOP, new=new, old=new,
                gui_image=cases.GUI_IMAGE, package=fx.PACKAGE, legacy=False, mode="fresh", feishu_gtk_quit=True,
                gui_prior=fx.PRIOR, commit=cases.GUI_IMAGE.split()[1])


class FakeNode:
    def __init__(self, label, log, children=(), pid=41, kind="button"):
        self.label, self.log, self.children, self.pid, self.kind = label, log, children, pid, kind
        for c in children:
            c.parent = self

    def get_process_id(self):
        return self.pid

    def get_child_count(self):
        return len(self.children)

    def get_child_at_index(self, index):
        return self.children[index]

    def clear_cache(self):
        pass

    def get_parent(self):
        return self.parent

    def get_name(self):
        return self.label

    def get_description(self):
        return self.label

    def get_role(self):
        return self.kind

    def get_state_set(self):
        return NS(contains=lambda flag:True)

    def get_action_iface(self):
        def press(index):
            self.log.append(self.label)
            return index == 0
        return NS(get_n_actions=lambda:1,
                  get_action_name=lambda _: "activate" if self.label.startswith("后台应用") else "click",
                  do_action=press)


class FeishuGui(unittest.TestCase):
    def test_reviewed_control_helpers_still_match_the_files_staged_in_the_vm(self):
        self.assertEqual(set(fx.TOOLS), {"tray_action.py", "session_probe.py"})
        for name,digest in fx.TOOLS.items():
            path = HERE.parent / "brands27" / name
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)

    def test_single_reviewed_candidate_only(self):
        valid = dict(apps=["feishu"], image=cases.GUI_IMAGE, attempt=16, feishu_gtk_quit=True)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "selection"
            path.write_text(json.dumps(valid))
            self.assertEqual(cases.request(path), valid)
            for change in (dict(apps=["dingtalk"]), dict(apps=list(cases.TITLES)), dict(image=cases.IMAGE09), dict(image=cases.GUI_IMAGE[:-1]+"x"),
                           dict(feishu_gtk_quit=1), dict(feishu_gtk_quit=False), dict(observe_ding_helper=True)):
                path.write_text(json.dumps(dict(valid, **change)))
                with self.assertRaises(RuntimeError):
                    cases.request(path)
        fx.scope(case(), fx.BUILD)
        for change in (dict(app="dingtalk"), dict(mode="update"), dict(gui_prior="other"), dict(gui_image=cases.IMAGE09),
                       dict(executable="/unknown"), dict(package="other"), dict(feishu_gtk_quit=False)):
            with self.assertRaises(RuntimeError):
                fx.scope(dict(case(), **change), fx.BUILD)
        for key, changed in (("sha256","0"*64), ("version","8.4.24"), ("size",1)):
            p = case()
            p["new"][key] = changed
            with self.assertRaises(RuntimeError):
                fx.scope(p, fx.BUILD)

    def test_menu_strictly_means_quit_application(self):
        item = NS(name="飞书", menu="/App")
        stats = dict(state="eligible", recognized=1, eligible=1, malformed=0)
        for label in ("退出", "退出飞书", "退出 飞书", "_Quit", "退出(Q)", "Exit"):
            choice = NS(kind="quit", node=1, revision=4, label=label)
            self.assertTrue(fx.permitted(item, choice, stats))
        for label in ("注销", "退出登录", "账户退出", "关闭", "退出会议", "注销用户", "退出钉钉", "Sign out", "Log out",
                      "Exit account", "关闭账号", "退出\u202e", "Quit application", "退出\n"):
            self.assertFalse(fx.permitted(item, NS(kind="quit", node=1, revision=4, label=label), stats))
        for change in (dict(recognized=2),dict(eligible=0),dict(malformed=1),dict(state="ambiguous")):
            self.assertFalse(fx.permitted(item, choice, dict(stats, **change)))

    def test_changed_registry_refused(self):
        snap = (("shell",41),("source",),"peer",NS(name="飞书", menu="/Menu"),NS(kind="quit",node=7,revision=3,label="退出"))
        registry = NS(watcher=lambda:snap[:2], snapshot=lambda pid:snap,
                      menu_stats=dict(state="eligible", recognized=1, eligible=1, malformed=0))
        owners = lambda *args: ({61},1)
        fx.verify(registry,owners,61,{61:"app"},snap)
        for wrong in (({61},2),({62},1),(set(),0)):
            with self.assertRaises(RuntimeError):
                fx.verify(registry,lambda *args: wrong,61,{61:"app"},snap)
        registry.snapshot = lambda pid: snap[:4] + (NS(kind="quit",node=7,revision=4,label="退出"),)
        with self.assertRaises(RuntimeError):
            fx.verify(registry,owners,61,{61:"app"},snap)

    def navigate(self, log, validate, sample, wrong_pid=False, duplicate=False):
        snap = (("shell",41),("source",),"peer",NS(name="飞书"))
        quit_button = FakeNode("退出",log,pid=92 if wrong_pid else 41)
        row = FakeNode("",log,[FakeNode("飞书",log,kind="label"),FakeNode("菜单",log,kind="toggle"),
                               FakeNode("退出登录",log),quit_button],kind="box")
        group = FakeNode("后台应用（1）",log,[row, row] if duplicate else [row])
        shell = FakeNode("",log,[FakeNode("控制中心",log),group],kind="box")
        vendor = FakeNode("",log,[FakeNode("接受并登录",log,pid=92)],pid=92,kind="box")
        root = FakeNode("",log,[shell,vendor],kind="box")
        roles = NS(PASSWORD_TEXT="password", ENTRY="entry", TEXT="text", PUSH_BUTTON="button",
                   TOGGLE_BUTTON="toggle", LABEL="label")
        spi = NS(get_desktop=lambda _:root,Role=roles,StateType=NS(SHOWING=1,SENSITIVE=2))
        glib = NS(MainContext=NS(default=lambda:NS(iteration=lambda _:False)))
        clock = [0.]
        result = dict(steps=[], clean_samples=0, quiet_ms=0)
        with patch.dict(sys.modules,{"gi":NS(), "gi.repository":NS(Atspi=spi,GLib=glib)}), \
                patch.object(fx.time,"sleep",lambda delta:clock.__setitem__(0,clock[0]+delta)), \
                patch.object(fx.time,"monotonic",lambda:clock[0]):
            fx.submit(TRAY, snap, validate, sample, 22, result)
        return result

    def test_actual_navigation_helpers_on_synthetic_controls(self):
        log, checks = [], []
        result = self.navigate(log, lambda:checks.append(len(log)), lambda:(0,True))
        self.assertEqual(log, ["控制中心","后台应用（1）","菜单","退出"])
        self.assertEqual(checks, [0,0,1,2,3])
        self.assertEqual(result["result"],TRAY.SUCCESS)
        self.assertGreaterEqual(result["quiet_ms"],2000)
        for failure in ((1,True),(0,False)):
            self.assertNotEqual(self.navigate([],lambda:None, lambda:failure)["result"],TRAY.SUCCESS)

    def test_identity_and_ambiguous_rows_block_quit(self):
        for opts in (dict(wrong_pid=True),dict(duplicate=True)):
            log = []
            with self.assertRaises(TRAY.Stop):
                self.navigate(log, lambda:None, lambda:(0,True), **opts)
            self.assertNotIn("退出",log)
        log = []
        def validate():
            if len(log)==3:
                raise RuntimeError("changed")
        with self.assertRaises(RuntimeError):
            self.navigate(log,validate,lambda:(0,True))
        self.assertEqual(log,["控制中心","后台应用（1）","菜单"])

    def test_close_is_distinct_and_original_failure_stays_failed(self):
        valid = sample()
        self.assertTrue(fx.evidence(valid))
        for change in (dict(tray_gui_remaining=1),dict(tray_gui_registry_clear=False),dict(tray_gui_quiet_ms=1999),
                       dict(close_remaining=0),dict(exited_after_close=True),dict(renderer_unreadable=1),
                       dict(tray_gui_quit=False),dict(tray_gui_abnormal=True)):
            self.assertFalse(fx.evidence(dict(valid,**change)))
        report = {k:dict(operation_verified=True,normal_exit=False,renderer_verified=True,profile_verified=True,
                         tray_action_taken=True,tray_exit_verified=True,guest=valid) for k in cases.STEPS}
        report.update(app="feishu",feishu_gtk_quit=True,gui_prior=fx.PRIOR,archive_sha256=feishu_tray.ARCHIVE,
                      build_id=fx.BUILD,passed=False,release_hold=True,release_approved=False,
                      new_application_count=0,update_verified=False)
        self.assertEqual(host.conclude(report),"gui-exit-complete")
        self.assertFalse(report["passed"] or report["normal_exit"])
        self.assertTrue(report["tray_exit_passed"])
        for phase,key in (("reopen","operation_verified"),("remove","profile_verified"),
                          ("first","tray_action_taken"),("reopen","renderer_verified")):
            failed = copy.deepcopy(report)
            failed[phase][key] = False
            self.assertEqual(host.conclude(failed),"gui-exit-incomplete")
            self.assertFalse(failed["tray_exit_passed"] or failed["passed"])

    def test_nonzero_exit_classification_stays_private_and_never_passes(self):
        tracked={311:14892,419:19357}
        rows={311:(14892,b"Z",256),419:(19357,b"Z",15)}
        summary=fx.classify_abnormal(rows.get,tracked,311)
        self.assertEqual(summary,{"tray_gui_owner_nonzero":True,"tray_gui_child_signal":True})
        self.assertFalse(fx.evidence(dict(sample(),**summary)))
        rows={311:(14892,b"Z",9),419:(19357,b"Z",2<<8)}
        self.assertEqual(fx.classify_abnormal(rows.get,tracked,311),
                         {"tray_gui_owner_signal":True,"tray_gui_child_nonzero":True})
        unknown={"tray_gui_exit_not_attributed":True}
        for stat in ((14893,b"Z",11),(14892,b"Z",0),(14892,b"R",15)):
            self.assertEqual(fx.classify_abnormal(lambda _:stat,tracked,311),unknown)
        def missing(pid):
            raise ProcessLookupError()
        self.assertEqual(fx.classify_abnormal(missing,tracked,311),unknown)
        self.assertFalse(fx.evidence(dict(sample(),**unknown)))

    def test_no_invocation_outside_pinned_gtk_path(self):
        body = (HERE / "feishu_exit.py").read_text()
        for term in ("Event","subprocess","xdotool","wmctrl","os.kill","call_sync","dispatch(",".do_action("):
            self.assertNotIn(term,body)
        self.assertIn("action._navigate(",body)
        self.assertIn("registry.cleared(",body)
        ast.parse(body,feature_version=(3,6))
        ast.parse(Path(__file__).read_text(),feature_version=(3,6))


if __name__ == "__main__":
    unittest.main()
