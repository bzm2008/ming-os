"""No GI, desktop or bus needed. Run with python3 -B desktop/shell/tests/test_tray27.py."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ming_shell import tray27 as sni


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.source = sni.peer(":1.26", "org.example.App")
        self.uid = 1000
        self.owner = self.source.owner
        self.props = {"Id": "chrome_status_icon_1", "Title": "", "ToolTip": "合成应用",
                      "ItemIsMenu": False, "Menu": "/org/chromium/DbusMenu"}
        self.menu = (3, [(5, {"label": "退出"}, 0)])
        self.requests = []
        self.item = self.run_task(sni.inspect(self.source))
        self.quit, = self.run_task(sni.menu_actions(self.source, self.item))
        self.requests.clear()

    def run_task(self, task):
        reply = None
        while True:
            try:
                request = task.send(reply)
            except StopIteration as result:
                return result.value
            self.requests.append(request)
            destination, path, interface, method, signature, args, result = request
            self.assertIn(destination, (sni.BUS, self.source.owner))
            if destination == sni.BUS:
                self.assertEqual((path, interface), (sni.BUS_PATH, sni.BUS))
                reply = {"GetConnectionUnixUser": self.uid, "GetNameOwner": self.owner}[method]
            elif method == "Get":
                self.assertEqual(args[0], sni.ITEM)
                self.assertNotIn(args[1], ("IconName", "IconThemePath", "IconPixmap"))
                reply = self.props.get(args[1])
            elif method == "GetLayout":
                self.assertEqual(args, (0, 1, list(sni.FIELDS)))
                reply = self.menu
            else:
                self.assertIn(method, ("Activate", "Event"))
                reply = True

    def invoke(self, choice, allowed=lambda: True):
        self.requests.clear()
        result = self.run_task(sni.dispatch(self.source, 1000, self.item, choice, allowed))
        self.assertEqual(sum(r[3] in ("Event", "Activate") for r in self.requests), int(result))
        return result

    def test_service_and_path_registration(self):
        self.assertEqual(self.source, sni.Peer(":1.26", "org.example.App", "/StatusNotifierItem"))
        self.assertEqual(sni.peer(":1.26", "/Test/1"), sni.Peer(":1.26", ":1.26", "/Test/1"))
        self.assertEqual(sni.peer(":1.26", ":1.26").path, "/StatusNotifierItem")
        for value in ("", ":1.2", "name", "file:///etc", "/a/../b", "org.bad/quit",
                      "https://invalid", "/foo bar", "/a//b", "/a/", "/", "x" * 300, None):
            self.assertIsNone(sni.peer(":1.26", value), value)
        self.assertIsNone(sni.peer("org.fake.Alias", "/Item"))

    def test_display_only_sanitized_fields(self):
        self.assertEqual(self.item.name, "合成应用")
        for value in ("<b>播放</b>", "file:///tmp", "bad\nname", "a\u202eexe", "env $USER",
                      "https://example.com", "../apps", "x" * 65, "", [], 37):
            self.props.update(Title=value, ToolTip=value, Menu=value, ItemIsMenu="false")
            item = self.run_task(sni.inspect(self.source))
            self.assertEqual(item, sni.Item(self.item.identity, self.item.identity, False, ""))
        self.props["Id"] = "../../bad"
        self.assertIsNone(self.run_task(sni.inspect(self.source)))

    def test_never_guess_menu_semantics(self):
        for label in ("_Quit", "退出", "Quit", "Exit", "退出(&Q)"):
            self.assertEqual(sni.actions(7, [(2, {"label": label}, 0)])[0].kind, "quit")
        for label in ("Quit meeting", "退出 会议", "退出登录", "Exit\n", "退出\t(Q)", "注销", "关闭", "卸载", "停用保护并退出", "退出\u202e",
                      "q_uit", "退出 <b>", "登录", "https://invalid", "权限设置", "$(exit)", 42, None):
            self.assertFalse(sni.actions(7, [(2, {"label": label}, 0)]), label)
        for extra in ({"enabled": False}, {"enabled": 1}, {"visible": False}, {"type": "separator"},
                      {"toggle-type": "checkmark"}, {"children-display": "submenu"}, {"exec": "exit"}):
            self.assertFalse(sni.actions(1, [(7, dict(extra, label="退出"), 0)]))
        self.assertFalse(sni.actions(1, [(5, {"label": "退出"}, 1)]))
        self.assertFalse(sni.actions(1, [(5, {"label": "退出"}, 0), (6, {"label": "Quit"}, 0)]))
        self.assertFalse(sni.actions(1, [(5, {"label": "退出"}, 0), (5, {"label": "登录"}, 0)]))
        self.assertFalse(sni.actions(1, [(1, {"label": "退出"}, 0)] +
                                    [(i + 2, {}, 0) for i in range(sni.MAX_NODES)]))

    def test_notegen_menu_requires_same_exact_application(self):
        for name in ("Note Gen", "note_gen", "note-gen-beta", "notegen.ink", "Vibe", "WorkBuddy"):
            item = sni.Item("NoteGen", name, True, "/Menu")
            self.assertFalse(sni.actions(8, [(2, {"label": "退出 NoteGen"}, 0)], item))
        item = sni.Item("tauri", "NoteGen", True, "/Menu")
        for label in ("退出 NoteGen 同步", "退出 NoteGen登录", "Quit NoteGen!", "退出 Vibe",
                      "退出 WorkBuddy", "退出 note-gen", "Quit NoteGen\n"):
            self.assertFalse(sni.actions(8, [(2, {"label":label}, 0)], item))

    def test_qualified_quit_is_bound_to_exact_item_and_revalidated(self):
        for name,label in (("WorkBuddy","退出 WorkBuddy"), ("WorkBuddy","Exit WorkBuddy"),
                           ("飞书","退出飞书"),("钉钉","退出 钉钉"),
                           ("NoteGen", "退出 NoteGen"), ("note-gen", "Quit NoteGen")):
            self.props["ToolTip"] = name
            self.item = self.run_task(sni.inspect(self.source))
            self.menu = (10, [(4, {"label":label}, 0)])
            action, = self.run_task(sni.menu_actions(self.source,self.item))
            self.assertEqual(action.kind,"quit")
            self.assertTrue(self.invoke(action))
            self.props["ToolTip"]="Other"
            self.assertFalse(self.invoke(action))
            other=self.run_task(sni.inspect(self.source))
            self.assertFalse(self.run_task(sni.menu_actions(self.source, other)))
            self.assertFalse(sni.actions(10,self.menu[1]))
            for bad in (label+" 登录",label+"\n",label+" 会议","退出登录","退出 WorkBuddy 账号"):
                self.assertFalse(sni.actions(10,[(4,{"label":bad},0)],self.item))
            for attr in ({"visible":False},{"enabled":False},{"children-display":"submenu"}):
                self.assertFalse(sni.actions(10,[(4,dict(attr,label=label),0)],self.item))
            self.assertFalse(sni.actions(10,[(4,{"label":label},0),(5,{"label":"退出"},0)],self.item))

    def test_fixed_destinations_and_events(self):
        self.assertTrue(self.invoke(None))
        self.assertEqual(self.requests[-1], (":1.26", "/StatusNotifierItem", sni.ITEM, "Activate",
                                             "(ii)", (0, 0), "()"))
        self.assertTrue(self.invoke(self.quit))
        self.assertEqual(self.requests[-1], (":1.26", self.item.menu, sni.MENU, "Event",
                                             "(isvu)", (5, "clicked", 0, 0), "()"))
        self.assertEqual(sum(r[3] == "GetConnectionUnixUser" for r in self.requests), 2)
        self.assertEqual(sum(r[3] == "GetNameOwner" for r in self.requests), 2)

    def test_wrong_owner_uid_lock_or_stale_widget(self):
        self.uid = 1001
        self.assertFalse(self.invoke(self.quit))
        self.assertEqual([r[3] for r in self.requests], ["GetConnectionUnixUser"])
        self.uid, self.owner = 1000, ":1.91"
        self.assertFalse(self.invoke(None))
        self.assertTrue(all(r[0] == sni.BUS for r in self.requests))
        self.owner = self.source.owner
        self.assertFalse(self.invoke(None, lambda: False))
        self.assertFalse(self.requests)
        self.assertFalse(self.invoke(self.quit, iter((True, False)).__next__))

    def test_path_reuse_and_menu_changes_fail_closed(self):
        for key, value in (("Id", "Other"), ("Title", "Other"), ("Menu", "/Else"), ("ItemIsMenu", True)):
            old = self.props[key]
            self.props[key] = value
            self.assertFalse(self.invoke(self.quit))
            self.props[key] = old
        for menu in ((4, self.menu[1]), (3, [(2, {"label": "退出"}, 0)]),
                     (3, [(5, {"label": "退出登录"}, 0)]), (3, [(5, {"label": "Quit"}, 0)]),
                     (3, [(5, {"label": "退出", "visible": False}, 0)]), None):
            self.menu = menu
            self.assertFalse(self.invoke(self.quit))

    def test_menu_only_never_calls_activate(self):
        self.props["ItemIsMenu"] = True
        self.item = self.run_task(sni.inspect(self.source))
        self.assertFalse(self.invoke(None))
        self.menu = (7, [(6, {"label": "打开"}, 0)])
        opened, = self.run_task(sni.menu_actions(self.source, self.item))
        self.assertTrue(self.invoke(opened))
        self.assertEqual(self.requests[-1][3], "Event")


if __name__ == "__main__":
    unittest.main()
