"""Real GTK settings page, with an in-memory replacement for every OTA command."""

import ast
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import unittest
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[1]
SETTINGS = ROOT / "assets/ming-settings.py"


class UpdatePageContract(unittest.TestCase):
    def test_banner_is_presentational_and_keeps_both_status_reads(self):
        source = SETTINGS.read_text(encoding="utf-8")
        page = source.split("    def build_update(self):", 1)[1].split("    def refresh_offline_status", 1)[0]
        self.assertTrue((ROOT / "assets/ming-update-art27/update.css").is_file())
        self.assertIn("self.on_update_action", page)
        self.assertIn("GLib.idle_add(self.refresh_update_status)", page)
        self.assertIn("GLib.idle_add(self.refresh_offline_status)", page)
        self.assertIn("self.update_action_state == \"apply\"", page)
        for value in ("27.0.1", "286 MB", "pkexec", "subprocess.", "run_async(", "run_capture_async("):
            self.assertNotIn(value, page)

    def test_hybrid_callback_never_launches_privileged_install(self):
        source=SETTINGS.read_text(encoding="utf-8")
        method=next((node for node in ast.walk(ast.parse(source))
                     if isinstance(node,ast.FunctionDef) and node.name=="on_hybrid_download"),None)
        self.assertIsNotNone(method, "missing foreground user download handler")
        calls=[]
        def start(argv,on_line,on_done):
            calls.append((argv,on_line,on_done))
            return lambda: None
        import re
        namespace={"run_hybrid_async":start, "re": re}
        exec(compile(ast.Module(body=[method],type_ignores=[]),str(SETTINGS),"exec"),namespace)
        view=Mock()
        view.update_manifest_sha256="a"*64
        view.update_hybrid_limit.get_selected.return_value=1
        namespace["on_hybrid_download"](view)
        self.assertEqual(calls[0][0],["ming-update","download","--p2p-upload-kib","128","--sha256","a"*64])
        calls[0][2](130)
        self.assertEqual(len(calls),1)
        self.assertEqual(view.update_hybrid_prepared_sha,"")

    def test_original_renderer_gates_apply_before_presenting_a_new_version(self):
        # Exercise the real renderer even on build hosts without a display.
        method = next(n for n in ast.walk(ast.parse(SETTINGS.read_text(encoding="utf-8")))
                      if isinstance(n, ast.FunctionDef) and n.name == "apply_update_status")
        import re
        namespace = {"re": re}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(SETTINGS), "exec"), namespace)
        render = namespace["apply_update_status"]
        view = Mock()
        valid = dict(action="apply", available=True, ready=True, manifest_path="/fixture/update.json",
                     manifest_sha256="a" * 64, update_type="major", home_preservation={"ready": True})
        for changes in ({"ready": False}, {"manifest_path": ""}, {"manifest_sha256": "bad"},
                        {"available": False}, {"action": "blocked"}, {"home_preservation": {"ready": False}}):
            render(view, valid)
            self.assertEqual(view.update_action_state, "apply")
            render(view, dict(valid, **changes))
            self.assertEqual(view.update_action_state, "check")
            self.assertEqual("", view.update_manifest_path)
            self.assertEqual("", view.update_manifest_sha256)


@unittest.skipUnless(os.environ.get("DISPLAY") and importlib.util.find_spec("gi"), "requires GTK4 and Xvfb")
class NativeUpdatePage(unittest.TestCase):
    def test_shown_manifest_source_safety_progress_and_offline_controls(self):
        spec = importlib.util.spec_from_file_location("update27_settings", SETTINGS)
        ui = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ui)
        ui.Adw.init()
        app = ui.Adw.Application(application_id="os.ming.Tests.UpdatePage",
                                 flags=ui.Gio.ApplicationFlags.NON_UNIQUE)
        self.assertTrue(app.register(None))
        manifest = {
            "current_version": "27.0.0", "new_version": "27.0.1",
            "action": "apply", "available": True, "ready": True, "update_type": "patch",
            "manifest_path": "/test/仅用于界面验证.json", "manifest_sha256": "a" * 64,
            "release_notes": "无线网络：改善电脑从睡眠唤醒后重新连接 Wi-Fi 的稳定性。\n"
                             "应用商店：优化本地安装包的识别和安装进度显示。\n"
                             "其他：保留 <配置> 与 A & B 两个选项。",
            "source": "github", "last_check": "2026-12-25T09:41:00+08:00",
        }
        reads, requests, errors = [], [], []

        def read(argv, timeout, on_done):
            reads.append(argv)
            if argv == ["ming-update", "status", "--json"]:
                on_done(0, json.dumps(manifest), "")
            elif argv == ["ming-update", "offline-status", "--json"]:
                on_done(0, "{}", "")
            else:
                errors.append(argv)

        def pump(until=None):
            loop = ui.GLib.MainLoop()
            if until is None:
                ui.GLib.timeout_add(250, loop.quit)
            else:
                deadline = time.monotonic() + 6
                def observe():
                    if until() or time.monotonic() >= deadline:
                        loop.quit()
                        return False
                    return True
                ui.GLib.timeout_add(25, observe)
            loop.run()

        def widgets(widget):
            yield widget
            child = widget.get_first_child()
            while child is not None:
                yield from widgets(child)
                child = child.get_next_sibling()

        def labels():
            return [item.get_text() for item in widgets(window.content_stack)
                    if isinstance(item, ui.Gtk.Label) and item.get_mapped()]

        ui.run_capture_async = read
        ui.run_async = lambda argv, on_line, on_done: requests.append((argv, on_line, on_done))
        cancelled = []
        def cancellable(argv, on_line, on_done):
            requests.append((argv,on_line,on_done))
            return lambda: cancelled.append(True)
        ui.run_hybrid_async = cancellable
        ui.run_task_async = lambda *args, **kwargs: errors.append("unexpected task")
        ui.run = lambda *args, **kwargs: errors.append("unexpected command")
        ui.write_feedback_detail_log = errors.append
        window = ui.MingSettings(app, "update")
        self.addCleanup(window.destroy)
        window.present()
        pump(lambda: len(reads) >= 2 or bool(errors))
        self.assertEqual([], errors)
        self.assertEqual([["ming-update", "status", "--json"],
                          ["ming-update", "offline-status", "--json"]], reads)
        self.assertEqual([], requests)
        self.assertEqual("系统更新", window.content_title.get_text())
        self.assertFalse(any("找回建议" in title for title in labels()))
        self.assertEqual("立即更新", window.update_action_button.get_label())
        self.assertTrue(window.update_action_button.get_mapped())
        self.assertIn("Ming OS 27.0.1", labels())
        self.assertIn("青岚流光", labels())
        self.assertIn("无线网络", labels())
        self.assertIn("应用商店", labels())
        self.assertIn("GitHub", " ".join(labels()))
        self.assertIn("不会自动重启", " ".join(labels()))
        self.assertTrue(window.offline_scan_button.get_sensitive())
        self.assertFalse(window.offline_stage_button.get_sensitive())
        self.assertFalse(window.offline_reboot_button.get_sensitive())

        evidence = os.environ.get("MING_UI_EVIDENCE_DIR")
        if evidence and shutil.which("import"):
            destination = Path(evidence)
            destination.mkdir(parents=True, exist_ok=True)
            subprocess.run(["import", "-window", "root", str(destination / "update.png")],
                           check=True, timeout=10)

        details = next(w for w in widgets(window.content_stack)
                       if isinstance(w, ui.Gtk.ToggleButton) and w.has_css_class("ming-update-link"))
        details.set_active(True)
        pump()
        self.assertTrue(window.update_detail.get_mapped())
        self.assertIn("<配置> 与 A & B", window.update_detail.get_text())
        window.update_action_button.emit("clicked")
        self.assertEqual(1, len(requests))
        command, progress, done = requests.pop()
        self.assertEqual(["pkexec", "ming-update", "apply", "--manifest", manifest["manifest_path"],
                          "--sha256", manifest["manifest_sha256"]], command)
        self.assertFalse(window.update_action_button.get_sensitive())
        progress("正在验证更新包")
        self.assertTrue(window.update_status.get_visible())
        done(1)
        self.assertIn("未完成", window.update_status.get_text())
        self.assertTrue(window.update_status.get_visible())

        window.apply_update_status(dict(manifest, update_type="major",home_preservation={"ready": True}))
        pump()
        self.assertIn("另装的系统软件可能需要重新安装", " ".join(labels()))
        self.assertIn("找回建议", " ".join(labels()))
        self.assertFalse(window.update_hybrid_switch.get_active())
        self.assertTrue(window.update_hybrid_switch.get_sensitive())
        window.update_hybrid_switch.set_active(True)
        window.update_hybrid_limit.set_selected(1)
        window.update_hybrid_switch.grab_focus()
        pump()
        self.assertTrue(window.update_hybrid_switch.get_mapped())
        self.assertIn("种子加速（可选）", labels())
        if evidence and shutil.which("import"):
            subprocess.run(["import", "-window", "root", str(Path(evidence) / "hybrid-opt-in.png")],
                           check=True, timeout=10)
        window.update_action_button.emit("clicked")
        command, progress, done = requests.pop()
        self.assertEqual(["ming-update","download","--p2p-upload-kib","128",
                          "--sha256",manifest["manifest_sha256"]],command)
        self.assertTrue(window.update_hybrid_cancel_button.get_visible())
        progress("智能下载 · R2 · 已校验 25% · 7.50 MiB/s")
        self.assertEqual(window.update_bar.get_fraction(), .25)
        self.assertIn("官网下载", window.update_status.get_text())
        progress("智能下载 · 种子 · 已校验 46% · 12.15 MiB/s")
        self.assertEqual(window.update_bar.get_fraction(), .46)
        self.assertIn("种子下载", window.update_status.get_text())
        self.assertEqual([],requests)
        window.update_hybrid_cancel_button.emit("clicked")
        self.assertEqual([True],cancelled)
        done(130)
        self.assertFalse(window.update_hybrid_cancel_button.get_visible())
        self.assertEqual([],requests)
        window.update_action_button.emit("clicked")
        command, progress, done = requests.pop()
        self.assertEqual("download", command[1])
        done(0)
        self.assertEqual("安装已下载更新", window.update_action_button.get_label())
        self.assertEqual([],requests)  # Never install from a process-completion callback.
        window.update_action_button.emit("clicked")
        command, progress, done = requests.pop()
        self.assertEqual(["pkexec","ming-update","apply","--manifest",manifest["manifest_path"],
                          "--sha256",manifest["manifest_sha256"],"--reuse-user-download"],command)
        done(1)
        window.update_hybrid_switch.set_active(False)
        window.apply_update_status(dict(manifest, update_type="major",
                                        home_preservation={"ready": False, "message": "需要备份"}))
        pump()
        self.assertEqual("check", window.update_action_state)
        self.assertEqual("", window.update_manifest_path)
        self.assertEqual("", window.update_manifest_sha256)
        self.assertTrue(window.update_detail.get_mapped())
        self.assertIn("需要备份", window.update_detail.get_text())
        self.assertNotIn("Ming OS 27.0.1", labels())
        window.apply_update_status(dict(manifest, action="blocked", error="保留双系统模式"))
        self.assertEqual("check", window.update_action_state)
        self.assertIn("保留双系统", window.update_status.get_text())
        window.apply_update_status(dict(manifest, manifest_sha256="bad"))
        self.assertIn("清单已失效", window.update_status.get_text())
        self.assertEqual("检查更新", window.update_action_button.get_label())
        window.update_action_button.emit("clicked")
        command, progress, done = requests.pop()
        self.assertEqual(["/usr/local/bin/ming-updates", "--check"] if os.access("/usr/local/bin/ming-updates", os.X_OK) else ["ming-update", "check"], command)
        progress("[ERROR] 网络未连接")
        done(1)
        self.assertIn("网络未连接", window.update_status.get_text())
        window.apply_update_status({})
        self.assertIn("尚无检查记录", window.update_status.get_text())
        window.apply_update_status(dict(manifest, action="reboot"))
        self.assertFalse(window.update_action_button.get_sensitive())
        self.assertTrue(window.update_status.get_visible())
        self.assertEqual([], errors)
