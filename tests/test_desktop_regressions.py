import ast
import json
import os
import pathlib
import re
import shutil
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
PHONE_DESKTOP = ROOT / "assets" / "ming-phone-desktop.py"
APP_DRAWER = ROOT / "assets" / "ming-app-drawer.py"
SETTINGS = ROOT / "assets" / "ming-settings.py"
APPS_MODULE = ROOT / "modules" / "02_apps.sh"
DESKTOP_MODULE = ROOT / "modules" / "03_desktop.sh"
FINALIZE_MODULE = ROOT / "modules" / "07_finalize.sh"
OTA_MODULE = ROOT / "modules" / "06_ota_update.sh"
BASE_MODULE = ROOT / "modules" / "01_base.sh"
BUILD_SCRIPT = ROOT / "build_onion_os.sh"


def load_interaction_state():
    source = PHONE_DESKTOP.read_text(encoding="utf-8")
    tree = ast.parse(source)
    node = next(
        item
        for item in tree.body
        if isinstance(item, ast.ClassDef) and item.name == "InteractionState"
    )
    module = ast.Module(body=[node], type_ignores=[])
    namespace = {}
    exec(compile(ast.fix_missing_locations(module), str(PHONE_DESKTOP), "exec"), namespace)
    return namespace["InteractionState"]


def fake_absolute_root(*parts):
    """Build an absolute fake root that is valid on POSIX and on Windows.

    The product only treats a launcher as a system application when the path is
    absolute (``is_system_application_path``), so a hard-coded ``C:/...`` literal
    silently stops matching on Linux/macOS where ``Path("C:/x").is_absolute()``
    is False. Anchoring at the current drive/root keeps the fake tree absolute on
    every host.
    """
    return pathlib.Path(pathlib.Path.cwd().anchor).joinpath(*parts)


def load_phone_dedup_functions():
    source = PHONE_DESKTOP.read_text(encoding="utf-8")
    tree = ast.parse(source)
    wanted = {
        "layout_effective_path",
        "is_system_application_path",
        "layout_item_identity",
        "canonical_identity",
        "desktop_entry_dedup_fields",
        "normalized_desktop_exec_program",
        "desktop_entry_package_owners",
        "third_party_app_identity",
        "app_dedup_preference",
        "retired_layout_item",
        "deduplicate_layout_items",
        "deduplicate_apps",
    }
    body = [node for node in tree.body if isinstance(node, ast.Assign)]
    body.extend(
        node for node in tree.body
        if isinstance(node, ast.Import)
        and all(alias.name != "gi" for alias in node.names)
    )
    body.extend(
        node for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module != "gi.repository"
    )
    body.extend(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in wanted
    )
    namespace = {
        "Path": pathlib.Path,
        "os": os,
        "load_shell_common": lambda: None,
        "__file__": str(PHONE_DESKTOP),
    }
    exec(
        compile(
            ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])),
            str(PHONE_DESKTOP),
            "exec",
        ),
        namespace,
    )
    return namespace


class InteractionStateTests(unittest.TestCase):
    def test_small_pointer_movement_activates_once(self):
        state = load_interaction_state()(drag_threshold=12)
        state.begin("mouse", 10, 10, 1000)
        state.update(17, 14)
        self.assertEqual("activate", state.finish(17, 14, 1010))
        self.assertIsNone(state.finish(17, 14, 1011))

    def test_large_pointer_movement_is_drag(self):
        state = load_interaction_state()(drag_threshold=12)
        state.begin("touch", 10, 10, 1000)
        state.update(30, 10)
        self.assertEqual("drag", state.finish(30, 10, 1100))

    def test_cancel_never_activates(self):
        state = load_interaction_state()(drag_threshold=12)
        state.begin("touch", 10, 10, 1000)
        state.cancel()
        self.assertIsNone(state.finish(10, 10, 1010))

    def test_touch_suppresses_compatibility_mouse_event(self):
        state = load_interaction_state()(drag_threshold=12)
        state.begin("touch", 10, 10, 1000)
        self.assertEqual("activate", state.finish(10, 10, 1010))
        self.assertTrue(state.should_ignore_mouse(1200))
        self.assertFalse(state.should_ignore_mouse(1800))


class DesktopSourceTests(unittest.TestCase):
    def test_agent_prefers_installed_ming_assistant_without_losing_custom_or_legacy_apps(self):
        namespace = load_phone_dedup_functions()
        with tempfile.TemporaryDirectory() as directory:
            applications = pathlib.Path(directory)
            namespace["SYSTEM_APPLICATION_DIR"] = applications
            names = ("papyrus.desktop", "xiahai-xiaoming.desktop", "ming-assistant.desktop", "custom-agent.desktop")
            apps = []
            for index, name in enumerate(names):
                path = applications / name
                path.write_text(f"[Desktop Entry]\nType=Application\nExec=/usr/bin/app-{index}\n", encoding="utf-8")
                apps.append({"path": str(path), "basename": name})
            deduplicate = namespace["deduplicate_apps"]
            self.assertEqual([apps[2], apps[3]], deduplicate(apps))
            for legacy in apps[:2]:
                self.assertEqual([legacy, apps[3]], deduplicate([legacy, apps[3]]))
                self.assertTrue(pathlib.Path(legacy["path"]).is_file())

    @classmethod
    def setUpClass(cls):
        cls.phone = PHONE_DESKTOP.read_text(encoding="utf-8")
        cls.drawer = APP_DRAWER.read_text(encoding="utf-8")
        cls.desktop = DESKTOP_MODULE.read_text(encoding="utf-8")
        cls.finalize = FINALIZE_MODULE.read_text(encoding="utf-8")

    def test_tile_text_is_bounded(self):
        for marker in [
            "label.set_size_request(LABEL_W, LABEL_H)",
            "label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)",
            "label.set_ellipsize(Pango.EllipsizeMode.END)",
            "label.set_lines(2)",
        ]:
            self.assertIn(marker, self.phone)

    def test_visible_cairo_desktop_labels_use_the_noto_family(self):
        fallback = self.phone[
            self.phone.index("def draw_icon_fallback"):
            self.phone.index("def item_at")
        ]
        self.assertIn('DESKTOP_LABEL_FONT = "Noto Sans CJK SC Medium 10"', self.phone)
        self.assertIn("Pango.FontDescription(DESKTOP_LABEL_FONT)", fallback)

    def test_android_desktop_is_enabled(self):
        self.assertIn("Exec=/usr/local/bin/ming-session-healthcheck --session", self.desktop)
        self.assertIn("X-Ming-Managed-Components=phone-desktop;taskbar;picom", self.desktop)
        self.assertIn("X-GNOME-Autostart-enabled=true", self.desktop)
        self.assertIn("Exec=/usr/bin/true", self.desktop)
        self.assertIn("ming-phone-desktop --sync", self.desktop)

    def test_ctrl_alt_t_is_for_terminal_not_lock_during_live_and_oobe(self):
        self.assertIn("xfce4-keyboard-shortcuts.xml", self.desktop)
        self.assertIn("&lt;Primary&gt;&lt;Alt&gt;t", self.desktop)
        self.assertIn('value="ming-terminal"', self.desktop)
        self.assertIn('/commands/custom/<Primary><Alt>t', self.desktop)
        self.assertNotIn('/commands/custom/<Primary><Alt>t" -n -t string -s "ming-lock"', self.desktop)
        self.assertIn("ming-install-disable-locking", self.desktop)
        disable = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-install-disable-locking"):
            self.desktop.index("\nDISABLELOCK", self.desktop.index("cat > /usr/local/bin/ming-install-disable-locking"))
        ]
        self.assertIn("xfce4-screensaver-command --exit", disable)
        self.assertIn("pkill -TERM -u", disable)
        self.assertIn("xfce4-screensaver", disable)
        self.assertIn("light-locker", disable)
        self.assertIn("xset s off", disable)
        self.assertIn("xset s noblank", disable)
        self.assertIn("xset -dpms", disable)

        lock = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-lock"):
            self.desktop.index("\nMINGLOCK", self.desktop.index("cat > /usr/local/bin/ming-lock"))
        ]
        self.assertIn('boot=live|live-config|ming.installer=1', lock)
        self.assertIn("/.disk/info", lock)
        self.assertIn("/lib/live/mount/medium", lock)
        self.assertIn("oobe-account-done", lock)
        self.assertLess(lock.index("oobe-account-done"), lock.index("xfce4-screensaver-command --lock"))

        installer_session = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-installer-session << 'KIOSK'"):
            self.desktop.index("\nKIOSK", self.desktop.index("cat > /usr/local/bin/ming-installer-session << 'KIOSK'"))
        ]
        self.assertGreaterEqual(installer_session.count("ming-install-disable-locking"), 2)
        self.assertLess(
            installer_session.index("ming-install-disable-locking"),
            installer_session.index("ming-calamares-launcher"),
        )

    def test_live_phone_desktop_keeps_a_reopenable_installer_entry(self):
        core_start = self.phone.index("CORE_NAMES = {")
        core = self.phone[core_start:self.phone.index("}\nDESKTOP_ORDER", core_start)]
        self.assertIn('"Install Ming OS.desktop"', core)
        self.assertNotIn('"xiahai-xiaoming.desktop"', core)
        self.assertIn('"ming-assistant.desktop"', core)

    def test_desktop_module_generates_the_live_installer_entry(self):
        installer = self.desktop[
            self.desktop.index("deploy_live_installer() {"):
            self.desktop.index("\nKIOSK", self.desktop.index("deploy_live_installer() {"))
        ]
        for marker in (
            '"/usr/share/applications/Install Ming OS.desktop"',
            '"/home/${MING_USER}/Desktop/Install Ming OS.desktop"',
            '"/etc/skel/Desktop/Install Ming OS.desktop"',
            "Exec=/usr/local/bin/ming-live-installer.sh",
            "X-Ming-Live-Only=true",
        ):
            self.assertIn(marker, installer)

    def test_installer_session_keeps_live_notice_watcher_through_mode_selection(self):
        session = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-installer-session << 'KIOSK'"):
            self.desktop.index("\nKIOSK", self.desktop.index("cat > /usr/local/bin/ming-installer-session << 'KIOSK'"))
        ]
        self.assertIn("close_live_notice_when_calamares_visible", session)
        self.assertIn("seq 1 720", session)
        self.assertIn("wmctrl -lx", session)
        self.assertIn("awk 'tolower($0) ~ /calamares/", session)
        self.assertIn("wmctrl -i -r", session)
        self.assertIn("wmctrl -i -a", session)
        self.assertNotIn("grep -qi 'calamares\\.calamares'", session)

    def test_finalize_keeps_the_live_installer_on_live_desktops(self):
        launcher_list = self.finalize[
            self.finalize.index("readonly DESKTOP_LAUNCHERS=("):
            self.finalize.index(")\n\nrefresh_dock_launchers", self.finalize.index("readonly DESKTOP_LAUNCHERS=("))
        ]
        self.assertIn('"Install Ming OS.desktop"', launcher_list)

    def test_gtk3_shell_entries_lock_gdk3_before_importing_gdk(self):
        for source in (self.phone, self.drawer):
            require = 'gi.require_version("Gdk", "3.0")'
            imported = "from gi.repository import Gdk"
            self.assertIn(require, source)
            self.assertLess(source.index(require), source.index(imported))

    def test_plank_watchdog_is_session_long_and_visible(self):
        self.assertIn("while true; do", self.desktop)
        self.assertIn("plank_window_visible", self.desktop)
        self.assertIn("ming-plank-watchdog --session", self.desktop)

    def test_plank_window_lookup_uses_wm_class_column(self):
        self.assertNotIn("tolower($4) ~ /plank/", self.desktop)
        self.assertGreaterEqual(self.desktop.count("tolower($3) ~ /plank/"), 2)

    def test_app_drawer_is_focusable_opaque_and_explicitly_closable(self):
        self.assertNotIn("WindowTypeHint.DOCK", self.drawer)
        self.assertNotIn(
            "window#ming-app-drawer { background: transparent; }",
            self.drawer,
        )
        self.assertIn('Gtk.Button(label="关闭")', self.drawer)
        self.assertIn('window.connect("delete-event"', self.drawer)

    def test_shell_typography_uses_noto_and_lighter_readable_weights(self):
        css = self.phone[self.phone.index('CSS = b"""'):self.phone.index('"""\n\n\ndef log')]
        self.assertIn('font-family: "Noto Sans CJK SC", sans-serif;', css)
        self.assertIn("font-weight: 500;", css)
        self.assertIn("padding: 8px 12px;", css)
        self.assertIn("padding: 12px 16px;", css)
        self.assertNotIn("font-weight: 800;", css)

    def test_status_notifications_use_opaque_readable_cards(self):
        css = self.phone[self.phone.index('CSS = b"""'):self.phone.index('"""\n\n\ndef log')]
        self.assertIn(".notification-panel { padding: 12px; background: #F9FCFA;", css)
        self.assertIn("border-radius: 12px;", css)
        self.assertIn(".launch-feedback", css)
        self.assertIn("background: #FCFEFC;", css)
        self.assertNotIn("background: rgba(252, 254, 252, 0.98);", css)
        self.assertNotIn("background: rgba(252, 254, 252, 0.94);", css)

    def test_app_drawer_activates_on_explicit_primary_release(self):
        self.assertIn('button.connect("button-release-event", self._activate_button, app)', self.drawer)
        self.assertIn("def _activate_button", self.drawer)
        self.assertNotIn('button.connect("clicked", self.launch, app, button)', self.drawer)

    def test_drawer_keeps_context_menu_open_and_deduplicates_system_wrappers(self):
        self.assertNotIn('window.connect("focus-out-event"', self.drawer)
        for marker in [
            "def canonical_identity(app):",
            "def deduplicate_apps(apps):",
            '"ming-control-center.desktop": "settings"',
            '"ming-files.desktop": "files"',
            '"ming-terminal.desktop": "terminal"',
            '"ming-firefox.desktop": "browser"',
            '"firefox-esr.desktop": "browser"',
            '"papyrus.desktop": "agent"',
            'basename == "ming-update.desktop"',
        ]:
            self.assertIn(marker, self.drawer)
        self.assertNotIn("garlic-claw.desktop", self.drawer)

    def test_phone_desktop_deduplicates_core_application_families(self):
        for marker in (
            "CANONICAL_LAUNCHERS",
            '"ming-firefox.desktop": "browser"',
            '"firefox-esr.desktop": "browser"',
            '"papyrus.desktop": "agent"',
            '"ming-dock-ming-settings.desktop": "settings"',
            '"ming-dock-ming-files.desktop": "files"',
            '"ming-dock-ming-terminal.desktop": "terminal"',
            "def deduplicate_apps(apps):",
        ):
            self.assertIn(marker, self.phone)

    def test_phone_desktop_deduplicates_dock_proxy_application_families(self):
        tree = ast.parse(self.phone)
        wanted = {
            "layout_effective_path", "is_system_application_path",
            "layout_item_identity", "canonical_identity", "deduplicate_apps",
            "desktop_entry_dedup_fields", "normalized_desktop_exec_program",
            "desktop_entry_package_owners", "third_party_app_identity",
            "app_dedup_preference",
        }
        body = [node for node in tree.body if isinstance(node, ast.Assign)]
        body.extend(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name in wanted
        )
        namespace = {
            "Path": pathlib.Path,
            "os": os,
            "load_shell_common": lambda: None,
            "__file__": str(PHONE_DESKTOP),
        }
        exec(compile(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])),
                     str(PHONE_DESKTOP), "exec"), namespace)
        fake_root = fake_absolute_root("ming-test")
        namespace["SYSTEM_APPLICATION_DIR"] = fake_root / "applications"
        apps = []
        for stem in ("settings", "files", "terminal"):
            apps.extend([
                {
                    "path": str(fake_root / "applications" / f"ming-{stem}.desktop"),
                    "basename": f"ming-{stem}.desktop",
                },
                {
                    "path": str(fake_root / "applications" / f"ming-dock-ming-{stem}.desktop"),
                    "basename": f"ming-dock-ming-{stem}.desktop",
                },
            ])
        selected = namespace["deduplicate_apps"](apps)
        self.assertEqual(
            ["ming-settings.desktop", "ming-files.desktop", "ming-terminal.desktop"],
            [item["basename"] for item in selected],
        )

    def test_phone_desktop_deduplicates_managed_user_desktop_core_launchers(self):
        tree = ast.parse(self.phone)
        wanted = {
            "layout_effective_path", "is_system_application_path",
            "layout_item_identity", "canonical_identity", "deduplicate_apps",
            "desktop_entry_dedup_fields", "normalized_desktop_exec_program",
            "desktop_entry_package_owners", "third_party_app_identity",
            "app_dedup_preference",
        }
        body = [node for node in tree.body if isinstance(node, ast.Assign)]
        body.extend(
            node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name in wanted
        )
        namespace = {
            "Path": pathlib.Path,
            "os": os,
            "load_shell_common": lambda: None,
            "__file__": str(PHONE_DESKTOP),
        }
        exec(compile(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])),
                     str(PHONE_DESKTOP), "exec"), namespace)
        fake_root = fake_absolute_root("ming-test")
        fake_home = fake_root / "home" / "user"
        namespace["SYSTEM_APPLICATION_DIR"] = fake_root / "applications"
        namespace["DESKTOP_DIR"] = fake_home / "Desktop"
        namespace["HOME"] = fake_home
        apps = [
            {
                "path": str(fake_home / "Desktop" / "ming-settings.desktop"),
                "basename": "ming-settings.desktop",
            },
            {
                "path": str(fake_home / ".local" / "share" / "applications" / "ming-settings.desktop"),
                "basename": "ming-settings.desktop",
            },
            {
                "path": str(fake_root / "applications" / "ming-settings.desktop"),
                "basename": "ming-settings.desktop",
            },
        ]
        self.assertEqual(
            ["ming-settings.desktop"],
            [item["basename"] for item in namespace["deduplicate_apps"](apps)],
        )

    def test_phone_desktop_deduplicates_store_and_toolbox_user_copies(self):
        fake_root = fake_absolute_root("ming-test")
        fake_home = fake_root / "home" / "user"
        namespace = load_phone_dedup_functions()
        namespace["SYSTEM_APPLICATION_DIR"] = fake_root / "applications"
        namespace["HOME"] = fake_home
        apps = []
        for basename in ("ming-store.desktop", "ming-toolbox.desktop"):
            apps.extend([
                {
                    "path": str(fake_root / "applications" / basename),
                    "basename": basename,
                    "diagnostic": "",
                },
                {
                    "path": str(fake_home / ".local" / "share" / "applications" / basename),
                    "basename": basename,
                    "diagnostic": "",
                },
            ])

        selected = namespace["deduplicate_apps"](apps)

        self.assertEqual(
            ["ming-store.desktop", "ming-toolbox.desktop"],
            [item["basename"] for item in selected],
        )
        self.assertTrue(all(
            item["path"].startswith(str(fake_root / "applications"))
            for item in selected
        ))

    def test_phone_desktop_deduplicates_wps_and_dingtalk_by_launcher_identity(self):
        namespace = load_phone_dedup_functions()
        with tempfile.TemporaryDirectory() as temp_dir:
            system_dir = pathlib.Path(temp_dir) / "applications"
            system_dir.mkdir()
            namespace["SYSTEM_APPLICATION_DIR"] = system_dir

            launchers = {
                "wps-office-wps.desktop": ("WPS Office", "/usr/bin/wps %F", "wps"),
                "wps.desktop": ("WPS Office", "/usr/bin/wps %F", "WPS"),
                "dingtalk.desktop": (
                    "DingTalk",
                    "/opt/apps/com.alibabainc.dingtalk/files/Elevator.sh %U",
                    "DingTalk",
                ),
                "com.alibabainc.DingTalk.desktop": (
                    "钉钉",
                    "/opt/apps/com.alibabainc.dingtalk/files/Elevator.sh %U",
                    "dingtalk",
                ),
                "team-notes.desktop": ("DingTalk", "/usr/bin/team-notes %U", "TeamNotes"),
            }
            apps = []
            for basename, (name, command, wm_class) in launchers.items():
                path = system_dir / basename
                path.write_text(
                    "[Desktop Entry]\nType=Application\n"
                    f"Name={name}\nExec={command}\nStartupWMClass={wm_class}\n",
                    encoding="utf-8",
                )
                apps.append({
                    "path": str(path),
                    "basename": basename,
                    "name": name,
                    "diagnostic": "",
                    "package_owner": "wps-office" if "wps" in basename else "dingtalk",
                })

            selected = namespace["deduplicate_apps"](apps)

        self.assertEqual(3, len(selected))
        self.assertEqual(1, sum(item["basename"].startswith("wps") for item in selected))
        self.assertEqual(
            1,
            sum("dingtalk" in item["basename"].casefold() for item in selected),
        )
        self.assertIn("team-notes.desktop", {item["basename"] for item in selected})

    def test_phone_desktop_keeps_same_program_launchers_with_distinct_fixed_arguments(self):
        namespace = load_phone_dedup_functions()
        with tempfile.TemporaryDirectory() as temp_dir:
            system_dir = pathlib.Path(temp_dir) / "applications"
            system_dir.mkdir()
            namespace["SYSTEM_APPLICATION_DIR"] = system_dir
            apps = []
            for basename, argument in (
                ("office-writer.desktop", "--writer"),
                ("office-calc.desktop", "--calc"),
            ):
                path = system_dir / basename
                path.write_text(
                    "[Desktop Entry]\nType=Application\nName=Office\n"
                    f"Exec=/usr/bin/office {argument} %U\n",
                    encoding="utf-8",
                )
                apps.append({
                    "path": str(path),
                    "basename": basename,
                    "name": "Office",
                    "diagnostic": "",
                    "package_owner": "office-suite",
                })

            selected = namespace["deduplicate_apps"](apps)

        self.assertEqual(
            ["office-writer.desktop", "office-calc.desktop"],
            [item["basename"] for item in selected],
        )

    def test_phone_desktop_prefers_launchable_package_owned_system_entry(self):
        namespace = load_phone_dedup_functions()
        with tempfile.TemporaryDirectory() as temp_dir:
            root = pathlib.Path(temp_dir)
            system_dir = root / "usr" / "share" / "applications"
            user_dir = root / "home" / "user" / ".local" / "share" / "applications"
            system_dir.mkdir(parents=True)
            user_dir.mkdir(parents=True)
            namespace["SYSTEM_APPLICATION_DIR"] = system_dir
            entries = []
            for path in (user_dir / "wps.desktop", system_dir / "wps-office-wps.desktop"):
                path.write_text(
                    "[Desktop Entry]\nType=Application\nName=WPS Office\n"
                    "Exec=/usr/bin/wps %F\nStartupWMClass=wps\n",
                    encoding="utf-8",
                )
                entries.append({
                    "path": str(path),
                    "basename": path.name,
                    "name": "WPS Office",
                    "diagnostic": "",
                    "package_owner": "wps-office" if path.parent == system_dir else "",
                })

            selected = namespace["deduplicate_apps"](entries)

        self.assertEqual([str(system_dir / "wps-office-wps.desktop")], [
            item["path"] for item in selected
        ])

    def test_phone_desktop_merges_managed_copy_with_its_source_launcher(self):
        namespace = load_phone_dedup_functions()
        with tempfile.TemporaryDirectory() as temp_dir:
            system_dir = pathlib.Path(temp_dir) / "applications"
            system_dir.mkdir()
            namespace["SYSTEM_APPLICATION_DIR"] = system_dir
            source = system_dir / "wps-office-wps.desktop"
            source.write_text(
                "[Desktop Entry]\nType=Application\nName=WPS Office\n"
                "Exec=/usr/bin/wps %F\nStartupWMClass=wps\n",
                encoding="utf-8",
            )
            base = {
                "path": str(source),
                "basename": source.name,
                "name": "WPS Office",
                "diagnostic": "",
                "package_owner": "wps-office",
            }
            managed = {**base, "basename": "WPS Office.desktop", "source_path": str(source)}
            direct = {**base, "source_path": ""}

            selected = namespace["deduplicate_apps"]([managed, direct])

        self.assertEqual(1, len(selected))

    def test_phone_desktop_migrates_existing_third_party_duplicate_layout_items(self):
        namespace = load_phone_dedup_functions()
        with tempfile.TemporaryDirectory() as temp_dir:
            system_dir = pathlib.Path(temp_dir) / "applications"
            system_dir.mkdir()
            namespace["SYSTEM_APPLICATION_DIR"] = system_dir
            paths = []
            for basename in ("wps.desktop", "wps-office-wps.desktop"):
                path = system_dir / basename
                path.write_text(
                    "[Desktop Entry]\nType=Application\nName=WPS Office\n"
                    "Exec=/usr/bin/wps %F\nStartupWMClass=wps\n",
                    encoding="utf-8",
                )
                paths.append(str(path))
            layout = [
                {"id": "first", "type": "app", "path": paths[0]},
                {"id": "second", "type": "app", "path": paths[1]},
            ]
            result = namespace["deduplicate_layout_items"](layout)

        self.assertEqual(1, len(result))

    def test_finalizer_clears_all_managed_desktop_state_for_live_and_skel_users(self):
        finalizer = FINALIZE_MODULE.read_text(encoding="utf-8")
        cleanup = finalizer[
            finalizer.index("constrain_default_desktop()"):
            finalizer.index("repair_default_user_ownership()")
        ]
        for state_file in (
            "desktop-layout.json",
            "desktop-layout.last-good.json",
            "desktop-generated-manifest.json",
        ):
            self.assertIn(state_file, cleanup)
        self.assertIn('${USER_HOME}/.config/ming-os', cleanup)
        self.assertIn('/etc/skel/.config/ming-os', cleanup)

    def test_organizer_does_not_create_a_second_settings_launcher(self):
        organizer_start = self.desktop.index("cat > /usr/local/bin/ming-desktop-organizer")
        organizer_body_start = self.desktop.index("\n", organizer_start) + 1
        organizer = self.desktop[organizer_body_start:self.desktop.index("\nDESKORG", organizer_body_start)]
        self.assertNotIn('cat > "${desktop}/Ming 设置.desktop"', organizer)
        self.assertNotIn('ln -sfn "${item}"', organizer)
        self.assertIn('legacy_common_settings="${common_dir}/Ming 设置.desktop"', organizer)
        self.assertIn('[[ "${legacy_settings_is_managed}" == true && -L "${legacy_common_settings}" ]]', organizer)
        self.assertIn('readlink -- "${legacy_common_settings}"', organizer)
        self.assertIn('[[ "${legacy_common_target}" == "${legacy_settings}" ]]', organizer)

    def test_desktop_preserves_last_known_good_layout_and_has_a_blank_area_menu(self):
        for marker in [
            "LAST_GOOD_LAYOUT_PATH",
            "def layout_is_valid",
            "primary layout invalid; restoring last known-good layout",
            "app discovery was transiently empty; keeping last known-good layout",
            "def show_desktop_context_menu",
            "刷新桌面",
            "打开应用抽屉",
            "Ming 设置",
            "终端",
        ]:
            self.assertIn(marker, self.phone)

    def test_desktop_does_not_rebuild_all_tiles_on_a_fixed_timer(self):
        self.assertNotIn(
            "GLib.timeout_add_seconds(8, self.refresh_from_apps)",
            self.phone,
        )
        self.assertIn("def refresh_if_apps_changed", self.phone)

    def test_layer_enforcement_is_one_shot_and_non_blocking(self):
        self.assertIn("threading.Thread(target=self.apply_desktop_layer", self.phone)
        self.assertNotIn(
            "GLib.timeout_add_seconds(4, self.enforce_desktop_layer)",
            self.phone,
        )

    def test_shell_launches_use_shared_proxy_and_socket_ack(self):
        common = (ROOT / "assets" / "ming-shell-common.py").read_text(encoding="utf-8")
        self.assertIn("def send_launch_request", common)
        self.assertIn("COMMON = load_shell_common()", self.phone)
        self.assertIn("COMMON.send_launch_request", self.phone)
        self.assertIn('LAUNCH_PROXY = "/usr/local/bin/ming-launch"', self.drawer)
        self.assertIn('"--source", "drawer"', self.drawer)
        self.assertNotIn("COMMON.send_launch_request", self.drawer)
        self.assertIn("无法打开此应用", self.drawer)

    def test_desktop_uses_cairo_for_the_single_tile_visual_source(self):
        fallback = self.phone[
            self.phone.index("def draw_icon_fallback"):
            self.phone.index("def item_at")
        ]
        self.assertNotIn("if self.tiles:", fallback)
        self.assertIn("self.set_opacity(0.0)", self.phone)

    def test_desktop_file_sync_has_manifest_marker_contract(self):
        self.assertIn("desktop-generated-manifest.json", self.phone)
        self.assertIn("X-Ming-Managed", self.phone)
        self.assertIn("def load_desktop_manifest", self.phone)
        self.assertIn("def save_desktop_manifest", self.phone)

    def test_desktop_render_creates_transparent_hit_targets(self):
        render = self.phone[self.phone.index("    def render(self):"):
                            self.phone.index("    def place_overlays", self.phone.index("    def render(self):"))]
        self.assertIn("DesktopTile(self, item)", render)
        self.assertIn("self.fixed.put(tile", render)
        self.assertIn("draw_icon_fallback", self.phone)

    def test_legacy_shell_common_keeps_valid_desktop_launchers_usable(self):
        """A partial hot deployment must not turn every desktop icon inert."""
        self.assertIn("def legacy_desktop_entry", self.phone)
        source = PHONE_DESKTOP.read_text(encoding="utf-8")
        tree = ast.parse(source)
        body = [node for node in tree.body if isinstance(node, ast.Import) and all(alias.name != "gi" for alias in node.names)]
        body.extend(node for node in tree.body if isinstance(node, ast.ImportFrom) and node.module != "gi.repository")
        body.extend(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "legacy_desktop_entry")
        namespace = {
            "Path": pathlib.Path,
            "configparser": __import__("configparser"),
            "os": os,
            "re": __import__("re"),
            "shlex": __import__("shlex"),
            "shutil": shutil,
        }
        exec(compile(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])), str(PHONE_DESKTOP), "exec"), namespace)
        with tempfile.TemporaryDirectory() as temp_dir:
            launcher = pathlib.Path(temp_dir) / "terminal.desktop"
            launcher.write_text(
                "[Desktop Entry]\nType=Application\nName=Terminal\nExec=python3 -V %U\n",
                encoding="utf-8",
            )
            entry = namespace["legacy_desktop_entry"](launcher)
        self.assertEqual(["python3", "-V"], entry["argv"])
        self.assertEqual("", entry["diagnostic"])
        self.assertIn('legacy_argv = item.get("legacy_argv")', self.phone)

    def test_layout_migration_keeps_positions_and_folder_children(self):
        source = PHONE_DESKTOP.read_text(encoding="utf-8")
        tree = ast.parse(source)
        wanted = {
            "app_id",
            "_item_id",
            "layout_item_identity",
            "retired_layout_item",
            "deduplicate_layout_items",
            "is_system_application_path",
            "managed_desktop_source_path",
            "layout_effective_path",
            "_desktop_has_marker",
            "desktop_entry_identity_fields",
            "legacy_managed_source_path",
            "migrate_layout",
            "empty_layout",
            "layout_is_valid",
        }
        body = [node for node in tree.body if isinstance(node, ast.Assign)]
        body.extend(
            node for node in tree.body
            if isinstance(node, ast.Import) and all(alias.name != "gi" for alias in node.names)
        )
        body.extend(
            node for node in tree.body
            if isinstance(node, ast.ImportFrom) and node.module != "gi.repository"
        )
        body.extend(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in wanted)
        namespace = {
            "Path": pathlib.Path,
            "json": json,
            "load_shell_common": lambda: None,
            "__file__": str(PHONE_DESKTOP),
        }
        exec(compile(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])), str(PHONE_DESKTOP), "exec"), namespace)
        migrate_layout = namespace["migrate_layout"]
        old = {
            "version": 2,
            "items": [
                {"id": "app-c", "type": "app", "path": "/tmp/c.desktop", "x": 417, "y": 233},
                {"id": "folder-a", "type": "folder", "name": "工具", "x": 721, "y": 355,
                 "children": ["/tmp/a.desktop", "/tmp/b.desktop"]},
            ],
        }
        migrated = migrate_layout(old)
        self.assertEqual(417, migrated["items"][0]["x"])
        self.assertEqual(233, migrated["items"][0]["y"])
        self.assertEqual("工具", migrated["items"][1]["name"])
        self.assertEqual(["/tmp/a.desktop", "/tmp/b.desktop"], migrated["items"][1]["children"])
        self.assertEqual(7, migrated["version"])

    def test_bad_primary_restores_deduplicated_last_good_without_dropping_custom_entries(self):
        source = PHONE_DESKTOP.read_text(encoding="utf-8")
        tree = ast.parse(source)
        wanted = {
            "app_id", "_item_id", "empty_layout", "layout_is_valid", "migrate_layout",
            "read_layout", "load_layout", "canonical_identity", "layout_item_identity",
            "deduplicate_layout_items", "retired_layout_item", "is_system_application_path",
            "managed_desktop_source_path", "layout_effective_path", "_desktop_has_marker",
            "desktop_entry_identity_fields", "legacy_managed_source_path",
        }
        body = [node for node in tree.body if isinstance(node, ast.Assign)]
        body.extend(
            node for node in tree.body
            if isinstance(node, ast.Import) and all(alias.name != "gi" for alias in node.names)
        )
        body.extend(
            node for node in tree.body
            if isinstance(node, ast.ImportFrom) and node.module != "gi.repository"
        )
        body.extend(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in wanted)
        namespace = {
            "Path": pathlib.Path,
            "json": json,
            "load_shell_common": lambda: None,
            "__file__": str(PHONE_DESKTOP),
            "log": lambda *_args: None,
        }
        exec(compile(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])), str(PHONE_DESKTOP), "exec"), namespace)
        with tempfile.TemporaryDirectory() as temp_dir:
            # Canonicalize the temp root: the product resolves candidate paths
            # before comparing them with SYSTEM_APPLICATION_DIR, so on hosts
            # where the temp directory sits behind a symlink (macOS: /var ->
            # /private/var) the unresolved form can never match.
            root = pathlib.Path(temp_dir).resolve()
            state_dir = root / "state"
            system_dir = root / "usr" / "share" / "applications"
            desktop = root / "home" / "user" / "Desktop"
            local_apps = root / "home" / "user" / ".local" / "share" / "applications"
            for directory in (state_dir, system_dir, desktop, local_apps):
                directory.mkdir(parents=True, exist_ok=True)
            namespace["SYSTEM_APPLICATION_DIR"] = system_dir
            namespace["DESKTOP_DIR"] = desktop
            namespace["LAYOUT_PATH"] = state_dir / "desktop-layout.json"
            namespace["LAST_GOOD_LAYOUT_PATH"] = state_dir / "desktop-layout.last-good.json"
            namespace["LAYOUT_PATH"].write_text("{not json", encoding="utf-8")

            system_firefox = system_dir / "ming-firefox.desktop"
            system_papyrus = system_dir / "papyrus.desktop"
            system_settings = system_dir / "ming-settings.desktop"
            system_edge = system_dir / "microsoft-edge.desktop"
            system_agent = system_dir / "openclaw.desktop"
            for launcher in (system_firefox, system_papyrus, system_settings, system_edge, system_agent):
                launcher.write_text("[Desktop Entry]\nType=Application\nName=Test\nExec=python -V\n", encoding="utf-8")

            browser_copy = desktop / "Firefox ESR.desktop"
            agent_copy = desktop / "Papyrus.desktop"
            settings_copy = desktop / "Ming 设置.desktop"
            for proxy, source_path in (
                (browser_copy, system_firefox),
                (agent_copy, system_papyrus),
                (settings_copy, system_settings),
            ):
                proxy.write_text(
                    "[Desktop Entry]\nType=Application\nName=Proxy\nExec=python -V\n"
                    "X-Ming-Managed=true\n",
                    encoding="utf-8",
                )

            user_papyrus = local_apps / "papyrus.desktop"
            user_edge = local_apps / "microsoft-edge.desktop"
            user_agent = local_apps / "openclaw.desktop"
            for launcher in (user_papyrus, user_edge, user_agent):
                launcher.write_text("[Desktop Entry]\nType=Application\nName=User\nExec=python -V\n", encoding="utf-8")
            modified_dir = desktop / "modified"
            modified_dir.mkdir()
            modified_legacy = modified_dir / "Ming 设置.desktop"
            modified_legacy.write_text(
                "[Desktop Entry]\nType=Application\nName=User Settings\nExec=python -c changed\nX-Ming-Managed=true\n",
                encoding="utf-8",
            )
            modified_source = modified_dir / "Firefox ESR.desktop"
            modified_source.write_text(
                "[Desktop Entry]\nType=Application\nName=User Browser\nExec=python -c changed\n"
                "X-Ming-Managed=true\nX-Ming-Source-Desktop=%s\n" % system_firefox,
                encoding="utf-8",
            )
            unmarked_desktop = modified_dir / "Papyrus.desktop"
            unmarked_desktop.write_text(
                "[Desktop Entry]\nType=Application\nName=User Agent\nExec=python -c custom\n",
                encoding="utf-8",
            )
            last_good = {
                "version": 7,
                "items": [
                    {"id": "browser-position", "type": "app", "path": str(system_firefox), "x": 34, "y": 92},
                    {"id": "browser-copy", "type": "app", "path": str(browser_copy), "x": 126, "y": 92},
                    {"id": "agent-position", "type": "app", "path": str(system_papyrus), "x": 218, "y": 92},
                    {"id": "agent-copy", "type": "app", "path": str(agent_copy), "x": 310, "y": 92},
                    {"id": "settings-position", "type": "app", "path": str(system_settings), "x": 402, "y": 92},
                    {"id": "settings-copy", "type": "app", "path": str(settings_copy), "x": 494, "y": 92},
                    {"id": "user-papyrus", "type": "app", "path": str(user_papyrus), "x": 34, "y": 200},
                    {"id": "user-edge", "type": "app", "path": str(user_edge), "x": 126, "y": 200},
                    {"id": "user-agent", "type": "app", "path": str(user_agent), "x": 218, "y": 200},
                    {"id": "modified-legacy", "type": "app", "path": str(modified_legacy), "x": 310, "y": 200},
                    {"id": "modified-source", "type": "app", "path": str(modified_source), "x": 402, "y": 200},
                    {"id": "unmarked-desktop", "type": "app", "path": str(unmarked_desktop), "x": 494, "y": 200},
                    {"id": "retired-edge", "type": "app", "path": str(system_edge), "x": 310, "y": 200},
                    {"id": "retired-agent", "type": "app", "path": str(system_agent), "x": 402, "y": 200},
                ],
            }
            namespace["LAST_GOOD_LAYOUT_PATH"].write_text(json.dumps(last_good), encoding="utf-8")
            restored = namespace["load_layout"]()
            namespace["LAST_GOOD_LAYOUT_PATH"].write_text(json.dumps({
                "version": 7,
                "items": [{
                    "id": "single-managed-copy",
                    "type": "app",
                    "path": str(browser_copy),
                    "x": 919,
                    "y": 515,
                    "pinned": True,
                }],
            }), encoding="utf-8")
            single_restored = namespace["load_layout"]()

        self.assertEqual(
            ["browser-copy", "agent-copy", "settings-copy", "user-papyrus", "user-edge", "user-agent",
             "modified-legacy", "modified-source", "unmarked-desktop"],
            [item["id"] for item in restored["items"]],
        )
        self.assertEqual(str(system_firefox), restored["items"][0]["path"])
        self.assertEqual((126, 92), (restored["items"][0]["x"], restored["items"][0]["y"]))
        self.assertEqual(str(system_papyrus), restored["items"][1]["path"])
        self.assertEqual(str(system_settings), restored["items"][2]["path"])
        restored_by_id = {item["id"]: item for item in restored["items"]}
        self.assertEqual(str(modified_legacy), restored_by_id["modified-legacy"]["path"])
        self.assertEqual(str(modified_source), restored_by_id["modified-source"]["path"])
        self.assertEqual(str(unmarked_desktop), restored_by_id["unmarked-desktop"]["path"])
        self.assertEqual("single-managed-copy", single_restored["items"][0]["id"])
        self.assertEqual(str(system_firefox), single_restored["items"][0]["path"])
        self.assertEqual((919, 515, True), (
            single_restored["items"][0]["x"],
            single_restored["items"][0]["y"],
            single_restored["items"][0]["pinned"],
        ))

    def test_sync_layout_canonicalizes_old_managed_copies_without_losing_positions(self):
        source = PHONE_DESKTOP.read_text(encoding="utf-8")
        tree = ast.parse(source)
        wanted = {
            "app_id", "legacy_desktop_entry", "read_app", "add_app_from_path",
            "canonical_identity", "deduplicate_apps", "load_apps", "empty_layout",
            "layout_is_valid", "_item_id", "layout_item_identity", "retired_layout_item",
            "deduplicate_layout_items", "migrate_layout", "read_layout", "load_layout",
            "_atomic_write_json", "save_layout", "next_position", "sync_layout",
            "_desktop_has_marker", "is_system_application_path", "managed_desktop_source_path",
            "layout_effective_path", "canonicalize_core_layout_item",
            "desktop_entry_identity_fields", "legacy_managed_source_path",
            "desktop_entry_dedup_fields", "normalized_desktop_exec_program",
            "desktop_entry_package_owners", "third_party_app_identity",
            "app_dedup_preference", "is_legacy_xfce_entry",
        }
        body = [node for node in tree.body if isinstance(node, ast.Assign)]
        body.extend(node for node in tree.body if isinstance(node, ast.Import) and all(alias.name != "gi" for alias in node.names))
        body.extend(node for node in tree.body if isinstance(node, ast.ImportFrom) and node.module != "gi.repository")
        body.extend(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in wanted)
        namespace = {"Path": pathlib.Path, "load_shell_common": lambda: None, "__file__": str(PHONE_DESKTOP), "log": lambda *_args: None}
        exec(compile(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])), str(PHONE_DESKTOP), "exec"), namespace)

        with tempfile.TemporaryDirectory() as temp_dir:
            root = pathlib.Path(temp_dir).resolve()
            system_dir = root / "usr" / "share" / "applications"
            desktop = root / "home" / "user" / "Desktop"
            state_dir = root / "state"
            for directory in (system_dir, desktop, state_dir):
                directory.mkdir(parents=True, exist_ok=True)

            def write_launcher(path, name):
                path.write_text("[Desktop Entry]\nType=Application\nName=%s\nExec=python -V\n" % name, encoding="utf-8")

            system_firefox = system_dir / "ming-firefox.desktop"
            system_papyrus = system_dir / "papyrus.desktop"
            write_launcher(system_firefox, "Firefox ESR")
            write_launcher(system_papyrus, "Papyrus")
            browser_copy = desktop / "Firefox ESR.desktop"
            agent_copy = desktop / "Papyrus.desktop"
            for proxy, source_path, name in (
                (browser_copy, system_firefox, "Firefox ESR"),
                (agent_copy, system_papyrus, "Papyrus"),
            ):
                write_launcher(proxy, name)
                with proxy.open("a", encoding="utf-8") as handle:
                    handle.write("X-Ming-Managed=true\n")

            managed_first = [
                    {"id": "old-browser", "type": "app", "path": str(browser_copy), "x": 777, "y": 333, "pinned": True},
                    {"id": "tools", "type": "folder", "name": "工具", "children": [str(agent_copy)], "x": 600, "y": 410, "pinned": True},
                    {"id": "new-browser", "type": "app", "path": str(system_firefox), "x": 34, "y": 92, "pinned": False},
                    {"id": "new-agent", "type": "app", "path": str(system_papyrus), "x": 126, "y": 92, "pinned": False},
            ]
            managed_later = [
                    {"id": "new-browser", "type": "app", "path": str(system_firefox), "x": 34, "y": 92, "pinned": False},
                    {"id": "new-agent", "type": "app", "path": str(system_papyrus), "x": 126, "y": 92, "pinned": False},
                    {"id": "old-browser", "type": "app", "path": str(browser_copy), "x": 777, "y": 333, "pinned": True},
                    {"id": "tools", "type": "folder", "name": "工具", "children": [str(agent_copy)], "x": 600, "y": 410, "pinned": True},
            ]
            namespace["SYSTEM_APPLICATION_DIR"] = system_dir
            namespace["DESKTOP_DIR"] = desktop
            namespace["APP_DIRS"] = [desktop, system_dir]
            namespace["LAYOUT_PATH"] = state_dir / "desktop-layout.json"
            namespace["LAST_GOOD_LAYOUT_PATH"] = state_dir / "desktop-layout.last-good.json"
            namespace["sync_files"] = lambda _layout: None
            for order, items in (("managed-first", managed_first), ("managed-later", managed_later)):
                with self.subTest(order=order):
                    layout = {"version": 7, "catalog_paths": [], "items": items}
                    namespace["LAYOUT_PATH"].write_text(json.dumps(layout), encoding="utf-8")
                    restored = namespace["sync_layout"]()
                    self.assertEqual(["old-browser", "tools"], [item["id"] for item in restored["items"]])
                    self.assertEqual(str(system_firefox), restored["items"][0]["path"])
                    self.assertEqual((777, 333, True), (restored["items"][0]["x"], restored["items"][0]["y"], restored["items"][0]["pinned"]))
                    self.assertEqual((600, 410), (restored["items"][1]["x"], restored["items"][1]["y"]))
                    self.assertEqual([str(system_papyrus)], restored["items"][1]["children"])

    def test_new_catalog_apps_are_marked_for_desktop_visibility(self):
        source = PHONE_DESKTOP.read_text(encoding="utf-8")
        fresh_block = source.split("for app in visible_apps:", 1)[1].split("items.append(app)", 1)[0]
        self.assertIn('newly_installed_paths.append(str(app["path"]))', fresh_block)
        self.assertIn('str(item["path"]) in set(layout.get("newly_installed_paths", []))', source)

    def test_layout_save_is_atomic_and_bad_primary_keeps_last_good(self):
        source = PHONE_DESKTOP.read_text(encoding="utf-8")
        tree = ast.parse(source)
        wanted = {
            "app_id", "_item_id", "empty_layout", "layout_is_valid", "migrate_layout",
            "read_layout", "load_layout", "_atomic_write_json", "save_layout",
            "layout_item_identity", "retired_layout_item", "deduplicate_layout_items",
            "is_system_application_path", "managed_desktop_source_path",
            "layout_effective_path", "_desktop_has_marker",
            "desktop_entry_identity_fields", "legacy_managed_source_path",
        }
        body = [node for node in tree.body if isinstance(node, ast.Assign)]
        body.extend(
            node for node in tree.body
            if isinstance(node, ast.Import) and all(alias.name != "gi" for alias in node.names)
        )
        body.extend(
            node for node in tree.body
            if isinstance(node, ast.ImportFrom) and node.module != "gi.repository"
        )
        body.extend(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in wanted)
        namespace = {
            "Path": pathlib.Path,
            "json": json,
            "load_shell_common": lambda: None,
            "__file__": str(PHONE_DESKTOP),
            "log": lambda *_args: None,
        }
        exec(compile(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])), str(PHONE_DESKTOP), "exec"), namespace)
        with tempfile.TemporaryDirectory() as temp_dir:
            state_dir = pathlib.Path(temp_dir)
            namespace["STATE_DIR"] = state_dir
            namespace["LAYOUT_PATH"] = state_dir / "desktop-layout.json"
            namespace["LAST_GOOD_LAYOUT_PATH"] = state_dir / "desktop-layout.last-good.json"
            good = {"version": 7, "items": [{"id": "good", "type": "app", "path": "/tmp/g.desktop", "x": 88, "y": 99}]}
            namespace["LAST_GOOD_LAYOUT_PATH"].write_text(json.dumps(good), encoding="utf-8")
            namespace["LAYOUT_PATH"].write_text("{not json", encoding="utf-8")
            loaded = namespace["load_layout"]()
            self.assertEqual("good", loaded["items"][0]["id"])
            self.assertTrue(namespace["save_layout"](good))
            written = json.loads(namespace["LAYOUT_PATH"].read_text(encoding="utf-8"))
            self.assertEqual(7, written["version"])
            self.assertEqual((88, 99), (written["items"][0]["x"], written["items"][0]["y"]))
            # An empty refresh must not destroy the last known-good snapshot.
            self.assertTrue(namespace["save_layout"]({"version": 7, "items": []}))
            backup = json.loads(namespace["LAST_GOOD_LAYOUT_PATH"].read_text(encoding="utf-8"))
            self.assertEqual("good", backup["items"][0]["id"])
            self.assertFalse(any(state_dir.glob("*.tmp")))

    def test_sync_files_preserves_user_desktop_entries_and_removes_only_managed(self):
        source = PHONE_DESKTOP.read_text(encoding="utf-8")
        tree = ast.parse(source)
        wanted = {
            "app_id", "safe_name", "legacy_desktop_entry", "read_app", "_desktop_has_marker", "_manifest_relative",
            "_mark_desktop_file", "copy_desktop", "is_system_application_path",
            "managed_desktop_source_path", "write_desktop_source_marker",
            "desktop_entry_identity_fields", "legacy_managed_source_path",
            "empty_desktop_manifest", "load_desktop_manifest", "save_desktop_manifest",
            "_atomic_write_json", "sync_files",
        }
        body = [node for node in tree.body if isinstance(node, ast.Assign)]
        body.extend(
            node for node in tree.body
            if isinstance(node, ast.Import) and all(alias.name != "gi" for alias in node.names)
        )
        body.extend(
            node for node in tree.body
            if isinstance(node, ast.ImportFrom) and node.module != "gi.repository"
        )
        body.extend(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in wanted)
        namespace = {
            "Path": pathlib.Path,
            "load_shell_common": lambda: None,
            "__file__": str(PHONE_DESKTOP),
            "log": lambda *_args: None,
        }
        exec(compile(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])), str(PHONE_DESKTOP), "exec"), namespace)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = pathlib.Path(temp_dir).resolve()
            desktop = root / "Desktop"
            source_dir = root / "source"
            source_dir.mkdir()
            app = source_dir / "alpha.desktop"
            app.write_text(
                "[Desktop Entry]\nType=Application\nName=Alpha\nExec=alpha\nIcon=utilities-terminal\n",
                encoding="utf-8",
            )
            desktop.mkdir()
            user = desktop / "my-own.desktop"
            user.write_text("[Desktop Entry]\nType=Application\nName=Mine\nExec=mine\n", encoding="utf-8")
            stale = desktop / "stale.desktop"
            stale.write_text(
                "[Desktop Entry]\nType=Application\nName=Stale\nExec=stale\nX-Ming-Managed=true\n",
                encoding="utf-8",
            )
            manifest = root / "desktop-generated-manifest.json"
            manifest.write_text(json.dumps({"version": 1, "marker": "X-Ming-Managed", "managed_files": ["stale.desktop"]}), encoding="utf-8")
            namespace["DESKTOP_DIR"] = desktop
            namespace["SYSTEM_APPLICATION_DIR"] = source_dir
            namespace["DESKTOP_MANIFEST_PATH"] = manifest
            layout = {"items": [{"id": "alpha", "type": "app", "path": str(app), "name": "Alpha", "pinned": True}]}
            namespace["sync_files"](layout)
            self.assertTrue(user.exists())
            self.assertFalse(stale.exists())
            generated = desktop / "Alpha.desktop"
            self.assertTrue(generated.exists())
            self.assertIn("X-Ming-Managed=true", generated.read_text(encoding="utf-8"))
            self.assertIn("X-Ming-Source-Desktop=%s" % app.resolve(), generated.read_text(encoding="utf-8"))
            self.assertEqual(app.resolve(), namespace["managed_desktop_source_path"](generated))
            self.assertIsNotNone(namespace["read_app"](generated))
            saved_manifest = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertIn("Alpha.desktop", saved_manifest["managed_files"])

    def test_drag_position_snaps_to_grid_and_stays_inside_workarea(self):
        source = PHONE_DESKTOP.read_text(encoding="utf-8")
        tree = ast.parse(source)
        body = [node for node in tree.body if isinstance(node, ast.Assign)]
        body.extend(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "clamp_grid_position")
        namespace = {"Path": pathlib.Path, "load_shell_common": lambda: None, "__file__": str(PHONE_DESKTOP)}
        exec(compile(ast.fix_missing_locations(ast.Module(body=body, type_ignores=[])), str(PHONE_DESKTOP), "exec"), namespace)
        clamp_grid_position = namespace["clamp_grid_position"]
        x, y = clamp_grid_position(-40, 9999, width=640, height=480)
        self.assertGreaterEqual(x, 34)
        self.assertGreaterEqual(y, 92)
        self.assertLessEqual(x, 640 - 82 - 34)
        self.assertLessEqual(y, 480 - 96 - 34)
        self.assertEqual((218, 292), clamp_grid_position(224, 311, width=640, height=480))

    def test_folder_merge_remains_pinned_and_keeps_children(self):
        self.assertIn('"pinned": True', self.phone[self.phone.index("def create_or_merge_folder"):self.phone.index("    def open_item", self.phone.index("def create_or_merge_folder"))])
        self.assertIn('target.setdefault("children", [])', self.phone)
        self.assertIn('"type": "folder"', self.phone)

    def test_cairo_draws_folder_visuals_and_folder_children_are_interactive(self):
        draw = self.phone[self.phone.index("    def draw_icon_fallback"):
                          self.phone.index("    def item_at", self.phone.index("    def draw_icon_fallback"))]
        self.assertIn('item.get("type") == "folder"', draw)
        self.assertIn('icon_name = "folder"', draw)
        folder = self.phone[self.phone.index("    def show_folder"):
                            self.phone.index("    def child_menu", self.phone.index("    def show_folder"))]
        self.assertIn('button.connect("clicked"', folder)
        self.assertIn('button.connect("button-press-event"', folder)

    def test_cairo_icon_renderer_falls_back_when_an_app_icon_is_missing(self):
        draw = self.phone[self.phone.index("    def draw_icon_fallback"):
                          self.phone.index("    def item_at", self.phone.index("    def draw_icon_fallback"))]
        self.assertIn('fallback_icon = "application-x-executable"', draw)
        self.assertIn("for candidate in (icon_name, fallback_icon):", draw)
        self.assertIn("pixbuf = icon_theme.load_icon(candidate, ICON_SIZE", draw)

    def test_normal_windows_are_opaque(self):
        for forbidden in [
            "inactive-opacity = 0.92",
            "active-opacity = 0.98",
            "frame-opacity = 0.90",
            '"85:class_g = \'Microsoft-edge\'"',
            '"90:class_g = \'Thunar\'"',
            '"90:class_g = \'Xfce4-terminal\'"',
        ]:
            self.assertNotIn(forbidden, self.desktop)
        for marker in [
            "inactive-opacity = 1.0",
            "active-opacity = 1.0",
            "frame-opacity = 1.0",
            'pkill -TERM -u "$(id -u)" -x xfce4-panel',
        ]:
            self.assertIn(marker, self.desktop)

    def test_phone_desktop_session_continuously_suppresses_xfce_panel(self):
        health = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-session-healthcheck"):
            self.desktop.index("\nMINGSESSIONHEALTH", self.desktop.index("cat > /usr/local/bin/ming-session-healthcheck"))
        ]
        for marker in (
            "xfce_panel_running()",
            "xfce_panel_window_visible()",
            "suppress_xfce_panel()",
            "xfce4-panel --quit",
            'pkill -TERM -u "$(id -u)" -x xfce4-panel',
            "suppress_xfce_panel || log",
            'MING_PANEL_RUNNING="${panel_running}"',
            '"xfce_panel": {',
        ):
            self.assertIn(marker, health)
        self.assertIn('or not payload["xfce_panel"]["running"]', health)

    def test_phone_desktop_disables_xfce_panel_before_session_restore(self):
        finalizer = FINALIZE_MODULE.read_text(encoding="utf-8")
        for source in (self.desktop, finalizer):
            self.assertIn("xfce4-session.xml", source)
            self.assertIn("xfce4-panel.desktop", source)
            self.assertIn("Hidden=true", source)
            self.assertIn("X-GNOME-Autostart-enabled=false", source)
        dock_script_start = self.desktop.index("cat > /usr/local/bin/ming-dock-only-init")
        dock_script = self.desktop[
            dock_script_start:
            self.desktop.index("\nMINGDOCKINIT", dock_script_start)
        ]
        self.assertIn(
            "xfconf-query -c xfce4-session -p /sessions/Failsafe/Client0_Command",
            dock_script,
        )
        dock_entry = self.desktop[
            self.desktop.index('cat > "${autostart_dir}/ming-dock-only.desktop"'):
            self.desktop.index("\nDOCKONLY", self.desktop.index('cat > "${autostart_dir}/ming-dock-only.desktop"'))
        ]
        self.assertIn("Exec=/usr/local/bin/ming-dock-only-init", dock_entry)

    def test_default_desktop_copies_record_managed_source_identity(self):
        finalizer = FINALIZE_MODULE.read_text(encoding="utf-8")
        copier = finalizer[
            finalizer.index("write_managed_launcher_copy()"):
            finalizer.index("reset_desktop_dir()")
        ]
        self.assertIn("X-Ming-Managed=true", copier)
        self.assertIn("X-Ming-Source-Desktop=", copier)
        self.assertIn("write_managed_launcher_copy", copier)

    def test_blank_desktop_press_is_consumed_before_release_context_menu(self):
        fixed = self.phone[self.phone.index("    def on_fixed_button_press"):
                           self.phone.index("    def on_fixed_motion", self.phone.index("    def on_fixed_button_press"))]
        self.assertIn("if not item:", fixed)
        self.assertIn("return True", fixed)

    def test_virtualbox_picom_profile_disables_animation_and_opacity(self):
        start = self.desktop.index("cat > /usr/local/bin/ming-picom")
        body_start = self.desktop.index("#!/usr/bin/env bash", start)
        picom = self.desktop[body_start:self.desktop.index("\nMINGPICOM", body_start)]
        self.assertIn("systemd-detect-virt", picom)
        self.assertIn("virtual-machine", picom)
        self.assertIn("picom-fallback.conf", picom)
        self.assertIn('config="${fallback_conf}"', picom)
        self.assertIn('reason="virtual-machine-xrender"', picom)
        fallback_start = self.desktop.index("picom-fallback.conf << 'PICOMFALLBACK'")
        fallback_body = self.desktop.index('backend = "xrender"', fallback_start)
        fallback = self.desktop[fallback_body:self.desktop.index("\nPICOMFALLBACK", fallback_body)]
        self.assertIn("vsync = false;", fallback)
        self.assertIn("fading = false;", fallback)
        self.assertIn("opacity = 1.0", fallback)
        self.assertIn("shadow = false", fallback)
        self.assertIn("corner-radius = 24;", fallback)
        self.assertIn("detect-rounded-corners = true;", fallback)
        self.assertNotIn('"window_type = \'dock\'"', fallback.split("rounded-corners-exclude", 1)[1])

    def test_thunar_final_menu_supports_deb_and_appimage_without_script_install(self):
        menu = self.desktop[self.desktop.index("configure_simplified_menus()"):
                            self.desktop.index("# ======================== Live 安装器脚本", self.desktop.index("configure_simplified_menus()"))]
        self.assertIn("<patterns>*.deb</patterns>", menu)
        self.assertIn("<patterns>*.AppImage;*.appimage</patterns>", menu)
        self.assertIn("ming-appimage-install-gui", menu)
        self.assertNotIn("*.run", menu)
        self.assertNotIn("*.sh", menu)

    def test_live_installer_session_uses_release_wallpaper_not_solid_fill(self):
        installer = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-installer-session"):
            self.desktop.index("\nKIOSK", self.desktop.index("cat > /usr/local/bin/ming-installer-session"))
        ]
        self.assertNotIn("xsetroot -solid '#0c1f1c'", installer)
        self.assertIn("ming-apply-wallpaper", installer)
        self.assertIn("xsetroot -solid '#eff7f2'", installer)
        self.assertIn("Live wallpaper failed", installer)
        self.assertNotIn("ming-apply-wallpaper /usr/share/backgrounds/ming-os/default.png || true", installer)
        # The fallback must be diagnosable instead of silent (2026-10-04 VM run).
        self.assertIn("/tmp/ming-installer-wallpaper.log", installer)

    def test_live_wallpaper_helper_decision_uses_only_the_desktop_layer(self):
        helper = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-apply-wallpaper"):
            self.desktop.index("\nAPPLYWALLPAPER", self.desktop.index("cat > /usr/local/bin/ming-apply-wallpaper"))
        ]
        # Own the display: the live session was observed running without DISPLAY,
        # which is what made xfdesktop die with "cannot open display:".
        self.assertIn('display="${DISPLAY:-:0}"', helper)
        self.assertIn("export DISPLAY=", helper)
        self.assertIn('xfdesktop --display "${display}"', helper)
        # A fresh live boot has an empty xfconf database, so the property sweep
        # alone matches nothing; the connector list is what hits the real monitor.
        self.assertIn("xrandr --listmonitors", helper)
        self.assertIn("Virtual-1", helper)
        self.assertIn("workspace0 workspace1", helper)
        # Audit B: success must follow a real desktop layer.  This xfdesktop never
        # sets _XROOTPMAP_ID, so that property cannot decide anything here.
        self.assertIn("desktop_layer_viewable() {", helper)
        self.assertIn("xprop -root XFCE_DESKTOP_WINDOW", helper)
        self.assertIn("Map State: IsViewable", helper)
        self.assertIn("phone_desktop_owns_wallpaper() {", helper)
        decision = helper.split("# Success must reflect real painting", 1)[1]
        self.assertIn("desktop_layer_viewable", decision)
        self.assertIn("phone_desktop_owns_wallpaper", decision)
        self.assertNotIn("root_pixmap()", decision)
        for line in decision.splitlines():
            if "root_pixmap_legacy" in line:
                self.assertIn("log_line", line, line)
        self.assertIn("wallpaper_log=/tmp/ming-installer-wallpaper.log", helper)
        # xfdesktop 4.20 indexes backdrops numerically (monitor0/monitor1); writing
        # connector names alone left the packaged desktop-base default in effect
        # (2026-10-04 VM phase 2 evidence).
        self.assertIn("monitors+=(0 1 screen Virtual-1", helper)
        self.assertIn('/image-show" -n -t bool -s true', helper)

    def test_shipped_backdrop_defaults_use_numeric_keys_and_a_real_file(self):
        xml = self.desktop.split(
            "xfce-perchannel-xml/xfce4-desktop.xml\" << 'DESKTOPCFG'", 1
        )[1].split("\nDESKTOPCFG", 1)[0]
        for numeric_key in ('name="monitor0"', 'name="monitor1"'):
            self.assertIn(numeric_key, xml)
        self.assertIn('name="image-show" type="bool" value="true"', xml)
        self.assertIn("/usr/share/backgrounds/ming-os/default.png", xml)
        # The packaged default points at a file this image does not ship; it must
        # not survive as an actual property value (the comment may name it).
        self.assertNotIn('value="/usr/share/images/desktop-base/default"', xml)

    def test_supervised_gui_children_get_a_normalised_display_environment(self):
        """No script that spawns a GUI child may rely on an inherited display."""
        for opener, marker in (
            ("cat > /usr/local/bin/ming-session-healthcheck << 'MINGSESSIONHEALTH'", "MINGSESSIONHEALTH"),
            ("cat > /usr/local/bin/ming-phone-desktop-watchdog << 'PHONEDESKWATCH'", "PHONEDESKWATCH"),
            ("cat > /usr/local/bin/ming-apply-appearance << 'APPLYAPPEARANCE'", "APPLYAPPEARANCE"),
            ("cat > /usr/local/bin/ming-installer-session << 'KIOSK'", "KIOSK"),
        ):
            with self.subTest(script=opener.split("/")[-1].split(" ")[0]):
                self.assertIn(opener, self.desktop)
                body = self.desktop.split(opener, 1)[1].split("\n" + marker, 1)[0]
                self.assertIn('export DISPLAY="${DISPLAY:-:0}"', body)
                self.assertIn(
                    'export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"', body
                )
                self.assertIn(
                    'export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=${XDG_RUNTIME_DIR}/bus}"',
                    body,
                )

    def test_live_installer_session_warns_when_xfwm4_is_missing(self):
        session = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-installer-session"):
            self.desktop.index("\nKIOSK", self.desktop.index("cat > /usr/local/bin/ming-installer-session"))
        ]
        self.assertIn('if command -v xfwm4 >/dev/null 2>&1; then', session)
        # Missing window manager must be audible at runtime, not silently skipped.
        self.assertIn("xfwm4 is missing", session)
        self.assertIn("no decorations/focus/EWMH", session)
        self.assertIn("/tmp/ming-installer-xfwm4.log", session)
        self.assertNotIn(
            'if command -v xfwm4 >/dev/null 2>&1; then\n'
            '    xfwm4 --replace >/tmp/ming-installer-xfwm4.log 2>&1 &\n'
            'fi',
            session,
        )

    def test_live_installer_session_starts_the_complete_desktop_stack(self):
        installer = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-installer-session"):
            self.desktop.index("\nKIOSK", self.desktop.index("cat > /usr/local/bin/ming-installer-session"))
        ]
        for marker in (
            "ming-desktop-organizer",
            "ming-session-healthcheck --session",
            "ming-window-manager-watchdog --session",
            "ming-live-notice",
            "notice_pid=",
            "kill \"${notice_pid}\"",
        ):
            self.assertIn(marker, installer)
        self.assertNotIn("pkill -f ming-live-notice", installer)

    def test_live_launcher_uses_a_restricted_root_helper(self):
        launcher = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-calamares-launcher << 'CALAMARESLAUNCHER'"):
            self.desktop.index("\nCALAMARESLAUNCHER", self.desktop.index("cat > /usr/local/bin/ming-calamares-launcher"))
        ]
        chooser = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-install-mode-chooser << 'INSTALLMODECHOOSER'"):
            self.desktop.index("\nINSTALLMODECHOOSER", self.desktop.index("cat > /usr/local/bin/ming-install-mode-chooser"))
        ]
        self.assertIn("ming-live-installer-root", launcher)
        self.assertIn("/usr/local/bin/ming-install-mode-chooser", launcher)
        self.assertIn("使用整块磁盘（自动配置系统与恢复布局）", chooser)
        self.assertIn("保留双系统（禁用 major A/B OTA）", chooser)
        self.assertIn("传统 BIOS / MBR（自动配置 A/B 布局）", chooser)
        self.assertIn("legacy_mbr", chooser)
        self.assertIn("self.blank_button.grab_focus()", chooser)
        self.assertNotIn("exec pkexec calamares -d", launcher)
        self.assertNotIn("sudo -n /usr/local/sbin/ming-calamares-preflight", launcher)
        self.assertNotIn("--radiolist", launcher)

    def test_legacy_mbr_mode_is_rejected_when_live_media_booted_as_uefi(self):
        launcher = self.desktop[
            self.desktop.index("cat > /usr/local/sbin/ming-live-installer-root << 'LIVEINSTALLERROOT'"):
            self.desktop.index("\nLIVEINSTALLERROOT", self.desktop.index("cat > /usr/local/sbin/ming-live-installer-root"))
        ]
        self.assertIn("legacy_mbr", launcher)
        self.assertIn("/sys/firmware/efi", launcher)
        self.assertIn("传统 BIOS / MBR", launcher)

    def test_installer_session_does_not_run_a_second_preflight(self):
        session = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-installer-session << 'KIOSK'"):
            self.desktop.index("\nKIOSK", self.desktop.index("cat > /usr/local/bin/ming-installer-session"))
        ]
        self.assertNotIn("prepare_calamares_runtime", session)
        self.assertNotIn("ming-calamares-preflight", session)

    def test_installer_session_creates_runtime_log_directory_before_launching_calamares(self):
        session = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-installer-session << 'KIOSK'"):
            self.desktop.index("\nKIOSK", self.desktop.index("cat > /usr/local/bin/ming-installer-session"))
        ]
        launch_index = session.index("/usr/local/bin/ming-calamares-launcher >/tmp/ming-installer/calamares.log")
        self.assertIn("install -d -m 1777 /tmp/ming-installer", session[:launch_index])

    def test_preflight_reapplies_selected_mode_before_live_verification(self):
        preflight = self.desktop[
            self.desktop.index("cat > /usr/local/sbin/ming-calamares-preflight"):
            self.desktop.index(
                "\nCALAMARESPREFLIGHT",
                self.desktop.index("cat > /usr/local/sbin/ming-calamares-preflight"),
            )
        ]
        self.assertLess(
            preflight.index("/usr/local/sbin/ming-install-mode write --mode"),
            preflight.index("/usr/local/sbin/ming-installer-verify live"),
        )

    def test_live_installer_notice_closes_only_after_calamares_window_is_seen(self):
        installer = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-installer-session"):
            self.desktop.index("\nKIOSK", self.desktop.index("cat > /usr/local/bin/ming-installer-session"))
        ]
        self.assertIn("wmctrl -lx", installer)
        self.assertIn("tolower($0) ~ /calamares/", installer)
        self.assertIn("ming os 安装程序", installer.casefold())
        self.assertIn("安装程序", installer)
        self.assertIn("wmctrl -i -r", installer)
        self.assertIn("wmctrl -x -a calamares.calamares", installer)
        self.assertIn("wmctrl -i -a", installer)
        self.assertLess(installer.index("tolower($0) ~ /calamares/"), installer.index('kill "${notice_pid}"'))
        self.assertIn("notice_pid=", installer)

    def test_live_window_probes_and_desktop_sync_are_bounded(self):
        notice = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-live-notice"):
            self.desktop.index("\nLIVENOTICE", self.desktop.index("cat > /usr/local/bin/ming-live-notice"))
        ]
        installer = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-installer-session"):
            self.desktop.index("\nKIOSK", self.desktop.index("cat > /usr/local/bin/ming-installer-session"))
        ]
        organizer = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-desktop-organizer"):
            self.desktop.index("\nDESKORG", self.desktop.index("cat > /usr/local/bin/ming-desktop-organizer"))
        ]
        self.assertIn("timeout=2", notice)
        self.assertIn("subprocess.TimeoutExpired", notice)
        self.assertIn("timeout --foreground 2s wmctrl -lx", installer)
        self.assertIn("timeout --foreground 2s wmctrl -i -r", installer)
        self.assertIn("timeout --foreground 8s ming-phone-desktop --sync", organizer)

    def test_live_notice_exposes_build_identity(self):
        notice = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-live-notice"):
            self.desktop.index("\nLIVENOTICE", self.desktop.index("cat > /usr/local/bin/ming-live-notice"))
        ]
        self.assertIn("/etc/ming-os-build.json", notice)
        self.assertIn("build_id", notice)


class DesktopPolishContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.phone = PHONE_DESKTOP.read_text(encoding="utf-8")
        cls.drawer = APP_DRAWER.read_text(encoding="utf-8")
        cls.settings = SETTINGS.read_text(encoding="utf-8")
        cls.apps = APPS_MODULE.read_text(encoding="utf-8")
        cls.desktop = DESKTOP_MODULE.read_text(encoding="utf-8")
        cls.ota = OTA_MODULE.read_text(encoding="utf-8")

    def test_plank_is_the_single_primary_dock(self):
        self.assertIn("Exec=/usr/local/bin/ming-session-healthcheck --session", self.desktop)
        self.assertIn("plank_window_visible", self.desktop)
        self.assertIn("IndicatorSize=4", self.desktop)
        self.assertIn("Offset=12", self.desktop)
        self.assertIn("MingDockProfile=2641-calm-glass-rail", self.desktop)
        self.assertIn('gsettings set "${plank_schema}" alignment center', self.desktop)
        self.assertIn('gsettings set "${plank_schema}" offset "${offset:-0}"', self.desktop)
        self.assertIn("UrgentBounceTime=420", self.desktop)
        self.assertNotIn("Exec=/usr/local/bin/ming-dock-watchdog --session", self.desktop)

    def test_virtualbox_parent_click_fallback_is_deduplicated(self):
        self.assertIn('self.fixed.connect("button-release-event", self.on_fixed_button_release)', self.phone)
        self.assertIn("dispatch_activation", self.phone)
        self.assertIn("activation_consumed", self.phone)

    def test_desktop_canvas_owns_mouse_and_touch_hit_testing(self):
        self.assertIn('self.fixed.connect("touch-event", self.on_fixed_touch)', self.phone)
        self.assertIn("def on_fixed_touch", self.phone)
        self.assertIn("self.fixed_touch_state = InteractionState()", self.phone)
        render = self.phone[self.phone.index("    def render(self):"):
                            self.phone.index("    def place_overlays", self.phone.index("    def render(self):"))]
        self.assertIn("DesktopTile(self, item)", render)
        self.assertIn("self.fixed.put(tile", render)

    def test_parent_click_fallback_translates_child_window_coordinates(self):
        self.assertIn("def fixed_event_coords", self.phone)
        self.assertIn("event_window.get_origin()", self.phone)
        self.assertIn("fixed_window.get_origin()", self.phone)
        self.assertIn('self.fixed.connect("button-press-event", self.on_fixed_button_press)', self.phone)
        self.assertIn('self.fixed.connect("motion-notify-event", self.on_fixed_motion)', self.phone)

    def test_root_window_events_fall_back_to_canvas_for_virtualbox_input(self):
        """No-window Gtk.Fixed children must not make the desktop inert.

        VirtualBox/Xrender can deliver an icon click to the toplevel desktop
        window instead of the transparent EventBox or Gtk.Fixed.  The root
        window therefore needs an explicit mouse/touch route to the same
        canvas state machine, including a live Cairo drag preview.
        """
        init = self.phone[
            self.phone.index("class PhoneDesktop"):
            self.phone.index("    @property\n    def window_origin")
        ]
        for marker in [
            'self.connect("button-press-event", self.on_window_button_press)',
            'self.connect("motion-notify-event", self.on_window_motion)',
            'self.connect("button-release-event", self.on_window_button_release)',
            'self.connect("touch-event", self.on_window_touch)',
        ]:
            self.assertIn(marker, init)
        self.assertIn("def on_window_button_press", self.phone)
        self.assertIn("def event_targets_root_canvas", self.phone)
        self.assertIn("def preview_drag", self.phone)
        fixed_motion = self.phone[
            self.phone.index("    def on_fixed_motion"):
            self.phone.index("    def on_fixed_button_release", self.phone.index("    def on_fixed_motion"))
        ]
        self.assertIn("self.preview_drag", fixed_motion)

    def test_compatibility_mouse_activation_is_deduplicated_by_item(self):
        self.assertIn("ACTIVATION_DEDUP_MS", self.phone)
        self.assertIn("item_key", self.phone)
        self.assertIn("event_time == previous_event_time", self.phone)

    def test_launch_feedback_has_a_bounded_window_aware_lifetime(self):
        self.assertIn("LAUNCH_FEEDBACK_TIMEOUT_MS = 4000", self.phone)
        self.assertIn("class LaunchFeedbackOverlay", self.phone)
        self.assertIn("window_is_ready", self.phone)
        self.assertIn("启动时间较长，应用会继续在后台打开", self.phone)

    def test_launch_feedback_bounds_long_titles_and_details_inside_its_fixed_area(self):
        overlay = self.phone[
            self.phone.index("class LaunchFeedbackOverlay"):
            self.phone.index("class WallpaperCanvas")
        ]
        self.assertIn("self.title.set_ellipsize(Pango.EllipsizeMode.END)", overlay)
        self.assertIn("self.title.set_max_width_chars(20)", overlay)
        self.assertIn("self.detail.set_lines(2)", overlay)
        self.assertIn("self.detail.set_ellipsize(Pango.EllipsizeMode.END)", overlay)

    def test_launch_feedback_window_probe_does_not_block_gtk(self):
        self.assertIn("def start_window_probe", self.phone)
        self.assertIn("threading.Thread(target=self.check_window_ready", self.phone)
        self.assertIn("GLib.idle_add(self.apply_window_probe", self.phone)
        self.assertIn("self.launch_feedback.set_sensitive(False)", self.phone)

    def test_phone_desktop_never_executes_launcher_argv_after_broker_failure(self):
        launch = self.phone[
            self.phone.index("def launch_item(item, source_rect=None):"):
            self.phone.index("def write_generated_core_launcher", self.phone.index("def launch_item"))
        ]
        self.assertIn("LAUNCH_PROXY", launch)
        self.assertIn('"--desktop-file"', launch)
        self.assertNotIn("subprocess.Popen(list(entry.argv)", launch)

    def test_render_keeps_idle_launch_feedback_hidden(self):
        self.assertIn("if not self.launch_feedback.item:", self.phone)
        self.assertIn("self.launch_feedback.hide()", self.phone)

    def test_compact_status_pill_keeps_its_38px_visual_minimum(self):
        compact_style = self.phone[
            self.phone.index(".status-compact-pill {"):
            self.phone.index(".status-compact-pill:hover")
        ]
        self.assertIn("min-height: 38px", compact_style)

    def test_phone_desktop_binds_win_key_to_status_widget_toggle(self):
        # The floating status widget was retired (PhoneDesktop.status is
        # None). The Win key must still be recognised and routed through the
        # single toggle entry point — and that entry must stay an explicit
        # no-op rather than silently regrowing widget logic.
        for marker in (
            "def is_status_widget_toggle_key",
            'self.connect("key-press-event", self.on_key_press)',
            "def on_key_press(self, _window, event)",
            "self.toggle_status_widget()",
        ):
            self.assertIn(marker, self.phone)
        # toggle_status_widget is a deliberate retired no-op whose body only
        # returns False. Assert that contract explicitly so any resurrection
        # of set_collapsed / self.status fails here first.
        toggle = re.search(
            r"def toggle_status_widget\(self\):\n(.*?)\n(?=\n    def )",
            self.phone,
            re.S,
        )
        self.assertIsNotNone(toggle, "toggle_status_widget not found")
        body = toggle.group(1)
        self.assertNotIn("set_collapsed", body)
        self.assertNotIn("self.status", body)
        self.assertIn("return False", body)

    def test_retired_floating_status_widget_does_not_come_back(self):
        """6724c3f retired the floating status widget; its remains are gone.

        The Win-key route into the retired toggle stays, but none of the widget
        implementation, its state marker or its dedup constant may reappear.
        """
        for retired in (
            "class StatusWidget",
            "class StatusSlider",
            "class ControlRequestState",
            "class ResourceMetricSampler",
            "STATUS_TOGGLE_DEDUP_SECONDS",
            "STATUS_WIDGET_COMPACT_WIDTH",
            "STATUS_WIDGET_COMPACT_HEIGHT",
            "STATUS_WIDGET_COMPACT_NARROW_WIDTH",
            "WIDGET_STATE_SCHEMA_VERSION",
            "COMPACT_BATTERY_REFRESH_SECONDS",
            "STATUS_SUMMARY_REFRESH_SECONDS",
            "STATUS_RESOURCE_REFRESH_SECONDS",
            "MING_WIDGET_MARK_ICON",
            "METRIC_MODES",
            "normalize_metric_mode",
            "read_resource_metric",
            "load_widget_state",
            "save_widget_state",
            "widget_state_path",
            "status_widget_overlay_geometry",
            "status_widget_compact_geometry",
            "self.status = None",
            "_last_status_toggle_at",
            "register_status_widget_pid",
        ):
            self.assertNotIn(retired, self.phone)
        self.assertIn("def is_status_widget_toggle_key", self.phone)
        self.assertIn("def toggle_status_widget", self.phone)

    def test_fullscreen_and_drawer_lower_the_dock_without_killing_plank(self):
        for marker in (
            "active_fullscreen_window",
            "drawer_window_visible",
            "apply_dock_immersive_state",
            "wmctrl -i -r \"${window_id}\" -b add,hidden,below",
            "wmctrl -i -r \"${window_id}\" -b remove,hidden,below",
        ):
            self.assertIn(marker, self.desktop)
        self.assertIn("apply_dock_immersive_state(True)", self.drawer)
        self.assertIn("apply_dock_immersive_state(False)", self.drawer)

    def test_power_helper_logs_inhibitors_and_falls_back_to_logind(self):
        opener = "cat > /usr/local/bin/ming-power-action << 'MINGPOWERACTION'"
        self.assertIn(opener, self.desktop)
        helper = self.desktop.split(opener, 1)[1].split("MINGPOWERACTION", 1)[0]
        for marker in (
            "systemd-inhibit --list",
            "xfce4-session-logout",
            "loginctl",
            "systemctl",
            "notify-send",
            "timeout --foreground",
            "/tmp/ming-power-action.log",
        ):
            self.assertIn(marker, helper)
        self.assertIn("reboot", helper)
        self.assertIn("poweroff", helper)
        self.assertIn("logout", helper)
        self.assertNotIn("sudo ", helper)

    def test_store_requires_package_readback_before_success(self):
        control = (ROOT / "assets" / "ming-store-control.py").read_text(encoding="utf-8")
        execute = control.split("    def _execute_request", 1)[1].split(
            "    def execute", 1
        )[0]
        self.assertIn("state = self._installed(package)", execute)
        self.assertIn("readback_failed", execute)
        self.assertLess(execute.index('self._journal(request, "readback")'),
                        execute.rindex('self._journal(request, "succeeded")'))

    def test_settings_and_app_library_fit_the_monitor_workarea(self):
        self.assertIn("responsive_window_size", self.settings)
        self.assertNotIn("self.set_default_size(1000, 700)", self.settings)
        self.assertIn("responsive_window_size", self.desktop)
        self.assertNotIn("self.set_default_size(840, 560)", self.desktop)

    def test_ota_resolves_home_before_user_paths(self):
        home_resolution = 'HOME="${HOME:-$(resolve_home)}"'
        user_config = 'readonly USER_CONFIG_DIR="${HOME}/.config/ming-update"'
        self.assertIn("resolve_home()", self.ota)
        self.assertIn(home_resolution, self.ota)
        self.assertLess(self.ota.index(home_resolution), self.ota.index(user_config))

    def test_privileged_ota_install_finds_unprivileged_manifest(self):
        self.assertIn("find_cached_manifest()", self.ota)
        self.assertIn("/home/*/.cache/ming-update/update_info.json", self.ota)
        major = self.ota[self.ota.index("major_install_with_home_backup()"):
                         self.ota.index("auto_shutdown_update()")]
        self.assertIn("manifest=$(find_cached_manifest)", major)

    def test_firefox_has_a_vm_safe_wrapper_without_retired_spark_runtime(self):
        wrapper = self.apps.split("<< 'MINGFIREFOX'\n", 1)[1].split("\nMINGFIREFOX", 1)[0]
        self.assertIn("firefox_args=(--new-instance)", wrapper)
        self.assertIn('exec firefox-esr "${firefox_args[@]}" "$@"', wrapper)
        self.assertNotIn("file://", wrapper)
        self.assertNotIn("ming-spark-store", self.apps)
        self.assertNotIn("MING_SPARK_LOG", self.apps)

    def test_firefox_is_excluded_from_compositor_borders(self):
        self.assertGreaterEqual(self.desktop.count("class_g = 'Firefox'"), 3)
        self.assertIn("shadow-exclude", self.desktop)
        self.assertIn("rounded-corners-exclude", self.desktop)


class InstallerBootContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = BASE_MODULE.read_text(encoding="utf-8")
        cls.desktop = DESKTOP_MODULE.read_text(encoding="utf-8")
        cls.build = BUILD_SCRIPT.read_text(encoding="utf-8")

    def test_installer_never_ejects_the_live_root_before_reboot(self):
        start = self.base.index("cat > /usr/local/sbin/ming-finish-install-reboot")
        end = self.base.index("FINISHREBOOT", start + 64)
        finish_script = self.base[start:end]
        self.assertNotIn("eject ", finish_script)
        self.assertIn("systemctl -i reboot", finish_script)
        self.assertIn("must not eject the mounted live medium", self.build)

    def test_identity_and_root_uuid_are_finalized_before_grub_install(self):
        settings_blocks = (
            self.base.split("cat > /etc/calamares/settings.conf << 'CALAMARESSETTINGS'", 1)[1]
            .split("CALAMARESSETTINGS", 1)[0],
            self.desktop.split("cat > /etc/calamares/settings.conf <<'SETTINGS'", 1)[1]
            .split("SETTINGS", 1)[0],
            self.desktop.split("cat > /etc/calamares/settings.conf << 'STATICCALASETTINGS'", 1)[1]
            .split("STATICCALASETTINGS", 1)[0],
        )
        expected_order = (
            "shellprocess@ming-identity",
            "shellprocess@ming-installed-desktop-gate",
            "shellprocess@ming-bootloader",
        )
        for settings in settings_blocks:
            with self.subTest(settings=settings[:40]):
                positions = [settings.index(step) for step in expected_order]
                self.assertEqual(sorted(positions), positions)

    def test_bios_grub_uses_target_environment_and_rejects_bad_config(self):
        start = self.base.index("install_bios_grub()")
        end = self.base.index("prefer_ming_uefi_boot()", start)
        bios_function = self.base[start:end]
        self.assertLess(
            bios_function.index('chroot "${root}" /usr/sbin/grub-install'),
            bios_function.index("command -v grub-install"),
        )
        self.assertIn("grub-script-check", self.base)
        self.assertIn("exit 22", self.base)

    def test_uefi_install_never_falls_back_to_bios_grub(self):
        start = self.base.index("if [ -d /sys/firmware/efi ]; then", self.base.index("install_uefi_grub()"))
        end = self.base.index("# A GRUB core", start)
        firmware_branch = self.base[start:end]
        uefi_branch, bios_branch = firmware_branch.split("\nelse\n", 1)
        self.assertNotIn("install_bios_grub", uefi_branch)
        self.assertNotIn("falling back to BIOS", uefi_branch)
        self.assertIn("install_uefi_grub", uefi_branch)
        self.assertIn("install_bios_grub", bios_branch)

    def test_bios_grub_requires_one_recursive_physical_disk_ancestor(self):
        self.assertIn("resolve_boot_disk()", self.base)
        start = self.base.index("resolve_boot_disk()")
        end = self.base.index("install_uefi_grub()", start)
        resolver = self.base[start:end]
        self.assertIn('lsblk -s -nrpo NAME,TYPE "${root_source}"', resolver)
        self.assertIn("physical_disks", resolver)
        self.assertIn('"${#physical_disks[@]}" -ne 1', resolver)
        self.assertIn('boot_disk="${physical_disks[0]}"', resolver)


class WinToggleAndLiveSessionContractTests(unittest.TestCase):
    """RC4 contracts for the Win-key toggle and the Live installer session."""

    @classmethod
    def setUpClass(cls):
        cls.phone = PHONE_DESKTOP.read_text(encoding="utf-8")
        cls.desktop = DESKTOP_MODULE.read_text(encoding="utf-8")

    def test_only_plain_super_binding_remains(self):
        shortcuts = self.desktop.split(
            "cat > \"/home/${MING_USER}/.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-keyboard-shortcuts.xml\" << 'KEYBOARDSHORTCUTSCFG'",
            1,
        )[1].split("KEYBOARDSHORTCUTSCFG", 1)[0]
        self.assertIn("&lt;Super&gt;", shortcuts)
        for retired in ("&lt;Super_L&gt;", "&lt;Super_R&gt;", "&lt;Super&gt;space"):
            self.assertNotIn(retired, shortcuts)
        appearance = self.desktop.split(
            "cat > /usr/local/bin/ming-apply-appearance << 'APPLYAPPEARANCE'", 1
        )[1].split("APPLYAPPEARANCE", 1)[0]
        self.assertIn("/commands/custom/<Super>", appearance)
        for retired in (
            "/commands/custom/<Super_L>",
            "/commands/custom/<Super_R>",
            "/commands/custom/<Super>space",
        ):
            self.assertNotIn(retired, appearance)

    def test_status_toggle_helper_targets_exactly_one_pid(self):
        toggle = self.desktop.split(
            "cat > /usr/local/bin/ming-status-widget-toggle << 'MINGSTATUSWIDGETTOGGLE'",
            1,
        )[1].split("MINGSTATUSWIDGETTOGGLE", 1)[0]
        self.assertIn("pid=", toggle)
        self.assertIn("head -n 1", toggle)
        self.assertNotIn("while read -r pid", toggle)
        self.assertEqual(toggle.count('kill -USR1 "${pid}"'), 1)
        self.assertIn("ming-phone-desktop.pid", toggle)
        self.assertIn("ps -o args=", toggle)
        self.assertIn("ming-phone-desktop*", toggle)
        self.assertIn('[[ "${process_count}" == "1" ]] || exit 0', toggle)

    def test_installer_session_survives_calamares_exit_and_notifies_user(self):
        session = self.desktop[
            self.desktop.index("cat > /usr/local/bin/ming-installer-session << 'KIOSK'"):
            self.desktop.index("\nKIOSK", self.desktop.index("cat > /usr/local/bin/ming-installer-session"))
        ]
        self.assertIn("launcher_status=\"$?\"", session)
        self.assertIn("安装器已关闭，可从桌面重新打开", session)
        self.assertIn("ming-live-notice", session)
        self.assertIn("session_alive_marker", session)
        self.assertNotIn("exec /usr/local/bin/ming-calamares-launcher", session)


class HardwareAndWirelessContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = BASE_MODULE.read_text(encoding="utf-8")
        cls.settings = SETTINGS.read_text(encoding="utf-8")
        cls.build = BUILD_SCRIPT.read_text(encoding="utf-8")

    def test_core_wifi_firmware_is_mandatory_and_validated(self):
        self.assertIn("install_required_wifi_firmware", self.base)
        for package in [
            "firmware-iwlwifi",
            "firmware-realtek",
            "firmware-atheros",
            "firmware-brcm80211",
        ]:
            self.assertIn(package, self.base)
            self.assertIn(package, self.build)

    def test_network_page_explains_empty_wifi_state(self):
        for marker in [
            "wifi_diagnostic_snapshot",
            "未检测到无线网卡",
            "缺少固件",
            "rfkill",
        ]:
            self.assertIn(marker, self.settings)
        wifi_helper = self.settings[self.settings.index("def wifi_diagnostic_snapshot"):
                                    self.settings.index("class MingSettings")]
        # The shared device controller supplies the localized rfkill detail.
        controller = (ROOT / "assets/ming-device-control.py").read_text(encoding="utf-8")
        self.assertIn("硬件无线开关或 BIOS", controller)
        self.assertIn("module.DeviceController().wifi_status()", wifi_helper)
        self.assertIn('self.wifi_diagnostic_row.set_subtitle(self.wifi_diagnostic["detail"])', self.settings)
        self.assertIn("lsusb", wifi_helper)
        self.assertIn("USB", wifi_helper)

    def test_hardware_page_lists_platform_and_bound_drivers(self):
        for marker in [
            "硬件状态",
            "设备卡片",
            "ming-hardware-status",
            "型号：%s · 驱动：%s · 建议：%s",
            "已识别", "驱动已加载", "尚未验证", "不适用", "功能受限",
            "脱敏摘要", "查看兼容报告",
        ]:
            self.assertIn(marker, self.settings)


if __name__ == "__main__":
    unittest.main()
