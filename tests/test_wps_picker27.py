"""No GTK, portal, system package inspection or subprocess on the host."""
import hashlib
import importlib.util
import os
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock


SOURCE = Path(__file__).resolve().parents[1] / "tools/qa/wps27/picker.py"
SPEC = importlib.util.spec_from_file_location("picker27", SOURCE)
picker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(picker)


class PickerChecks(unittest.TestCase):
    def setUp(self):
        self.summary = "需补齐 1 个依赖包  ·  无需联网\n下载 0 B"
        self.hints = (picker.summary_hash(self.summary), picker.summary_hash(""))
        self.labels = ["软件安装", "安装 WPS Office（金山办公）", "版本 12.1.2.30327.AK.preread.sw　·　本地安装包",
                       "amd64", "wps-office.deb", "已比对金山官网样本", "本次下载的私有暂存目录", "依赖检查",
                       "此版 WPS 的网页子进程出现关闭沙盒的参数。建议等待新版，避免打开不可信文件或链接。",
                       "文件大小、SHA256、包名、版本和架构均与商店记录一致。未验证厂商签名。请自行阅读厂商协议。",
                       self.summary]

    def test_exact_official_sample_required(self):
        plan = dict(app="wps", package="wps-office", legacy=False, old=dict(
            size=574534378, version="12.1.2.30327.AK.preread.sw",
            sha256="7b3b25acb55f66471981e2884990c235013feb097214e833815eb6cc19e988be"))
        self.assertTrue(picker.pinned(plan))
        self.assertFalse(picker.pinned(dict(plan, legacy=True)))
        self.assertFalse(picker.pinned(dict(plan, app="other")))
        for key in ("version", "size", "sha256"):
            self.assertFalse(picker.pinned(dict(plan, old=dict(plan["old"], **{key: None}))))

    def test_reject_wrong_source_or_action(self):
        item = dict(app_id="wps", source_id="vendor-official", package_name="wps-office",
                    installation_mode="user-provided", vendor_homepage="https://linux.wps.cn/")
        self.assertTrue(picker.product_row(item))
        for key in item:
            self.assertFalse(picker.product_row(dict(item, **{key: "other"})))

    def test_reject_missing_review_field_or_changed_dependencies(self):
        self.assertTrue(picker.preview_matches(self.labels, self.hints[0]))
        for index in range(len(self.labels)):
            self.assertFalse(picker.preview_matches(self.labels[:index]+self.labels[index+1:], self.hints[0]))
        self.assertFalse(picker.preview_matches(self.labels, picker.summary_hash("other")))
        online = self.summary.replace("无需联网", "需要联网")
        self.assertFalse(picker.preview_matches(self.labels[:-1] + [online], picker.summary_hash(online)))

    def test_file_chooser_one_native_file_only(self):
        chooser = mock.Mock()
        files = chooser.get_files.return_value
        files.get_n_items.return_value = 1
        item = files.get_item.return_value
        item.is_native.return_value = True
        item.get_path.return_value = str(picker.MEDIA)
        self.assertTrue(picker.selected_only(chooser, picker.MEDIA))
        self.assertFalse(picker.selected_only(chooser, picker.HOME / "Downloads/old.deb"))
        item.is_native.return_value = False
        self.assertFalse(picker.selected_only(chooser, picker.MEDIA))
        item.is_native.return_value = True
        for n in (0, 2):
            files.get_n_items.return_value = n
            self.assertFalse(picker.selected_only(chooser, picker.MEDIA))

    def test_trace_must_be_contiguous_and_exit_cleanly(self):
        expected = bytes(range(len(picker.STEPS)))
        for i, step in enumerate(picker.STEPS):
            events = {}
            with self.assertRaisesRegex(RuntimeError, "^picker-" + step + "$"):
                picker.replay(events, expected[:i], 0)
            self.assertEqual(events, {"picker_" + k: True for k in picker.STEPS[:i]})
        for bad in (expected[1:], expected[:3]*2, expected+b"x", b"arbitrary text"):
            with self.assertRaisesRegex(RuntimeError, "picker-trace"):
                picker.replay({}, bad, 0)
        with self.assertRaisesRegex(RuntimeError, "picker-closed"):
            picker.replay({}, expected, 1)
        events = {}
        picker.replay(events, expected, 0)
        self.assertTrue(events["picker_clean"])
        self.assertTrue(events["picker_cancel"])
        self.assertTrue(set(events) <= set(picker.FLAGS))
        self.assertTrue(all(re.fullmatch("[a-z-]{1,40}", code) for code in picker.ERRORS))

    def test_mismatched_uid_copies_only_readonly_sample(self):
        content = b"only the synthetic fixture"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            directory = root / "private"
            directory.mkdir(mode=0o700)
            media = root / "old.deb"
            media.write_bytes(content)
            base = SimpleNamespace(plan={"old": {}},
                                   verify_file=lambda path, _: path.read_bytes() == content)
            with mock.patch.multiple(picker, MEDIA=media, SIZE=len(content), \
                                     shutil=SimpleNamespace(copyfileobj=picker.shutil.copyfileobj,
                                                            disk_usage=lambda _: SimpleNamespace(free=2**30))), \
                    mock.patch.object(picker.os, "getuid", return_value=1000), \
                    mock.patch.object(picker, "stamp", return_value=(1, 2, len(content), 4, 5, 0, 1, 0o444)):
                copied = picker.media_input(base, directory)
                self.assertEqual(copied, directory / "old.deb")
                self.assertEqual(copied.read_bytes(), content)
                self.assertEqual(copied.stat().st_mode & 0o777, 0o400)
                self.assertNotEqual(copied.stat().st_ino, media.stat().st_ino)
                self.assertEqual(media.read_bytes(), content)

    def test_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp).resolve()
            (folder / "input").write_bytes(b"synthetic")
            (folder / "candidate").symlink_to(folder / "input")
            with self.assertRaisesRegex(RuntimeError, "picker-state"):
                picker.stamp(folder / "candidate")

    def test_cancel_button_only_no_install_action(self):
        cancel = mock.Mock()
        cancel.get_label.return_value = "取消"
        window, dialog = mock.Mock(), mock.Mock()
        window.get_visible_dialog.return_value = dialog
        base = mock.Mock()
        base.owner = {"focused_agent": lambda: False}
        base.Gtk.Window.list_toplevels.return_value = []
        base.ui = {"labels": lambda _: self.labels, "activate": mock.Mock(),
                   "button": lambda _, label: cancel if label == "取消" else None}
        task = picker.Picker(base, 55, self.hints)
        task.index = picker.STEPS.index("cancel")
        task.window, task.dialog = window, dialog
        with mock.patch.object(task, "active", return_value=True), \
                mock.patch.object(picker.os, "listdir", return_value=["lo"]), \
                mock.patch.object(picker.os, "write") as output:
            task.advance()
            base.ui["activate"].assert_called_once_with(cancel)
            output.assert_called_once_with(55, bytes([picker.STEPS.index("cancel")]))
            with self.assertRaises(RuntimeError):
                task.press(mock.Mock(), "clean")
            base.ui["activate"].assert_called_once()

    def test_foreign_window_never_pressed(self):
        base = mock.Mock()
        base.ui = {"activate": mock.Mock()}
        task = picker.Picker(base, 55, self.hints)
        task.index = picker.STEPS.index("local")
        with mock.patch.object(task, "active", return_value=False):
            with self.assertRaises(RuntimeError):
                task.press(mock.Mock(), "local")
        base.ui["activate"].assert_not_called()


class NativeOrPortal(unittest.TestCase):
    def test_telemetry_does_not_replace_a_stage(self):
        flags = {}
        note = bytes([128 + picker.NOTES.index("portal_parent")])
        all_steps = bytes(range(len(picker.STEPS)))
        picker.replay(flags, all_steps[:4] + note + all_steps[4:], 0)
        self.assertTrue(flags["picker_portal_parent"])
        self.assertTrue(set(flags) <= set(picker.FLAGS))
        for invalid in (all_steps[:4] + note + all_steps[5:], note + note + all_steps,
                        all_steps + bytes([255])):
            with self.assertRaisesRegex(RuntimeError, "picker-trace"):
                picker.replay({}, invalid, 0)

    def test_paths_are_fixed(self):
        root = picker.CACHE / "ming-qa-input-abcdefgh"
        self.assertTrue(picker.fixed_path(root / "old.deb", root))
        self.assertTrue(picker.fixed_path(picker.MEDIA, root))
        for other in (root / "other.deb", root / ".." / "old.deb",
                      picker.HOME / "Downloads" / "old.deb"):
            self.assertFalse(picker.fixed_path(other, root))

    def test_open_label_not_an_install_or_consent_button(self):
        for yes in ("打开", "打开(_O)", "_打开"):
            self.assertTrue(picker.named_button(yes, "打开", "O"))
        for no in ("打开并安装", "授权并安装", "同意", "允许", "Open file"):
            self.assertFalse(picker.named_button(no, "打开", "O"))

    def setUp(self):
        self.base = mock.Mock()
        self.run = mock.Mock()
        self.base.check = {"run": self.run}
        self.task = picker.Picker(self.base, 54, ())
        self.task.window = mock.Mock()
        self.task.path = picker.MEDIA
        self.task.original = (1, 2)
        self.bound = (774, 8001, 912, ":1.67", 773)
        self.opener, self.entry = mock.Mock(), mock.Mock()
        self.entry.get_text_iface.return_value.get_character_count.return_value = len(str(picker.MEDIA))
        self.action = self.opener.get_action_iface.return_value
        self.action.get_n_actions.return_value = 1
        self.api = self.base.Atspi
        self.api.Action.get_action_name.return_value = "click"
        self.api.Text.get_text.return_value = str(self.task.path)
        self.task.index = picker.STEPS.index("chooser")
        for patcher in (
                mock.patch.object(picker, "stamp", return_value=self.task.original),
                mock.patch.object(picker.os, "write"),
                mock.patch.object(picker, "portal_session", return_value=self.bound),
                mock.patch.object(picker, "reveal_location"),
                mock.patch.object(picker, "portal_widgets", return_value=(self.opener, self.entry))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def choose(self):
        picker.portal_widgets.return_value = (self.opener, None)
        self.task.portal_step("chooser")
        picker.reveal_location.assert_called_once_with(self.bound, self.task.note)
        picker.portal_widgets.return_value = (self.opener, self.entry)
        self.task.portal_step("chooser")
        self.api.EditableText.set_text_contents.assert_called_once_with(
            self.entry.get_editable_text_iface.return_value, str(picker.MEDIA))
        self.api.Action.do_action.assert_not_called()

    def test_bound_entry_round_trip_and_single_location_shortcut(self):
        self.choose()
        self.task.portal_step("selected")
        self.api.Action.do_action.assert_called_once_with(self.action, 0)
        self.run.assert_not_called()
        picker.reveal_location.assert_called_once()
        self.assertEqual(picker.STEPS[self.task.index], "preview")

    def test_foreign_parent_or_service_cannot_receive_input(self):
        for index in range(len(self.bound)):
            self.task.portal = self.bound
            changed = list(self.bound)
            changed[index] = None
            picker.portal_session.return_value = tuple(changed)
            with self.assertRaises(RuntimeError):
                self.task.portal_step("chooser")
        self.run.assert_not_called()
        self.api.EditableText.set_text_contents.assert_not_called()
        self.api.Action.do_action.assert_not_called()

    def test_no_repeat_shortcut_when_entry_fails_to_show(self):
        picker.portal_widgets.return_value = self.opener, None
        self.task.portal_step("chooser")
        self.task.portal_step("chooser")
        self.task.location_until = 0
        with self.assertRaisesRegex(RuntimeError, "picker-chooser"):
            self.task.portal_step("chooser")
        self.assertIn("portal_location_timeout", self.task.notes)
        picker.reveal_location.assert_called_once()
        self.api.EditableText.set_text_contents.assert_not_called()

    def test_explicit_existing_location_not_toggled_or_replaced(self):
        self.entry.get_name.return_value = "位置："
        self.task.portal_step("chooser")
        self.task.portal_step("chooser")
        picker.reveal_location.assert_not_called()
        picker.portal_widgets.return_value = (self.opener, mock.Mock())
        with self.assertRaisesRegex(RuntimeError, "picker-selected"):
            self.task.portal_step("selected")
        self.api.Action.do_action.assert_not_called()

    def test_location_replaced_before_input_is_not_written(self):
        self.entry.get_name.return_value = "Location"
        self.task.portal_step("chooser")
        picker.portal_widgets.return_value = self.opener, mock.Mock()
        with self.assertRaisesRegex(RuntimeError, "picker-chooser"):
            self.task.portal_step("chooser")
        self.api.EditableText.set_text_contents.assert_not_called()

    def test_unrecognized_initial_field_refused(self):
        self.entry.get_name.return_value = "other"
        with self.assertRaises(RuntimeError):
            self.task.portal_step("chooser")
        picker.reveal_location.assert_not_called()
        self.api.EditableText.set_text_contents.assert_not_called()

    def test_replaced_entry_or_focus_prevents_open(self):
        self.choose()
        self.api.Text.get_text.side_effect = [str(picker.MEDIA), str(picker.MEDIA) + ".other"]
        with self.assertRaises(RuntimeError):
            self.task.portal_step("selected")
        self.api.Action.do_action.assert_not_called()

    def test_replacement_or_multiple_actions_denied(self):
        self.choose()
        self.action.get_n_actions.return_value = 2
        with self.assertRaises(RuntimeError):
            self.task.portal_step("selected")
        self.action.get_n_actions.return_value = 1
        picker.stamp.return_value = (3, 4)
        with self.assertRaises(RuntimeError):
            self.task.portal_step("selected")
        self.api.Action.do_action.assert_not_called()


class PortalManagerIdentity(unittest.TestCase):
    def setUp(self):
        self.base = SimpleNamespace(Gio=SimpleNamespace(BusType=SimpleNamespace(SESSION=1, SYSTEM=2)))
        self.bus = object.__new__(picker.IdentityBus)
        self.owners = {picker.SERVICE: ":1.8", picker.SYSTEMD: ":1.2"}
        self.credentials = {":1.8": (1000, 311), ":1.2": (1000, 203), ":1.0": (0, 1)}
        self.unit = {"Id": picker.UNIT, "LoadState": "loaded", "ActiveState": "active",
                     "MainPID": 311, "BusName": picker.SERVICE, "DropInPaths": [],
                     "ExecStart": [(str(picker.PORTAL), [str(picker.PORTAL)])],
                     "FragmentPath": "/usr/lib/systemd/user/" + picker.UNIT}
        self.parent = {"Id": "user@1000.service", "LoadState": "loaded",
                       "ActiveState": "active", "MainPID": 203,
                       "FragmentPath": "/usr/lib/systemd/system/user@.service"}
        self.by_pid = "/unit/gtk"
        self.events = []
        self.system = object.__new__(picker.IdentityBus)
        self.bus.call = lambda *args: self.call(False, *args)
        self.system.call = lambda *args: self.call(True, *args)
        for patcher in (mock.patch.object(picker, "IdentityBus", side_effect=lambda _, kind:
                                         self.bus if kind == 1 else self.system),
                        mock.patch.object(picker.os, "getuid", return_value=1000),
                        mock.patch.object(picker.os, "geteuid", return_value=1000),
                        mock.patch.object(picker, "standard_fragment", side_effect=self.fragment),
                        mock.patch.object(picker, "process", side_effect=self.portal_process)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def call(self, system, owner, path, iface, method, signature, args, result):
        if method == "GetNameOwner":
            return ":1.0" if system else self.owners[args[0]]
        if method in ("GetConnectionUnixUser", "GetConnectionUnixProcessID"):
            return self.credentials[args[0]][int(method == "GetConnectionUnixProcessID")]
        self.assertEqual(owner, ":1.0" if system else ":1.2")
        if method == "GetUnit":
            self.assertEqual(args, ("user@1000.service" if system else picker.UNIT,))
            return "/unit/user" if system else "/unit/gtk"
        if method == "GetUnitByPID":
            self.assertEqual(args, (311,))
            return self.by_pid
        self.assertEqual(method, "Get")
        return (self.parent if system else self.unit)[args[1]]

    @staticmethod
    def fragment(value, expected):
        picker.require(str(expected) == value)

    @staticmethod
    def portal_process(pid, allowed):
        if pid == 203:
            raise PermissionError("protected parent")
        picker.require(pid == 311 and allowed == {picker.PORTAL})
        return 203

    def identify(self):
        return picker.portal_identity(self.base, 311, 203, self.events.append)

    def test_equivalent_parent_binding_never_reads_protected_exe(self):
        self.assertEqual(self.identify(), (":1.8", ":1.2"))
        picker.process.assert_called_once_with(311, {picker.PORTAL})
        self.assertTrue(set(self.events) <= set(picker.NOTES))
        self.assertIn("portal_rechecked", self.events)

    def test_foreign_bus_pid_or_uid_never_accepted(self):
        for name in self.credentials:
            original = self.credentials[name]
            for index in (0, 1):
                altered = list(original)
                altered[index] += 1
                self.credentials[name] = altered
                with self.assertRaises(RuntimeError):
                    self.identify()
            self.credentials[name] = original

    def test_different_unit_or_override_rejected(self):
        for unit in (self.unit, self.parent):
            for key in ("Id", "MainPID", "LoadState", "ActiveState", "FragmentPath"):
                with mock.patch.dict(unit, {key: "untrusted"}), self.assertRaises(RuntimeError):
                    self.identify()
        for change in (dict(ExecStart=[]), dict(ExecStart=[(str(picker.PORTAL), ["other"])]),
                       dict(DropInPaths=["user override"]), dict(BusName="other")):
            with mock.patch.dict(self.unit, change), self.assertRaises(RuntimeError):
                self.identify()
        self.by_pid = "/unit/other"
        with self.assertRaises(RuntimeError):
            self.identify()

    def test_owner_replacement_refused_before_input(self):
        with mock.patch.object(self.bus, "owner", side_effect=[":1.8", ":1.2", ":1.9"]):
            with self.assertRaises(RuntimeError):
                self.identify()
        self.assertNotIn("portal_rechecked", self.events)

    def test_no_fallback_on_bus_failure_and_only_fixed_error_labels(self):
        with mock.patch.object(self.system, "unit", side_effect=PermissionError("private")):
            with self.assertRaises(PermissionError):
                self.identify()
        self.base.GLib = SimpleNamespace(Error=ValueError)
        self.base.Gio.DBusError = mock.Mock()
        self.base.Gio.DBusError.get_remote_error.return_value = "org.freedesktop.DBus.Error.AccessDenied"
        for error, flag in ((PermissionError("private"), "ui_permission"),
                            (ValueError("private"), "ui_bus_denied"),
                            (ProcessLookupError("private"), "ui_process"),
                            (FileNotFoundError("private"), "ui_missing")):
            self.assertEqual(picker.error_label(self.base, error), flag)
            self.assertIn(flag, picker.NOTES)


class FocusCheckedLocation(unittest.TestCase):
    def setUp(self):
        self.conn, self.focused, self.idle = mock.Mock(), mock.Mock(), mock.Mock()
        self.events, self.notes = [], []
        self.binding = (774, 8001, 912, ":1.67", 773)

    def send(self):
        picker.shortcut_events(self.conn, self.binding, self.focused,
                               lambda press, key: self.events.append((press, key)),
                               [37, 46], self.idle, self.notes.append)

    def test_reverify_each_press_and_reverse_releases(self):
        self.send()
        self.assertEqual(self.focused.call_args_list, [mock.call(self.conn, self.binding)] * 2)
        self.assertEqual(self.events, [(True, 37), (True, 46), (False, 46), (False, 37)])
        self.assertEqual(self.notes, ["portal_shortcut"])
        self.conn.sync.assert_called_once()

    def test_focus_moves_during_chord_only_release_held_modifier(self):
        self.focused.side_effect = [True, False]
        with self.assertRaises(RuntimeError):
            self.send()
        self.assertEqual(self.events, [(True, 37), (False, 37)])
        self.assertEqual(self.notes, ["portal_focus_lost"])

    def test_no_press_with_foreign_focus_or_existing_keys(self):
        self.focused.return_value = False
        with self.assertRaises(RuntimeError):
            self.send()
        self.idle.return_value = False
        with self.assertRaises(RuntimeError):
            self.send()
        self.assertEqual(self.events, [])
        self.assertEqual(self.notes, ["portal_focus_lost", "portal_keys_busy"])

    def test_only_one_focused_editable_non_search_text_field(self):
        api = mock.Mock()
        node, state = mock.Mock(), mock.Mock()
        node.get_name.return_value = "搜索"
        with self.assertRaises(RuntimeError):
            picker.focused_entry(api.Role.TEXT, state, node, api, self.notes.append)
        self.assertIn("portal_search_refused", self.notes)
        node.get_name.return_value = "Location"
        self.assertTrue(picker.focused_entry(api.Role.ENTRY, state, node, api, self.notes.append))
        state.contains.side_effect = lambda flag: flag != api.StateType.FOCUSED
        self.assertFalse(picker.focused_entry(api.Role.ENTRY, state, node, api, self.notes.append))
        self.assertTrue(set(self.notes) <= set(picker.NOTES))
