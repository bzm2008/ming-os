import json
import pathlib
import subprocess
import tempfile
import unittest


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
        # Still advisory: presentation must not gate session health.
        healthy = session.split('payload["healthy"] = (', 1)[1].split("\n)", 1)[0]
        self.assertNotIn("backdrop", healthy)
        self.assertNotIn("desktop_window", healthy)


if __name__ == "__main__":
    unittest.main()
