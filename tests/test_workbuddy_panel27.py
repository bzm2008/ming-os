"""Only synthetic AT-SPI trees and sanitized observations; no live user sessions."""
from pathlib import Path
import sys
import runpy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/qa/workbuddy27"))
try:
    import buddy_settings as panel
finally:
    sys.path.pop(0)

TRAY = runpy.run_path(str(ROOT / "tools/qa/brands27/tray_action.py"))
ROLES = "LABEL MENU MENU_BAR TOOL_BAR MENU_ITEM ENTRY IMAGE PASSWORD_TEXT PUSH_BUTTON TEXT LINK DIALOG ALERT CHECK_BOX RADIO_BUTTON FRAME TOGGLE_BUTTON".split()
SPI = SimpleNamespace(Role=SimpleNamespace(**{k:k for k in ROLES}),
                      StateType=SimpleNamespace(SHOWING=1, SENSITIVE=2, MODAL=3, HAS_POPUP=4))


def item(role, title="", *children):
    x=Mock()
    x.get_name.return_value=title
    x.get_role.return_value=role
    x.get_state_set.return_value.contains.side_effect=lambda i: i in (1, 2)
    x.get_process_id.return_value=92
    x.get_child_count.return_value=len(children)
    x.get_child_at_index.side_effect=lambda i: children[i]
    iface=x.get_action_iface.return_value
    iface.get_n_actions.return_value=1
    iface.get_action_name.return_value="click"
    iface.do_action.return_value=True
    return x


def empty():
    return dict(state="inaccessible", steps=["cold-owner"], samples=[], safe_return=True, renderer_verified=False)


def measured():
    state=dict.fromkeys(TRAY["ROLE_COUNTS"],0)
    state.update(owner=1,renderer=1,renderer_both=1,filtered=1,no_new_privs=1,both=1,total=2,inspected=2)
    isolation=dict.fromkeys(TRAY["PASSIVE_COUNTS"],0)
    isolation.update(tree_incomplete=False,renderer_tasks_all_both=1)
    return dict(processes=state, isolation=isolation, state="observed",elapsed_ms=2000)


class WorkBuddySettings(unittest.TestCase):
    def test_unique_menu_ancestry(self):
        leaf = item("MENU_ITEM", "设置")
        menu = item("MENU", "帮助", leaf)
        app = item("FRAME","WorkBuddy",item("MENU_BAR","",menu))
        self.assertEqual(panel.scan(SPI, app, 92, float("inf")), ([menu],[leaf],[]))
        self.assertEqual(panel.scan(SPI, item("FRAME","",menu,leaf), 92, float("inf")), ([],[],[]))
        other = item("MENU","Help")
        with self.assertRaises(panel.Hold):
            panel.scan(SPI, item("MENU_BAR","",menu,other), 92, float("inf"))
        leaf.get_process_id.return_value=84
        with self.assertRaises(panel.Hold):
            panel.scan(SPI, app, 92, float("inf"))

    def test_toolbar_only_if_popup_and_recheck(self):
        plain=item("PUSH_BUTTON","帮助")
        app=item("TOOL_BAR","",plain)
        counts=dict.fromkeys(panel.COUNTS,0)
        self.assertEqual(panel.scan(SPI,app,92,float("inf"),counts=counts),([],[],[]))
        self.assertEqual((counts["toolbar"],counts["buttons"],counts["help_labels"],counts["eligible_help"]),(1,1,1,0))
        with self.assertRaises(panel.Hold):
            panel.activate(plain,SPI,92,"menu",lambda:None)
        self.assertTrue(panel.checked(dict(empty(),visible=counts),TRAY))
        for delta in ({"extra":"x"},{"buttons":False},{"toolbar":500},{"eligible_help":2}):
            with self.assertRaises(panel.Hold):
                panel.checked(dict(empty(),visible=dict(counts,**delta)),TRAY)
        plain.get_state_set.return_value.contains.side_effect=lambda x:x in (1,2,4)
        self.assertEqual(panel.scan(SPI,app,92,float("inf"))[0],[plain])
        plain.get_state_set.return_value.contains.side_effect=lambda x:x in (1,2)
        with self.assertRaises(panel.Hold):
            panel.activate(plain,SPI,92,"menu",lambda:None)
        plain.get_action_iface.return_value.do_action.assert_not_called()

    def test_refuses_modal_consent_and_never_reads_entry_or_link(self):
        for node in (item("CHECK_BOX"), item("DIALOG"), item("ALERT"), item("PUSH_BUTTON","同意并开启"),
                     item("LABEL","我已阅读并接受用户协议"),item("LABEL","Privacy agreement")):
            with self.assertRaises(panel.Hold):
                panel.scan(SPI, node, 92, float("inf"))
            node.get_action_iface.return_value.do_action.assert_not_called()
        for role in ("PASSWORD_TEXT","ENTRY","TEXT","IMAGE","LINK"):
            node=item(role)
            panel.scan(SPI, node, 92, float("inf"))
            node.get_name.assert_not_called()
        with self.assertRaises(panel.Hold):
            panel.scan(SPI, item("FRAME"), 92, 0)

    def test_no_generic_action_or_keyboard_fallback(self):
        for label in ("退出","授权","网络代理","获取帮助","关于","账号设置","登录","恢复默认","确定","检查更新"):
            node=item("MENU_ITEM",label)
            with self.assertRaises(panel.Hold):
                panel.activate(node, SPI, 92, "settings", lambda:None)
            node.get_action_iface.return_value.do_action.assert_not_called()
        for attr, val in (("get_process_id",93),("get_role","LABEL"),("get_name","帮助")):
            node=item("MENU_ITEM","Settings")
            getattr(node,attr).return_value=val
            with self.assertRaises(panel.Hold):
                panel.activate(node,SPI,92,"settings",lambda:None)
            node.get_action_iface.return_value.do_action.assert_not_called()
        node=item("MENU_ITEM","设置")
        node.get_action_iface.return_value.get_n_actions.return_value=2
        with self.assertRaises(panel.Hold):
            panel.activate(node,SPI,92,"settings",lambda:None)
        node.get_action_iface.return_value.do_action.assert_not_called()
        ok=item("MENU_ITEM","设置")
        panel.activate(ok,SPI,92,"settings",lambda:None)
        ok.get_action_iface.return_value.do_action.assert_called_once_with(0)

    def test_strict_host_rejects_unknown_results(self):
        self.assertEqual(panel.checked(empty(), TRAY),empty())
        for delta in (dict(title="free text"),dict(steps=["settings"]),dict(samples=[measured()]),
                      dict(state="settings-checked"),dict(renderer_verified=True),dict(safe_return=1),
                      dict(state="unknown"),dict(steps=list(panel.STEPS[:3]))):
            with self.assertRaises(panel.Hold):
                panel.checked(dict(empty(),**delta),TRAY)

    def test_zero_or_unattributed_processes_cannot_prove_browser_isolation(self):
        row=measured()
        good=dict(empty(),state="settings-checked",steps=list(panel.STEPS),samples=[row,dict(measured(),elapsed_ms=3200)],renderer_verified=True)
        self.assertEqual(panel.checked(good,TRAY),good)
        for field,key in (("isolation","tree_incomplete"), ("isolation","unattributed_descendants"),
                          ("processes","sandbox_off"), ("processes","incomplete_threads")):
            current=dict(measured(),elapsed_ms=3200)
            current[field][key]=True if key=="tree_incomplete" else 1
            with self.assertRaises(panel.Hold):
                panel.checked(dict(good,samples=[row,current]),TRAY)
        row["processes"].update(renderer=0,renderer_both=0,zygote=1)
        row["isolation"]["renderer_tasks_all_both"]=0
        with self.assertRaises(panel.Hold):
            panel.checked(good, TRAY)
        self.assertFalse(panel.checked(dict(good,renderer_verified=False),TRAY)["renderer_verified"])
