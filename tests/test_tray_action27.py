"""Synthetic QA checks only. No X11, real process, network or credentials."""
import ast
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {name: mod}):
        spec.loader.exec_module(mod)
    return mod


qa = load("tray_action", "tools/qa/brands27/tray_action.py")
sni = load("tray_policy", "desktop/shell/ming_shell/tray27.py")


def residence():
    return dict(tracked_before=4, package_processes=4, same_window_owner=True, owner_has_sni=True,
                watcher="registered-host", sni_owners=1, sni_items=1, unconfirmed_processes=0,
                fatal_signal_exits=0, other_signal_exits=0, nonzero_exits=0)


def evidence():
    return dict(steps=list(qa.STEPS), result=qa.SUCCESS, clean_samples=8, quiet_ms=2240,
                registry_clear=True, remaining=0)


class FakeRegistry(qa.Registry):
    def __init__(self):
        self.sni = sni
        self.wire = SimpleNamespace(_decode=lambda value, request: value)
        self.GLib = SimpleNamespace(Error=ValueError)
        self.records = ("org.example.Work/StatusNotifierItem", ":1.42/other")
        self.peers = {"org.example.Work": (":1.41", 41), ":1.42": (":1.42", 42)}
        self.requests = []
        self.title = "WorkBuddy"
        self.menu = [(1, {"label": "退出登录"}, 0), (3, {"label": "退出"}, 0)]
        self.version = 7

    def watcher(self):
        return (":1.30", 30, 151), self.records

    def resolve(self, service):
        return self.peers[service]

    def _read(self, *request):
        self.requests.append(request)
        if request[3] == "GetLayout":
            return self.version, self.menu
        if request[3] == "Get":
            return {"Title": "", "ToolTip": self.title, "Id": "chrome_status_icon_1",
                    "ItemIsMenu": False, "Menu": "/org/chromium/DbusMenu"}[request[5][1]]
        raise AssertionError("unexpected request")


class Node:
    def __init__(self, name, role="button", pid=30, description="", action="click"):
        self.name, self.role, self.pid = name, role, pid
        self.description, self.action = description, action
        self.children = []
        self.count = 0
        self.showing = self.sensitive = True

    def add(self, *children):
        for child in children:
            child.parent = self
            self.children.append(child)
        return self

    def get_state_set(self):
        return SimpleNamespace(contains=lambda key: getattr(self, key))

    def do_action(self, index):
        assert index == 0
        self.count += 1
        return True

    def get_name(self): return self.name
    def get_role(self): return self.role
    def get_parent(self): return self.parent
    def get_child_count(self): return len(self.children)
    def get_child_at_index(self, i): return self.children[i]
    def get_description(self): return self.description
    def get_process_id(self): return self.pid
    def get_action_iface(self): return self
    def get_action_name(self, index): return self.action
    def get_n_actions(self): return 1
    def clear_cache(self): pass


def environment():
    center = Node("12:30", description="控制中心")
    expand = Node("后台应用（2）", action="activate")
    menu, quit_button = Node("菜单", "toggle"), Node("退出")
    row = Node("", "panel").add(Node("WorkBuddy", "label"), Node("", "panel").add(menu),
                                 Node("", "panel").add(quit_button))
    unrelated = Node("", "panel").add(Node("输入法", "label"), Node("菜单"), Node("退出"))
    expand.add(unrelated, row)
    app = Node("", "app").add(center, expand)
    other = Node("WorkBuddy", "app", pid=41).add(Node("退出", pid=41))
    other.get_child_at_index = Mock(side_effect=AssertionError("vendor UI was inspected"))
    desktop = Node("", "desktop").add(app, other)
    spi = SimpleNamespace(get_desktop=lambda *_: desktop,
                          Role=SimpleNamespace(PASSWORD_TEXT="password", ENTRY="entry", TEXT="text",
                                               LABEL="label", PUSH_BUTTON="button", TOGGLE_BUTTON="toggle"),
                          StateType=SimpleNamespace(SHOWING="showing", SENSITIVE="sensitive"))
    return spi, (center, expand, menu, quit_button), unrelated


class TestTrayAction(unittest.TestCase):
    def test_only_unambiguous_same_process_sni_menus(self):
        registry = FakeRegistry()
        shell, identifiers, source, item, action = registry.snapshot(41)
        self.assertEqual((shell[1], len(identifiers), source.owner, item.name, action.node),
                         (30, 2, ":1.41", "WorkBuddy", 3))
        self.assertTrue(all(r[0] == ":1.41" and r[3] in ("Get", "GetLayout") for r in registry.requests))
        self.assertEqual(registry.requests[-1][5][:2], (0, 1))
        registry.peers[":1.42"] = (":1.42", 41)
        with self.assertRaisesRegex(qa.Stop, "registry"):
            registry.snapshot(41)
        registry.peers["org.example.Work"] = (":1.41", 43)
        with self.assertRaisesRegex(qa.Stop, "registry"):
            registry.snapshot(99)

    def test_duplicate_hidden_or_destructive_actions_never_qualify(self):
        registry = FakeRegistry()
        for menu in ([], [(5, {"label": "退出登录"}, 0)], [(5, {"label": "卸载"}, 0)],
                     [(5, {"label": "退出", "visible": False}, 0)],
                     [(5, {"label": "退出", "enabled": False}, 0)],
                     [(5, {"label": "退出"}, 1)], [(5, {"label": "退出"}, 0), (6, {"label": "Quit"}, 0)]):
            registry.menu = menu
            with self.assertRaisesRegex(qa.Stop, "no-quit"):
                registry.snapshot(41)
        with self.assertRaisesRegex(qa.Stop, "identity"):
            qa.Registry._read(registry, ":1.41", "/menu", sni.MENU, "Event", "()", (), "()")

    def test_mismatched_bus_uid_and_stale_owner_rejected(self):
        registry = FakeRegistry()
        registry.lookup = Mock(side_effect=[":1.41", 1005])
        with patch.object(qa.os, "getuid", return_value=1002), self.assertRaisesRegex(qa.Stop, "identity"):
            qa.Registry.resolve(registry, "org.example.Work")
        registry.resolve = Mock(side_effect=[(":1.41", 41), (":1.42", 42), (":1.43", 41)])
        with self.assertRaisesRegex(qa.Stop, "changed"):
            registry.snapshot(41)

    def test_only_matching_shell_row_receives_each_action_once(self):
        for stale in (False, True):
            spi, buttons, other = environment()
            repo = ModuleType("gi.repository")
            repo.Atspi = spi
            context = SimpleNamespace(iteration=lambda *_: False)
            repo.GLib = SimpleNamespace(MainContext=SimpleNamespace(default=lambda: context))
            record = {"steps": ["verified"]}
            registry = FakeRegistry()
            snapshot = registry.snapshot(41)

            def validate():
                if stale and record["steps"][-1] == "menu":
                    registry.version += 1
                qa.require(snapshot == registry.snapshot(41), "changed")

            modules = {"gi": ModuleType("gi"), "gi.repository": repo}
            with patch.dict(sys.modules, modules), patch.object(qa.time, "sleep"):
                if stale:
                    with self.assertRaisesRegex(qa.Stop, "changed"):
                        qa._navigate(snapshot, record, validate, float("inf"))
                else:
                    qa._navigate(snapshot, record, validate, float("inf"))
            self.assertEqual(record["steps"], qa.STEPS[:-1] if stale else qa.STEPS)
            self.assertEqual([n.count for n in buttons], [1, 1, 1, int(not stale)])
            self.assertFalse(any(n.count for n in other.children))

    def test_changed_hidden_or_untrusted_control_never_receives_action(self):
        spi, buttons, other = environment()
        button = buttons[-1]
        for key, bad in (("pid", 41), ("showing", False), ("sensitive", False),
                         ("name", "退出登录"), ("role", "toggle"), ("action", "open")):
            with patch.object(button, key, bad), self.assertRaises(qa.Stop):
                qa._press(button, spi, 30, "quit", "退出")
        with patch.object(button, "name", "同意"), self.assertRaisesRegex(qa.Stop, "refused"):
            qa._press(button, spi, 30, "quit", "同意")
        self.assertEqual(button.count, 0)
        other.children[0].name = "WorkBuddy"
        with self.assertRaisesRegex(qa.Stop, "ambiguous"):
            qa._row(buttons[1], spi, "WorkBuddy", float("inf"))

    def test_disappearance_requires_a_sustained_clean_interval(self):
        for initial, steady, success in (([(0, True), (1, True), (0, False)], (0, True), True),
                                         ([(0, True)], (1, True), False),
                                         ([(0, True)], (0, False), False)):
            clock = [1.]
            watch = SimpleNamespace(monotonic=lambda: clock[0],
                                    sleep=lambda x: clock.__setitem__(0, clock[0] + x))
            record = evidence()
            record.update(clean_samples=0, quiet_ms=0)
            with patch.object(qa, "time", watch):
                record["result"] = qa._observe(record, lambda: initial.pop(0) if initial else steady, 11.)
            self.assertEqual(record["result"] == qa.SUCCESS, success)
            self.assertEqual(qa.checked(record, residence(), 4), record)
            if success:
                self.assertGreaterEqual(clock[0], 3.96)

    def test_never_certify_a_zombie_or_reused_process(self):
        with patch.object(qa, "_proc", return_value=(30, b"Z", 0)):
            self.assertEqual(qa._tree({3: 30}, {}), 1)
        for raw in ((30, b"Z", 11), (31, b"S", 0)):
            with patch.object(qa, "_proc", return_value=raw), self.assertRaises(qa.Stop):
                qa._tree({3: 30}, {})
        with patch.object(qa, "_proc", side_effect=FileNotFoundError):
            self.assertEqual(qa._tree({3: 30}, {}), 0)

    def test_closed_evidence_rejects_misleading_pass_and_private_fields(self):
        self.assertEqual(evidence(), qa.checked(evidence(), residence(), 4))
        for change in ({"steps": ["quit"]}, {"steps": qa.STEPS[:-1]}, {"steps": qa.STEPS + ["quit"]},
                       {"registry_clear": False}, {"quiet_ms": 1999}, {"remaining": 1}, {"remaining": False},
                       {"clean_samples": 2}, {"log": "not allowed"}, {"result": "arbitrary"}):
            with self.assertRaises(ValueError):
                qa.checked(dict(evidence(), **change), residence(), 4)
        for change in ({"owner_has_sni": False}, {"sni_items": 2}, {"same_window_owner": False},
                       {"unconfirmed_processes": 1}, {"watcher": "no-host"}, {"fatal_signal_exits": 1}):
            with self.assertRaises(ValueError):
                qa.checked(evidence(), dict(residence(), **change), 4)
        with patch.object(qa, "_guard", side_effect=RuntimeError("sensitive exception content")):
            result = qa.exercise(None, None, None)
        self.assertNotIn("sensitive", json.dumps(result))
        self.assertFalse(qa.checked(result, residence(), 4)["steps"])

    def test_guest_exercise_never_changes_preexisting_close_evidence(self):
        before = {41: (90, qa.MAIN)}
        probe = SimpleNamespace(residence=SimpleNamespace(before=before, owner=41), owned={qa.MAIN},
                                running=lambda: {41: qa.MAIN}, bus=None, require_offline=Mock(),
                                data={"close_remaining": 4, "residence": residence()})
        pristine = json.dumps(probe.data)
        owner = {"session": lambda *_: (None, False), "focused_agent": lambda: None}
        module = {"_processes": lambda *_: (before, 0, 0)}
        registry = FakeRegistry()
        registry.bus = Mock()
        registry.cleared = lambda *_: True
        clock = [10.]
        watch = SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda n: clock.__setitem__(0, clock[0] + n))
        spi, buttons, _ = environment()
        repo = ModuleType("gi.repository")
        repo.Atspi = spi
        context = SimpleNamespace(iteration=lambda *_: False)
        repo.GLib = SimpleNamespace(MainContext=SimpleNamespace(default=lambda: context))
        with patch.dict(sys.modules, {"gi": ModuleType("gi"), "gi.repository": repo}), \
                patch.object(qa, "_guard", return_value=(module, sni, None)), \
                patch.object(qa, "Registry", return_value=registry), patch.object(qa, "time", watch), \
                patch.object(qa, "_process_row", side_effect=OSError), \
                patch.object(Path, "samefile", return_value=True), \
                patch.object(qa, "_tree", side_effect=lambda *_: int(not buttons[-1].count)):
            row = qa.exercise(probe, {}, owner)
        self.assertEqual(row["result"], qa.SUCCESS)
        self.assertEqual(qa.checked(row, residence(), 4), row)
        self.assertEqual([n.count for n in buttons], [1, 1, 1, 1])
        self.assertEqual(json.dumps(probe.data), pristine)
        registry.bus.close_sync.assert_called_once_with(None)
        self.assertGreater(probe.require_offline.call_count, 5)

    def test_brand_quit_labels_bind_the_visible_sender(self):
        for label in ("退出 WorkBuddy","退出WorkBuddy","Exit WorkBuddy","Quit WorkBuddy"):
            registry=FakeRegistry()
            registry.menu=[(3, {"label":label}, 0)]
            self.assertEqual(registry.snapshot(41)[-1].kind,"quit")
            self.assertEqual(registry.menu_stats["state"],"eligible")
            self.assertNotIn("WorkBuddy",json.dumps(registry.menu_stats))
            registry.title="Other"
            with self.assertRaisesRegex(qa.Stop,"no-quit"):
                registry.snapshot(41)

    def test_no_quit_preserves_the_diagnostic_reason_without_text(self):
        cases = (
            ("empty", []),
            ("invalid-ids", [(4, {"label": "退出"}, 0), (4, {"label": "打开"}, 0)]),
            ("unreadable-fields", [(1, None, 0)]),
            ("ambiguous", [(1, {"label": "退出"}, 0), (2, {"label": "_Quit"}, 0)]),
            ("submenu-only", [(1, {"label": "菜单", "children-display": "submenu"}, 0)]),
            ("blocked", [(1, {"label": "退出", "enabled": False}, 0)]),
            ("blocked", [(1, {"label": "退出", "visible": False}, 0)]),
            ("blocked", [(1, {"label": "退出", "toggle-type": "checkmark"}, 0)]),
            ("unrecognized-label", [(1, {"label": "退出 WorkBuddy"}, 0)]),
            ("unrecognized-label", [(1, {"label": "退出私人会话"}, 0)]),
            ("no-match", [(1, {"label": "关闭窗口"}, 0), (2, {"label": "退出登录"}, 0)]),
        )
        for reason, nodes in cases:
            registry = FakeRegistry()
            registry.menu = nodes
            registry.title = "Other"
            with self.subTest(reason=reason), self.assertRaisesRegex(qa.Stop, "no-quit"):
                registry.snapshot(41)
            self.assertEqual(registry.menu_stats["state"], reason)
            report = json.dumps(registry.menu_stats, ensure_ascii=False)
            self.assertNotIn("WorkBuddy", report)
            self.assertNotIn("退出", report)
            self.assertNotIn("私人", report)
        self.assertEqual(registry.menu_stats["logout"], 1)
        self.assertEqual(registry.menu_stats["close"], 1)

    def test_no_menu_and_read_failure_are_distinct(self):
        registry = FakeRegistry()
        read = registry._read
        registry._read = lambda *r: "/" if r[5][1] == "Menu" else read(*r)
        with self.assertRaisesRegex(qa.Stop, "item"):
            registry.snapshot(41)
        self.assertEqual(registry.menu_stats["state"], "no-menu")
        registry._read = lambda *r: None if r[5][1] == "Menu" else read(*r)
        with self.assertRaisesRegex(qa.Stop, "item"):
            registry.snapshot(41)
        self.assertEqual(registry.menu_stats["state"], "menu-unreadable")
        gio = SimpleNamespace(io_error_quark=lambda: 5, IOErrorEnum=SimpleNamespace(TIMED_OUT=1),
                              DBusError=SimpleNamespace(get_remote_error=lambda err: err.remote))
        for timeout, remote, expected in ((True, None, "layout-timeout"),
                                          (False, "org.freedesktop.DBus.Error.UnknownMethod", "layout-unsupported"),
                                          (False, "secret", "layout-unavailable")):
            error = SimpleNamespace(matches=lambda *_: timeout, remote=remote)
            self.assertEqual(qa._layout_error(gio, error), expected)

    def test_layout_root_rejections_are_distinct(self):
        for root_id, size, fields, expected in (
                (9, 1, {}, "invalid-root"), (0, 60, {}, "node-limit"),
                (0, 1, None, "unreadable-fields"), (0, 2, {"enabled": False}, "root-disabled"),
                (0, 3, {"visible": False}, "root-hidden"), (0, 1, {}, "invalid-structure")):
            value = Mock()
            root = value.get_child_value.return_value
            root.get_child_value.return_value.get_int32.return_value = root_id
            root.get_child_value.return_value.n_children.return_value = size
            wire = SimpleNamespace(_fields=lambda _: fields)
            self.assertEqual(qa._layout_failure(wire, value, 48), expected)

    def test_process_hints_are_not_treated_as_renderer_identity(self):
        status = {b"Name": b"WorkBuddy", b"NoNewPrivs": b"1", b"Seccomp": b"2", b"NSpid": b"11 12"}
        command = b"app\0--type=zygote\0--secret=private\0"
        hinted = qa._role(False, command, status, [b"WebContents", b"CrRendererMain", b"Compositor"])
        self.assertEqual(hinted["role"], "zygote")
        self.assertTrue(hinted["named_both"] and hinted["name_only"])
        self.assertFalse(hinted["renderer_both"])
        self.assertNotIn("private", json.dumps(hinted))
        rendered = qa._role(False, b"exe --type=renderer --renderer-client-id=34", status, [])
        self.assertTrue(rendered["renderer_both"] and rendered["renderer_id_switch"])
        self.assertTrue(rendered["flattened_renderer"])
        off = qa._role(False, b"exe\0--type=renderer\0--no-sandbox", status, [])
        self.assertTrue(off["sandbox_off"])
        self.assertFalse(off["renderer_both"])
        self.assertEqual(qa._role(False, b"exe\0--url=--type=renderer", status, [])["role"], "other")
        self.assertEqual(qa._role(False, b"exe --type=zygote --type=renderer", status, [])["role"], "other_type")

    def test_diagnostics_only_include_counts_and_closed_enums(self):
        before = {k: (90, qa.MAIN) for k in (41, 42, 43, 44)}
        original = SimpleNamespace(before=before, owner=41)
        status = {b"NoNewPrivs": b"1", b"Seccomp": b"2"}

        def sample(pid, *_):
            if pid == 44:
                raise PermissionError("do not repeat secrets")
            cmd = b"--type=zygote" if pid == 42 else b"unknown"
            return pid - 1, qa._role(pid == 41, cmd, status, [b"WebContents"] if pid == 43 else [])

        with patch.object(qa, "_process_row", side_effect=sample):
            data = qa._diagnose(FakeRegistry(), before, original, 4)
        processes = data["processes"]
        self.assertEqual(processes["zygote_children"], 1)
        self.assertEqual(processes["webcontents_thread"], 1)
        self.assertEqual(processes["renderer"], 0)
        self.assertEqual(processes["unavailable"], 1)
        self.assertEqual(data["menu"]["state"], "eligible")
        row = dict(evidence(), diagnostics={"visible": data, "resident": data})
        self.assertEqual(qa.checked(row, residence(), 4), row)
        for part, change in (("menu", {"state": "secret"}), ("menu", {"nodes": 99}),
                             ("menu", {"labels": "private"}), ("menu", {"eligible": 0}),
                             ("processes", {"filtered": True}), ("processes", {"total": 6}),
                             ("processes", {"renderer": 4}), ("processes", {"pid": 123})):
            with patch.dict(data[part], change), self.assertRaises(ValueError):
                qa.checked(row, residence(), 4)
        self.assertNotIn("secret", json.dumps(row))

    def test_no_quit_both_phases_never_navigate_or_leak(self):
        before = {k: (90, qa.MAIN) for k in (41, 42, 43, 44)}
        probe = SimpleNamespace(residence=SimpleNamespace(before=before, owner=41), owned={qa.MAIN},
                                running=lambda: {pid: qa.MAIN for pid in before}, bus=None, require_offline=Mock(),
                                data={"close_remaining": 4, "residence": residence()})
        owner = {"session": lambda *_: (None, False), "focused_agent": lambda: None}
        module = {"_processes": lambda *_: (before, 0, 0)}
        registry = FakeRegistry()
        registry.bus = Mock()
        registry.title = "Other"
        registry.menu = [(2, {"label": "退出 WorkBuddy"}, 0)]
        with patch.object(qa, "_guard", return_value=(module, sni, None)), \
                patch.object(qa, "Registry", return_value=registry), \
                patch.object(qa, "_process_row", side_effect=PermissionError), \
                patch.object(Path, "samefile", return_value=True), \
                patch.object(qa, "_tree", return_value=4), patch.object(qa, "_navigate") as nav:
            probe.tray_visible = qa.observe_visible(probe, {}, owner)
            registry.menu = []
            row = qa.exercise(probe, {}, owner)
        nav.assert_not_called()
        self.assertEqual(qa.checked(row, residence(), 4), row)
        self.assertEqual(row["result"], "no-quit")
        self.assertEqual(row["steps"], [])
        self.assertEqual(row["diagnostics"]["visible"]["menu"]["branded"], 1)
        self.assertEqual(row["diagnostics"]["resident"]["menu"]["state"], "empty")
        self.assertNotIn("WorkBuddy", json.dumps(row))
        self.assertLess(len(json.dumps(row)), 3300)

    def test_uid_and_birth_must_match_before_reading_process_arguments(self):
        path = Mock()
        path.__truediv__ = Mock(return_value=path)
        path.samefile.return_value = True
        path.read_bytes.return_value = b"Uid:\t999\t999\t999\t999\n"
        with patch.object(qa, "Path", return_value=path), patch.object(qa.os, "getuid", return_value=1001), \
                patch.object(qa.os, "readlink", return_value=qa.MAIN), \
                patch.object(qa, "_proc", return_value=(12, b"S", 0)):
            for start in (11, 12):
                with self.assertRaisesRegex(qa.Stop, "identity"):
                    qa._process_row(41, (start, qa.MAIN), 41, float("inf"))
        path.open.assert_not_called()

    def test_passive_window_uses_fixed_samples_and_never_promotes_a_zygote(self):
        processes = {41: (90, qa.MAIN), 42: (91, qa.MAIN)}
        probe = SimpleNamespace(bus=None, owned={qa.MAIN}, require_offline=Mock(),
                                running=Mock(return_value={pid: qa.MAIN for pid in processes}))
        owner = {"session": lambda *_: (None, False), "focused_agent": lambda: None}
        module = {"_processes": Mock(return_value=(processes, 0, 0))}
        status = {b"NoNewPrivs": b"1", b"Seccomp": b"2"}

        def process_row(pid, *_args, **kwargs):
            self.assertTrue(kwargs["thread_evidence"])
            return 41, qa._role(pid == 41, b"--type=zygote" if pid == 42 else b"app", status, [b"Compositor"])

        sample = ("41", "0x123", [1280, 724])
        with patch.object(qa.time, "monotonic", new_callable=Mock) as clock, \
                patch.object(qa, "_guard", return_value=(module, None, None)) as guard, \
                patch.object(qa, "_process_row", side_effect=process_row), \
                patch.object(qa, "_descendant_observation", return_value=dict(unattributed_descendants=1,
                                  unattributed_both=1, unattributed_status_unknown=0, tree_incomplete=True)), \
                patch.object(qa, "_proc", return_value=(90, b"S", 0)), \
                patch.object(Path, "samefile", return_value=True):
            clock.return_value = 100
            observer = qa.PassiveObservation(sample)
            for seconds in (0, 1, 5, 6, 10, 11, 15, 19, 20, 25):
                clock.return_value = 100 + seconds
                self.assertEqual(observer.tick(probe, {}, owner, sample), seconds < 20)
            guard.assert_called_once_with(probe, {}, visible=True)
            self.assertEqual(module["_processes"].call_count, 5)
        rows = qa.checked_passive(observer.rows)
        self.assertEqual([r["elapsed_ms"] for r in rows], [0, 5000, 10000, 15000, 20000])
        for row in rows:
            self.assertEqual(row["processes"]["renderer"], 0)
            self.assertEqual(row["processes"]["zygote"], 1)
            self.assertEqual(row["processes"]["both"], 2)
            self.assertEqual(row["isolation"]["renderer_tasks_all_both"], 0)
            self.assertEqual(row["isolation"]["unattributed_descendants"], 1)
        result = json.dumps(rows)
        self.assertNotIn(qa.MAIN, result)
        self.assertNotIn("0x123", result)
        with patch.dict(rows[0]["isolation"], renderer_tasks_all_both=1):
            with self.assertRaises(ValueError):
                qa.checked_passive(rows)
        with patch.dict(rows[0], pid=41):
            with self.assertRaises(ValueError):
                qa.checked_passive(rows)

    def test_passive_window_stops_at_owner_birth_change_or_window_loss(self):
        sample = ("41", "0x123", [1280, 724])
        owner = {"session": lambda *_: (None, False), "focused_agent": lambda: None}
        probe = SimpleNamespace(bus=None, owned={qa.MAIN}, require_offline=Mock(), running=lambda: {41: qa.MAIN})
        first, reused = {41: (90, qa.MAIN)}, {41: (91, qa.MAIN)}
        for second, expected in ((sample, "unavailable"), (None, "window-changed")):
            with patch.object(qa.time, "monotonic", new_callable=Mock) as clock, \
                    patch.object(qa, "_guard", return_value=({"_processes": Mock(side_effect=[(first, 0, 0), (reused, 0, 0)])}, None, None)), \
                    patch.object(qa, "_process_row", return_value=(1, qa._role(True, b"app", {}, []))) as process, \
                    patch.object(qa, "_descendant_observation", return_value=dict(unattributed_descendants=0,
                                      unattributed_both=0, unattributed_status_unknown=0, tree_incomplete=False)), \
                    patch.object(qa, "_proc", return_value=(90, b"S", 0)), \
                    patch.object(Path, "samefile", return_value=True):
                clock.return_value = 1
                observer = qa.PassiveObservation(sample)
                self.assertTrue(observer.tick(probe, {}, owner, sample))
                clock.return_value = 6 if second else 2
                self.assertFalse(observer.tick(probe, {}, owner, second))
                self.assertFalse(observer.tick(probe, {}, owner, sample))
                self.assertEqual(observer.rows[-1]["state"], expected)
                self.assertIsNone(observer.rows[-1]["processes"])
                self.assertIsNone(observer.rows[-1]["isolation"])
                qa.checked_passive(observer.rows)
                process.assert_called_once()

    def test_renderer_task_status_requires_all_stable_same_uid_tasks(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            tasks = root / "task"
            tasks.mkdir()
            status = b"Tgid: 41\nUid: 1001 1001 1001 1001\nNoNewPrivs: 1\nSeccomp: 2\n"
            for tid in (41, 42):
                task = tasks / str(tid)
                task.mkdir()
                (task / "status").write_bytes(status)
            child = tasks / "42" / "status"
            with patch.object(qa, "_proc_stat", return_value=(12, b"S", 0)):
                self.assertEqual(qa._thread_status(root, 41, b"1001", float("inf")), "all_both")
                child.write_bytes(status.replace(b"Seccomp: 2", b"Seccomp: 0"))
                self.assertEqual(qa._thread_status(root, 41, b"1001", float("inf")), "not_all_both")
                child.write_bytes(status.replace(b"Tgid: 41", b"Tgid: 99"))
                self.assertEqual(qa._thread_status(root, 41, b"1001", float("inf")), "unknown")
                child.write_bytes(status.replace(b"1001", b"1002"))
                self.assertEqual(qa._thread_status(root, 41, b"1001", float("inf")), "unknown")
                child.write_bytes(status.replace(b"Seccomp: 2", b""))
                self.assertEqual(qa._thread_status(root, 41, b"1001", float("inf")), "unknown")
            child.write_bytes(status)
            with patch.object(qa, "_proc_stat", side_effect=[(12, b"S", 0), (13, b"S", 0)]):
                self.assertEqual(qa._thread_status(root, 41, b"1001", float("inf")), "unknown")

    def test_descendant_observation_checks_nonleader_children_and_uid(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            binary = root / "fixture-executable"
            binary.touch()
            for pid, parent, uid in ((41, 1, 1001), (42, 41, 1001), (43, 42, 1002)):
                process = root / str(pid)
                process.mkdir()
                (process / "status").write_text(f"Uid: {uid} {uid} {uid} {uid}\nPPid: {parent}\n"
                                                "NoNewPrivs: 1\nSeccomp: 2\n")
                stat = ["0"] * 50
                stat[0], stat[19] = "S", str(pid + 100)
                (process / "stat").write_text(f"{pid} (fixture) " + " ".join(stat))
                (process / "task" / str(pid)).mkdir(parents=True)
                (process / "task" / str(pid) / "children").write_text("43" if pid == 42 else "")
            (root / "41" / "exe").symlink_to(binary)
            (root / "41" / "task" / "44").mkdir()
            (root / "41" / "task" / "44" / "children").write_text("42")
            with patch.object(qa, "Path", side_effect=lambda p: root if p == "/proc" else Path(p)), \
                    patch.object(qa.os, "getuid", return_value=1001):
                result = qa._descendant_observation({41: (141, str(binary))}, float("inf"))
            self.assertEqual(result, dict(unattributed_descendants=1, unattributed_both=1,
                                          unattributed_status_unknown=0, tree_incomplete=True))

    def test_no_launch_coordinates_or_process_signalling(self):
        source = Path(qa.__file__).read_text()
        tree = ast.parse(source)
        invalid = {"kill", "killpg", "system", "Popen", "execv", "spawn", "send_signal", "terminate"}
        self.assertFalse(any(isinstance(node, ast.Attribute) and node.attr in invalid for node in ast.walk(tree)))
        for forbidden in ("xdotool", "wmctrl", "subprocess", '"Event"', '"Activate"', '"ContextMenu"', ".dispatch("):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
