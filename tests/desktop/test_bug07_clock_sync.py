"""Bug 07 regression: the settings time page must report structured truth.

Symptom (user acceptance, 26.4.1 RC4)
    "设置中的校时服务仍显示异常" -- the settings page always claims the time
    sync service is broken, even when it is fine, and never says why.

Old root cause
    The page read a single boolean-ish state and collapsed every distinct cause
    (network still waiting, service not started, D-Bus unavailable, real
    failure) into one "异常" message.  There was no way to tell a transient wait
    from a genuine fault.

New architecture solution
    Settings reads a structured three-state-plus-reasons snapshot
    (``state`` in ``synced|waiting_network|service_inactive|dbus_unavailable|
    failed``, plus ``synchronized``/``service``/``network``/``error``) from the
    ``ming-time-sync status --json`` helper, which itself derives from systemd
    and ``timedatectl``.  The UI must agree with that snapshot semantically and
    must never show a bare "异常" without a readable reason.

Contract document
    docs/reports/ming-os-26.4.1-rc4-user-acceptance-findings-2026-08-30.md
      -- 新增问题 #7 「设置中的校时服务仍显示异常」
      -- 待复现: 「需读取校时 helper 的结构化状态和实际 systemd/DBus 返回值」
    docs/superpowers/specs/2026-08-25-ming-mint-ui-unification-design.md
      -- settings status rows: structured state + reason

Assertions compare the UI text against the *actual* ``timedatectl show`` output
semantically (not textually): enabled/NTP, service activity, synchronised flag,
and -- when a last-sync timestamp is shown -- its distance from the system
clock.  A failure state must carry a readable reason.

Skipped when ``timedatectl`` or the settings app is unavailable, or when the
settings UI cannot be introspected.
"""

import pathlib
import re
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import harness  # noqa: E402


BUG = "bug07-clock-sync"

#: Legal structured states published by ming-time-sync (see modules/01_base.sh).
LEGAL_STATES = ("synced", "waiting_network", "service_inactive",
                "dbus_unavailable", "failed")

#: States that mean "the page may show a problem", each of which must carry a
#: reason.  ``failed`` is the one that used to render as a bare "异常".
PROBLEM_STATES = ("dbus_unavailable", "failed")

#: UI strings the settings page renders per state (assets/ming-settings.py
#: apply_time_sync_status).  Used to map UI text back to a state.
UI_STATE_MARKERS = {
    "synced": ("已自动校时", "时间已通过网络同步", "synced", "synchronized"),
    "waiting_network": ("等待网络校时", "网络连接后会自动重试",
                        "正在等待校时服务响应", "waiting"),
    "service_inactive": ("校时服务尚未启动", "重新启动网络校时服务",
                         "service_inactive", "inactive"),
    "dbus_unavailable": ("系统通信服务暂不可用", "系统通信服务恢复后",
                         "dbus_unavailable", "dbus"),
    "failed": ("校时服务异常", "无法读取系统校时服务", "failed", "error"),
}

#: A bare failure message with no explanation -- the reported bug.
BARE_FAILURE_PATTERN = re.compile(
    r"^\s*(异常|失败|错误|error|failed|unknown|不可用)\s*[。.!]?\s*$",
    re.IGNORECASE)

#: Maximum tolerated skew between a "last sync" timestamp in the UI and the
#: system clock, in seconds (two days: sync happens at least daily).
MAX_LAST_SYNC_SKEW_SECONDS = 2 * 24 * 3600

#: Time allowed for the settings time page to populate.
PAGE_LOAD_TIMEOUT = 20.0


def _settings_argv():
    """Resolve the settings app command.

    Degrades: returns ``None`` when settings is not installed.
    """
    for name in ("ming-settings", "ming-control-center"):
        path = harness.component_path(name)
        if path:
            return [path]
    for candidate in ("ming-settings", "ming-control-center"):
        found = harness.tool(candidate)
        if found:
            return [found]
    script = harness.ASSETS_DIR / "ming-settings.py"
    if script.is_file():
        return [sys.executable, str(script)]
    return None


def _time_sync_helper():
    """Path of the ``ming-time-sync`` helper, or ``None``."""
    return harness.component_path("ming-time-sync") or harness.tool("ming-time-sync")


def preconditions():
    """Preconditions as ``(name, predicate, detail)`` tuples."""
    return [
        ("x11_display", harness.x11_available,
         "no reachable X server on $DISPLAY"),
        ("settings_installed", lambda: _settings_argv() is not None,
         "ming-settings is not installed"),
        ("timedatectl", harness.timedatectl_available,
         "`timedatectl show` does not work: the structured system truth this "
         "test compares against is unavailable"),
        ("time_sync_helper", lambda: _time_sync_helper() is not None,
         "the ming-time-sync helper is not installed, so the structured "
         "snapshot cannot be read"),
        ("atspi", harness.accessibility_available,
         "pyatspi/AT-SPI is required to read the settings page text"),
    ]


def _skip_reason():
    failures = harness.precondition_failures(preconditions())
    return "; ".join(failures) if failures else ""


_SKIP = _skip_reason()


def read_timedatectl():
    """Structured truth from ``timedatectl show`` as a dict.

    Keys are the ``timedatectl`` property names (``NTP``, ``NTPSynchronized``,
    ``Timezone``, ``LocalRTC``...).  Values are raw strings.

    Degrades: raises :class:`HarnessUnavailable` when ``timedatectl`` is missing
    or fails, so the test skips rather than inventing expectations.
    """
    path = harness.require_tool("timedatectl", "structured system time state")
    result = harness.run([path, "show"], timeout=15)
    if not result.ok:
        raise harness.HarnessUnavailable(
            "`timedatectl show` failed (rc=%s): %s"
            % (result.rc, (result.err or result.out).strip()[:300]))
    properties = {}
    for line in result.out.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        properties[key.strip()] = value.strip()
    if not properties:
        raise harness.HarnessUnavailable(
            "`timedatectl show` produced no key=value output")
    return properties


def service_state():
    """``systemctl is-active systemd-timesyncd`` output, or ``"unknown"``.

    Degrades: returns ``"unknown"`` when systemctl is missing or fails.
    """
    path = harness.tool("systemctl")
    if not path:
        return "unknown"
    result = harness.run([path, "is-active", "systemd-timesyncd"], timeout=10)
    return (result.out or "").strip() or "unknown"


def read_helper_snapshot():
    """Structured snapshot from ``ming-time-sync status --json``.

    Degrades: raises :class:`HarnessUnavailable` when the helper is missing or
    does not emit JSON.
    """
    helper = _time_sync_helper()
    if not helper:
        raise harness.HarnessUnavailable("ming-time-sync is not installed")
    result = harness.run([helper, "status", "--json"], timeout=20)
    if not result.ok:
        raise harness.HarnessUnavailable(
            "`ming-time-sync status --json` failed (rc=%s): %s"
            % (result.rc, (result.err or result.out).strip()[:300]))
    import json
    try:
        snapshot = json.loads(result.out)
    except ValueError:
        raise harness.HarnessUnavailable(
            "`ming-time-sync status --json` did not print JSON: %r"
            % result.out[:300])
    if not isinstance(snapshot, dict):
        raise harness.HarnessUnavailable(
            "ming-time-sync status is not a JSON object: %r" % (snapshot,))
    return snapshot


def _page_text(nodes):
    """All visible text from the settings accessibility tree, joined."""
    parts = []
    for node in nodes:
        if not node.get("showing"):
            continue
        for key in ("name", "description"):
            value = (node.get(key) or "").strip()
            if value:
                parts.append(value)
    return " | ".join(parts)


def _state_from_ui_text(text):
    """Best-effort mapping of rendered UI text back to a structured state."""
    for state, markers in UI_STATE_MARKERS.items():
        for marker in markers:
            if marker in text:
                return state
    return None


def _ui_shows_bare_failure(text):
    """True when the UI shows a reasonless failure word."""
    for fragment in re.split(r"[|·\n]", text):
        if BARE_FAILURE_PATTERN.match(fragment):
            return True
    return False


@unittest.skipUnless(not _SKIP, "bug07 preconditions unmet: " + (_SKIP or "ok"))
class SettingsTimeSyncMatchesSystemTruth(unittest.TestCase):
    """The time page must agree with timedatectl/systemd, semantically."""

    @classmethod
    def setUpClass(cls):
        cls.argv = _settings_argv()

    def _open_time_page(self):
        """Launch settings, navigate to the time page, return the page text."""
        context = harness.launch(self.argv, wait_ready=True, timeout=30.0,
                                 description="bug07 settings window")
        handle = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        window = handle.window
        self.assertIsNotNone(window, "settings never mapped a window")

        def _page_loaded():
            try:
                nodes = harness.accessible_nodes()
            except harness.HarnessUnavailable:
                raise
            text = _page_text(nodes)
            if any(marker in text for markers in UI_STATE_MARKERS.values()
                   for marker in markers):
                return text
            return None

        text = harness.poll(
            _page_loaded, PAGE_LOAD_TIMEOUT,
            description="the settings time page to render a sync state",
            detail=lambda: "window=%s" % window)
        return window, text

    def test_01_helper_publishes_a_legal_structured_state(self):
        """``ming-time-sync status --json`` must be structured and legal."""
        snapshot = read_helper_snapshot()
        state = snapshot.get("state")
        self.assertIn(
            state, LEGAL_STATES,
            harness.format_expectation(
                "one of %r" % (LEGAL_STATES,), state,
                "the helper published no legal structured state"))
        for key in ("synchronized", "service", "network"):
            self.assertIn(
                key, snapshot,
                harness.format_expectation(
                    "key %r present" % key, sorted(snapshot.keys()),
                    "the structured snapshot is missing a field the UI needs"))
        self.assertIsInstance(
            snapshot["synchronized"], bool,
            harness.format_expectation("bool", type(snapshot["synchronized"]).__name__,
                                       "`synchronized` must be a boolean, not a "
                                       "string the UI has to re-parse"))
        self.assertIn(
            snapshot["network"], ("online", "offline"),
            harness.format_expectation(("online", "offline"), snapshot["network"],
                                       "`network` must be a structured value"))

    def test_02_helper_state_agrees_with_timedatectl(self):
        """The helper's state must be derivable from the real system state."""
        snapshot = read_helper_snapshot()
        truth = read_timedatectl()
        active = service_state()
        ntp_enabled = truth.get("NTP", "").strip().lower() in ("yes", "true", "1")
        synchronized = truth.get("NTPSynchronized", "").strip().lower() in (
            "yes", "true", "1")
        state = snapshot.get("state")
        if state == "synced":
            self.assertTrue(
                synchronized,
                harness.format_expectation(
                    "NTPSynchronized=yes", truth.get("NTPSynchronized"),
                    "the helper claims 'synced' but timedatectl disagrees"))
        elif state == "service_inactive":
            self.assertNotIn(
                active, ("active", "activating"),
                harness.format_expectation(
                    "a non-active systemd-timesyncd", active,
                    "the helper claims 'service_inactive' but the service is "
                    "running"))
        elif state == "waiting_network":
            self.assertFalse(
                synchronized and active == "active",
                "the helper claims 'waiting_network' while the service is "
                "active and time is already synchronised (timedatectl: %r)"
                % (truth,))
        self.assertTrue(
            ntp_enabled or state in ("service_inactive", "dbus_unavailable"),
            "NTP is disabled (%r) but the helper reports %r"
            % (truth.get("NTP"), state))

    def test_03_ui_state_is_semantically_consistent_with_the_system(self):
        """Rendered page state must match the helper snapshot and timedatectl."""
        _window, text = self._open_time_page()
        snapshot = read_helper_snapshot()
        expected = snapshot.get("state")
        observed = _state_from_ui_text(text)
        self.assertIsNotNone(
            observed,
            harness.format_expectation(
                "one of %r" % (tuple(UI_STATE_MARKERS),), "no state marker in %r"
                % (text[:400],),
                "the time page rendered no recognisable state"))
        self.assertEqual(
            observed, expected,
            harness.format_expectation(
                expected, observed,
                "the page and the structured snapshot disagree about the time "
                "sync state (page text: %r)" % (text[:400],)))
        # Cross-check the mapping against the real system truth too.
        truth = read_timedatectl()
        synchronized = truth.get("NTPSynchronized", "").strip().lower() in (
            "yes", "true", "1")
        if observed == "synced":
            self.assertTrue(
                synchronized,
                "the page says '已自动校时' but NTPSynchronized=%r"
                % (truth.get("NTPSynchronized"),))

    def test_04_failure_states_carry_a_readable_reason(self):
        """No state may render as a bare '异常' with no explanation."""
        _window, text = self._open_time_page()
        snapshot = read_helper_snapshot()
        state = snapshot.get("state")
        self.assertFalse(
            _ui_shows_bare_failure(text),
            harness.format_expectation(
                "a readable reason, not a bare failure word", text[:400],
                "the time page shows an unexplained failure -- exactly the "
                "reported '校时服务显示异常' bug"))
        if state in PROBLEM_STATES:
            reason = (snapshot.get("error") or "").strip()
            self.assertTrue(
                reason,
                "the helper reports state=%r with no `error` field, so the UI "
                "cannot show a reason: %r" % (state, snapshot))
            self.assertGreater(
                len(reason), 4,
                harness.format_expectation(
                    "a reason longer than 4 characters", reason,
                    "the reported reason is not informative"))
            self.assertFalse(
                BARE_FAILURE_PATTERN.match(reason),
                harness.format_expectation(
                    "a specific reason", reason,
                    "the helper's error text is itself a bare failure word"))

    def test_05_last_sync_time_is_consistent_with_the_system_clock(self):
        """If a last-sync time is shown, it must be close to the real clock."""
        _window, text = self._open_time_page()
        snapshot = read_helper_snapshot()
        if snapshot.get("state") != "synced":
            self.skipTest(
                "only a synchronised system has a last-sync time to check "
                "(state=%r)" % (snapshot.get("state"),))
        timestamps = []
        for node_text in re.split(r"[|·\n]", text):
            parsed = harness.parse_timestamp(node_text)
            if parsed is not None:
                timestamps.append((node_text.strip(), parsed))
        if not timestamps:
            raise harness.HarnessUnavailable(
                "the page shows no parsable timestamp; cannot compare the last "
                "sync time against the system clock (page text: %r)"
                % (text[:300],))
        import time as _time
        now = _time.time()
        for label, parsed in timestamps:
            skew = abs(now - parsed)
            self.assertLessEqual(
                skew, MAX_LAST_SYNC_SKEW_SECONDS,
                harness.format_expectation(
                    "within %d s of now" % MAX_LAST_SYNC_SKEW_SECONDS,
                    "%d s (%r)" % (skew, label),
                    "a displayed timestamp is far from the system clock; "
                    "either it is stale or it was parsed from the wrong field"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
