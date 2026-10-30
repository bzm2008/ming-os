import json
import os
import pathlib
import subprocess
import tempfile
import time
import unittest

def _unlink_if_exists(path):
    """Python 3.6 compatible _unlink_if_exists(Path).

    Removes file at path; silently ignores FileNotFoundError.
    Other OSError exceptions (permissions, I/O errors) are propagated.
    """
    try:
        path.unlink()
    except FileNotFoundError:
        pass


ROOT = pathlib.Path(__file__).resolve().parents[1]
DESKTOP = (ROOT / "modules" / "03_desktop.sh").read_text(encoding="utf-8")
PHONE = (ROOT / "assets" / "ming-phone-desktop.py").read_text(encoding="utf-8")
DRAWER = (ROOT / "assets" / "ming-app-drawer.py").read_text(encoding="utf-8")


def generated_script(start_marker, end_marker):
    return DESKTOP.split(start_marker, 1)[1].split(end_marker, 1)[0].lstrip("\n")


class DesktopSessionStabilityContracts(unittest.TestCase):
    def test_session_lifecycle_uses_one_ready_marker_and_cleans_stale_state(self):
        session = generated_script(
            "cat > /usr/local/bin/ming-session-healthcheck << 'MINGSESSIONHEALTH'",
            "MINGSESSIONHEALTH",
        )
        for marker in (
            "session_ready_file",
            "session_pid_file",
            "session_lock_file",
            "cleanup_stale_session_state",
            "trap 'cleanup_session_state' EXIT",
        ):
            self.assertIn(marker, session)
        self.assertIn("session_ready_file=", session)
        self.assertNotIn('rm -f "${HOME}/.cache/ming-os/ming-phone-desktop.ready"', session)

    def test_duplicate_recovery_keeps_one_pid_for_each_managed_component(self):
        session = generated_script(
            "cat > /usr/local/bin/ming-session-healthcheck << 'MINGSESSIONHEALTH'",
            "MINGSESSIONHEALTH",
        )
        for marker in (
            "keep_one_process",
            "stop_duplicate_phone_desktops",
            "stop_duplicate_plank",
            "stop_duplicate_picom",
            "pgrep -u",
            "kill -TERM",
        ):
            self.assertIn(marker, session)
        for function_name in ("stop_duplicate_phone_desktops", "stop_duplicate_plank", "stop_duplicate_picom"):
            body = session.split(function_name + "() {", 1)[1].split("\n}", 1)[0]
            self.assertIn("keep_one_process", body)
            self.assertNotIn("pkill", body)

    def test_failure_path_explicitly_starts_xfdesktop_without_touching_user_apps(self):
        session = generated_script(
            "cat > /usr/local/bin/ming-session-healthcheck << 'MINGSESSIONHEALTH'",
            "MINGSESSIONHEALTH",
        )
        self.assertIn("start_xfdesktop_fallback", session)
        self.assertIn("Ming Phone Desktop startup failed; using xfdesktop fallback", session)
        self.assertNotIn("pkill -x wps", session)
        self.assertNotIn("pkill -x quark", session)

    def test_write_metrics_embedded_python_is_syntax_valid(self):
        session = generated_script(
            "cat > /usr/local/bin/ming-session-healthcheck << 'MINGSESSIONHEALTH'",
            "MINGSESSIONHEALTH",
        )
        python_source = session.split("python3 - <<'PY'", 1)[1].split("\nPY", 1)[0]
        compile(python_source, "ming-session-healthcheck.write_metrics", "exec")

    def test_sample_interface_emits_process_rss_json(self):
        session = generated_script(
            "cat > /usr/local/bin/ming-session-healthcheck << 'MINGSESSIONHEALTH'",
            "MINGSESSIONHEALTH",
        )
        self.assertIn("sample_processes", session)
        self.assertIn("--sample", session)
        self.assertIn('"rss_kib"', session)
        self.assertIn('"pid"', session)

    def test_phone_and_drawer_share_session_lifecycle_contract(self):
        for source in (PHONE, DRAWER):
            self.assertIn("ming-session-healthcheck", source)
            self.assertIn("session_ready", source)

    def test_taskbar_visibility_requires_a_mapped_dock_window(self):
        """Audit A: a missing probe tool must fail the check, never pass it."""
        session = generated_script(
            "cat > /usr/local/bin/ming-session-healthcheck << 'MINGSESSIONHEALTH'",
            "MINGSESSIONHEALTH",
        )
        probe = session.split("taskbar_window_visible() {", 1)[1].split("\n}", 1)[0]
        self.assertNotIn("|| return 0", probe)  # no self-accepting branch
        self.assertIn("wmctrl is unavailable", probe)
        self.assertIn("xwininfo -id", probe)
        self.assertIn("Map State", probe)
        self.assertIn("Absolute upper-left", probe)
        self.assertIn("_NET_WM_STATE_HIDDEN", probe)
        self.assertIn("_NET_WM_WINDOW_TYPE_DOCK", probe)
        # The JSON states what "visible" does and does not claim (audit E).
        self.assertIn('"visible_probe"', session)
        self.assertIn("xid+mapstate+geometry+ewmh+dock-type", session)
        self.assertIn("NOT a", session)

    def test_visibility_probes_never_accept_a_missing_wmctrl(self):
        """Audit A applies to every probe that feeds the JSON contract."""
        session = generated_script(
            "cat > /usr/local/bin/ming-session-healthcheck << 'MINGSESSIONHEALTH'",
            "MINGSESSIONHEALTH",
        )
        self.assertNotIn("wmctrl >/dev/null 2>&1 || return 0", session)
        self.assertIn("dock visibility probe inconclusive", session)
        watchdog = generated_script(
            "cat > /usr/local/bin/ming-dock-watchdog << 'MINGDOCKWATCH'", "MINGDOCKWATCH"
        )
        probe = watchdog.split("dock_window_visible() {", 1)[1].split("\n}", 1)[0]
        self.assertNotIn("|| return 0", probe)
        self.assertIn("command -v wmctrl >/dev/null 2>&1 || return 1", probe)

    def test_taskbar_visibility_probe_behaviour_with_stub_tools(self):
        """Direct evidence for audit A: run the extracted probe against stubs."""
        session = generated_script(
            "cat > /usr/local/bin/ming-session-healthcheck << 'MINGSESSIONHEALTH'",
            "MINGSESSIONHEALTH",
        )
        probe_body = session.split("taskbar_window_visible() {", 1)[1].split("\n}", 1)[0]
        probe = "taskbar_window_visible() {" + probe_body + "\n}"

        def stubs(state="", window_type="_NET_WM_WINDOW_TYPE_DOCK",
                  map_state="IsViewable", pos_x=230):
            return {
                "wmctrl": "printf '%s\\n' '0x03400007  0 ming-taskbar.Ming-taskbar  host Ming Taskbar'\n",
                "xwininfo": (
                    'if [ "$1" = "-root" ]; then printf "Width: 1280\\nHeight: 800\\n"; exit 0; fi\n'
                    f'printf "Map State: {map_state}\\nAbsolute upper-left X: {pos_x}\\n'
                    'Absolute upper-left Y: 734\\nWidth: 820\\nHeight: 56\\n"\n'
                ),
                "xprop": (
                    'case "$*" in\n'
                    f'  *_NET_WM_STATE*) printf "_NET_WM_STATE(ATOM) = {state}\\n" ;;\n'
                    f'  *_NET_WM_WINDOW_TYPE*) printf "_NET_WM_WINDOW_TYPE(ATOM) = {window_type}\\n" ;;\n'
                    "esac\n"
                ),
            }

        with tempfile.TemporaryDirectory() as tmp:
            bindir = pathlib.Path(tmp, "bin")
            bindir.mkdir()
            harness = pathlib.Path(tmp, "harness.sh")
            harness.write_text(
                "log() { printf '[log] %s\\n' \"$*\"; }\n"
                "taskbar_running() { return 0; }\n"
                'x11_call() { "$@"; }\n'
                + probe
                + "\ntaskbar_window_visible\n"
            )

            def run(stub_set, minimal_path):
                for stale in bindir.iterdir():
                    stale.unlink()
                for name, body in stub_set.items():
                    script = bindir / name
                    script.write_text("#!/bin/sh\n" + body)
                    script.chmod(0o755)
                path = str(bindir) if minimal_path else f"{bindir}:/usr/bin:/bin"
                return subprocess.run(
                    ["/bin/bash", str(harness)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True,
                    env=dict(os.environ, PATH=path),
                )

            # No wmctrl on a minimal PATH: must fail loudly, not self-accept.
            missing = run({}, minimal_path=True)
            self.assertNotEqual(0, missing.returncode, missing.stdout)
            self.assertIn("wmctrl is unavailable", missing.stdout + missing.stderr)

            # A mapped, on-screen dock window is the only accepted shape.
            accepted = run(stubs(), minimal_path=False)
            self.assertEqual(0, accepted.returncode, accepted.stdout + accepted.stderr)

            for name, kwargs, expected in (
                ("hidden", {"state": "_NET_WM_STATE_HIDDEN"}, "is hidden"),
                ("off-screen", {"pos_x": 5000}, "off-screen"),
                ("not-a-dock", {"window_type": "_NET_WM_WINDOW_TYPE_NORMAL"}, "not a dock window"),
                ("unmapped", {"map_state": "IsUnMapped"}, "not viewable"),
            ):
                with self.subTest(case=name):
                    result = run(stubs(**kwargs), minimal_path=False)
                    self.assertNotEqual(0, result.returncode, result.stdout)
                    self.assertIn(expected, result.stdout + result.stderr)

    def test_taskbar_visibility_failure_path_backs_off_instead_of_retrying_forever(self):
        """The 2026-10-04 VM run retried the taskbar repair every ~25s forever."""
        session = generated_script(
            "cat > /usr/local/bin/ming-session-healthcheck << 'MINGSESSIONHEALTH'",
            "MINGSESSIONHEALTH",
        )
        self.assertIn("taskbar_in_cooldown() {", session)
        self.assertIn("taskbar_repair_cooldown=60", session)
        start = session.split("start_taskbar_dock() {", 1)[1].split("\n}", 1)[0]
        self.assertIn("taskbar_in_cooldown", start)          # skip while cooling down
        self.assertIn('>"${taskbar_cooldown_file}"', start)  # record the failure
        self.assertIn('rm -f "${taskbar_cooldown_file}"', start)  # clear on success
        self.assertIn("next repair in ${taskbar_repair_cooldown}s", start)
        # A fresh session must still get one real attempt.
        startup = session.split("startup_once() {", 1)[1].split("\n}", 1)[0]
        self.assertIn('rm -f "${taskbar_cooldown_file}"', startup)

    def test_retired_plank_fallback_claim_is_gone(self):
        """Plank is purged by this module, so no dock fallback can exist."""
        self.assertNotIn("Plank fallback remains available", DESKTOP)
        self.assertIn("no dock fallback is installed", DESKTOP)

    def test_supervisors_stop_xfdesktop_once_the_phone_desktop_is_ready(self):
        """Restored behaviour: the phone desktop is the visible desktop layer."""
        health = generated_script(
            "cat > /usr/local/bin/ming-session-healthcheck << 'MINGSESSIONHEALTH'",
            "MINGSESSIONHEALTH",
        )
        watchdog = generated_script(
            "cat > /usr/local/bin/ming-phone-desktop-watchdog << 'PHONEDESKWATCH'",
            "PHONEDESKWATCH",
        )
        self.assertIn("stop_xfdesktop_after_phone_ready() {", health)
        self.assertIn("stop_xfdesktop() {", watchdog)
        for script in (health, watchdog):
            self.assertIn("xfdesktop --quit", script)
        # The "keep it resident as backdrop owner" detour is fully removed.
        self.assertNotIn("keep_xfdesktop_backdrop_owner", DESKTOP)
        self.assertNotIn("ensure_xfdesktop_backdrop_owner", DESKTOP)
        # ... but the task-6 GUI environment hardening must survive the revert.
        for script in (health, watchdog):
            self.assertIn('export DISPLAY="${DISPLAY:-:0}"', script)
            self.assertIn("DBUS_SESSION_BUS_ADDRESS", script)

    def test_backdrop_diagnostics_use_the_desktop_window_not_the_legacy_pixmap(self):
        """xfdesktop 4.20 never sets _XROOTPMAP_ID: it was a false defect signal."""
        session = generated_script(
            "cat > /usr/local/bin/ming-session-healthcheck << 'MINGSESSIONHEALTH'",
            "MINGSESSIONHEALTH",
        )
        self.assertIn('"backdrop": {', session)
        # The real signal is the desktop window this xfdesktop paints into,
        # confirmed to be mapped.
        self.assertIn("xprop -root XFCE_DESKTOP_WINDOW", session)
        self.assertIn("xwininfo -id", session)
        self.assertIn("Map State: IsViewable", session)
        self.assertIn('"desktop_window_viewable"', session)
        # _XROOTPMAP_ID may only survive as clearly-labelled reference data.
        self.assertIn('"root_pixmap_legacy"', session)
        self.assertIn("root_pixmap_legacy=", session)
        self.assertNotIn('"pixmap_present"', session)
        self.assertIn("MING_WALLPAPER_PRESENT", session)
        # "painted_by" states who is responsible for the visible background.
        self.assertIn('"painted_by"', session)
        self.assertIn("backdrop_painted_by=phone-desktop", session)
        self.assertIn("backdrop_painted_by=xfdesktop", session)
        # The legacy root pixmap does reach the JSON, explicitly labelled as
        # legacy reference data only (adversarial audit D').
        self.assertIn('"root_pixmap_legacy": os.environ.get("MING_ROOT_PIXMAP_LEGACY"', session)
        # Still advisory: presentation must not gate session health.
        healthy = session.split('payload["healthy"] = (', 1)[1].split("\n)", 1)[0]
        self.assertNotIn("backdrop", healthy)
        self.assertNotIn("desktop_window", healthy)

    def test_live_wallpaper_helper_never_accepts_process_liveness(self):
        """Audit A': both the timeout branch and the ready marker produced exit 0."""
        helper = generated_script(
            "cat > /usr/local/bin/ming-apply-wallpaper << 'APPLYWALLPAPER'", "APPLYWALLPAPER"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            bindir = root / "bin"
            bindir.mkdir()
            home = root / "home"
            marker = home / ".cache" / "ming-os" / "ming-phone-desktop.ready"
            marker.parent.mkdir(parents=True)
            wallpaper = root / "default.png"
            wallpaper.write_bytes(b"\x89PNG\r\n\x1a\n")
            script = root / "ming-apply-wallpaper"
            script.write_text(helper)

            stubs = {
                "sleep": "exit 0\n",
                "xfconf-query": "exit 0\n",
                "xfdesktop": "exit 0\n",
                "xrandr": "printf 'Monitors: 1\\n 0: +*Virtual-1 1280/340x800/190+0+0  Virtual-1\\n'\n",
                "xwininfo": 'printf "Map State: %s\\n" "${STUB_MAP_STATE:-IsViewable}"\n',
                "xprop": (
                    'case "$*" in\n'
                    '  *XFCE_DESKTOP_WINDOW*) [ -n "${STUB_DESKTOP_WINDOW:-}" ] && '
                    'printf "XFCE_DESKTOP_WINDOW(WINDOW): window id # %s\\n" "$STUB_DESKTOP_WINDOW"; exit 0 ;;\n'
                    '  *_XROOTPMAP_ID*) printf "_XROOTPMAP_ID(PIXMAP): pixmap id # 0x0\\n"; exit 0 ;;\n'
                    "esac\nexit 0\n"
                ),
                "pgrep": (
                    'case "$*" in\n'
                    '  *xfdesktop*) exit "${STUB_XFDESKTOP:-1}" ;;\n'
                    '  *ming-phone-desktop*) exit "${STUB_PHONE:-1}" ;;\n'
                    "esac\nexit 1\n"
                ),
            }
            for name, body in stubs.items():
                stub = bindir / name
                stub.write_text("#!/bin/sh\n" + body)
                stub.chmod(0o755)

            def run(env_extra):
                env = dict(
                    os.environ,
                    HOME=str(home),
                    PATH=f"{bindir}:/usr/bin:/bin",
                    DISPLAY=":0",
                    **env_extra,
                )
                return subprocess.run(
                    ["/bin/bash", str(script), str(wallpaper)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True,
                    env=env,
                    timeout=60,
                )

            # (a) xfdesktop merely running while no desktop layer is ever mapped.
            _unlink_if_exists(marker)
            result = run({"STUB_XFDESKTOP": "0", "STUB_PHONE": "1"})
            self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertIn("no viewable desktop layer", result.stderr)

            # (b) stale ready marker with no live phone desktop must not pass.
            marker.write_text("2026-10-05T00:00:00")
            stale = time.time() - 600
            os.utime(marker, (stale, stale))
            result = run({"STUB_XFDESKTOP": "1", "STUB_PHONE": "1"})
            self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)

            # (c) live phone desktop plus a fresh marker legitimately owns it.
            marker.write_text("2026-10-05T00:00:00")
            result = run({"STUB_XFDESKTOP": "1", "STUB_PHONE": "0"})
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertIn("phone desktop owns the wallpaper", result.stderr)


if __name__ == "__main__":
    unittest.main()
