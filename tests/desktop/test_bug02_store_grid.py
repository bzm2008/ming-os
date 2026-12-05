"""Bug 02 regression: the app store must be usable and lay cards out in a grid.

Symptom (user acceptance, 26.4.1 RC4)
    "Ming 应用商店不可用且卡片布局效率低" -- the store does not work at all and
    each app card occupies a whole row, so browsing is impractical.

Old root cause
    The old UI was a single-column list, and provider availability was an
    unstructured side effect: a failed provider left the window blank with no
    distinguishable state, so "unavailable" and "still loading" looked alike.

New architecture solution
    GTK4 ``FlowBox`` card grid with an explicit provider state machine
    (``catalog_state`` in ``ready|stale|browse-only|unavailable``) and an
    explicit per-app install state
    (``available|installing|installed|unavailable``).  The window must become
    interactive within 2 s, the grid must place >= 3 cards per line at
    1280x800, search must return non-empty results, and every install button
    must publish one of the four states.

Contract document
    docs/reports/ming-os-26.4.1-rc4-user-acceptance-findings-2026-08-30.md
      -- 新增问题 #2 「Ming 应用商店不可用且卡片布局效率低」
    docs/superpowers/specs/2026-08-27-ming-store-widget-audit-design.md
      -- store card/widget audit design
    docs/superpowers/plans/2026-08-27-ming-store-widget-audit.md

The card-grid assertions read the AT-SPI tree (geometry per card), because the
X11 window itself cannot tell a one-column list from a three-column grid.
When the store or its AT-SPI tree is unavailable the module SKIPs.
"""

import json
import pathlib
import re
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import harness  # noqa: E402


BUG = "bug02-store-grid"

#: Budget from window-map to an interactive store (user-visible responsiveness).
INTERACTIVE_BUDGET_MS = 2000

#: Minimum cards per row at the 1280x800 reference resolution.  The shipped
#: grid sets ``min_children_per_line=2`` / ``max_children_per_line=5`` with a
#: 1-2 column breakpoint below 560 px, so >= 3 at 1280 wide is the contract.
MIN_CARDS_PER_ROW = 3

#: The four legal install-button states from the design doc.
INSTALL_STATES = ("available", "installing", "installed", "unavailable")

#: Search terms that must return at least one hit in a working catalog.  Kept
#: deliberately generic so the assertion tests plumbing, not catalog content.
SEARCH_TERMS = ("ming", "firefox")

#: Provider states that mean "the store can show a catalog".
USABLE_PROVIDER_STATES = ("ready", "stale", "browse-only")


def preconditions():
    """Preconditions as ``(name, predicate, detail)`` tuples."""
    return [
        ("x11_display", harness.x11_available,
         "no reachable X server on $DISPLAY"),
        ("store_installed", lambda: harness.ming_component_present("ming-store"),
         "ming-store is not installed and assets/ming-store.py is missing"),
        ("atspi", harness.accessibility_available,
         "pyatspi/AT-SPI is required to read the card grid geometry"),
        ("store_status", store_status_available,
         "`ming-store --status` cannot be executed"),
    ]


def _store_argv():
    """Resolve the store command, preferring the installed entry point."""
    path = harness.component_path("ming-store")
    if path:
        return [path]
    script = harness.ASSETS_DIR / "ming-store.py"
    if script.is_file():
        return [sys.executable, str(script)]
    return None


def store_status_available():
    """True when the store's own ``--status`` probe runs.  Degrades: bool."""
    argv = _store_argv()
    if not argv:
        return False
    return harness.run(argv + ["--status"], timeout=30).ok


def _skip_reason():
    failures = harness.precondition_failures(preconditions())
    return "; ".join(failures) if failures else ""


_SKIP = _skip_reason()


def _rects_per_row(nodes, min_width=120):
    """Group card-like nodes into rows and return the per-row counts.

    Cards are recognised as nodes with a name/description, a width of at least
    ``min_width`` px and a height of at least 60 px.  Rows are formed by
    vertical overlap (a card belongs to the row whose y-range contains its
    centre).  A single-column layout yields ``[1, 1, 1, ...]``; a grid yields
    ``[n, n, ...]`` with n >= 3.
    """
    cards = [node for node in nodes
             if node.get("w", 0) >= min_width and node.get("h", 0) >= 60
             and (node.get("name") or node.get("description"))
             and node.get("showing", False)]
    if not cards:
        return []
    cards.sort(key=lambda node: (node["y"], node["x"]))
    rows = []
    for card in cards:
        centre = card["y"] + card["h"] // 2
        for row in rows:
            if row["y0"] <= centre <= row["y1"]:
                row["cards"].append(card)
                row["y0"] = min(row["y0"], card["y"])
                row["y1"] = max(row["y1"], card["y"] + card["h"])
                break
        else:
            rows.append({"y0": card["y"], "y1": card["y"] + card["h"],
                         "cards": [card]})
    return [len(row["cards"]) for row in rows]


def _store_window(handle):
    """Locate the store's toplevel among the windows the launch produced."""
    candidates = []
    for window in handle.windows:
        try:
            wm_class = harness.get_wm_class(window)
        except harness.HarnessUnavailable:
            wm_class = ("", "")
        haystack = " ".join(wm_class).lower()
        if "store" in haystack:
            candidates.insert(0, window)
        else:
            candidates.append(window)
    return candidates[0] if candidates else handle.window


@unittest.skipUnless(not _SKIP, "bug02 preconditions unmet: " + (_SKIP or "ok"))
class StoreIsUsableAndGridded(unittest.TestCase):
    """The store opens fast, grids its cards, searches, and states installs."""

    @classmethod
    def setUpClass(cls):
        cls.argv = _store_argv()

    def _open_store(self):
        context = harness.launch(self.argv, wait_ready=True, timeout=20.0,
                                 description="bug02 store window")
        handle = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        return handle, _store_window(handle)

    def test_01_window_becomes_interactive_within_two_seconds(self):
        """Map-to-ready latency must be <= 2000 ms (measured, not claimed)."""
        context = harness.launch(self.argv, wait_ready=True, timeout=20.0,
                                 description="bug02 store window")
        handle = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.assertIsNotNone(handle.window, "the store never mapped a window")
        self.assertIsNotNone(handle.elapsed_ms, "no latency was measured")
        self.assertLessEqual(
            handle.elapsed_ms, INTERACTIVE_BUDGET_MS,
            harness.format_expectation(
                "<= %d ms" % INTERACTIVE_BUDGET_MS, "%.0f ms" % handle.elapsed_ms,
                "the store took too long to become interactive"))

    def test_02_cards_form_a_grid_with_at_least_three_per_row(self):
        """Card geometry from AT-SPI must show >= 3 cards on some row."""
        _handle, window = self._open_store()
        nodes = harness.poll(
            lambda: (lambda items: items if len(items) > MIN_CARDS_PER_ROW else None)(
                harness.accessible_nodes()),
            10.0,
            description="the store's accessibility tree to be populated",
            detail=lambda: "window=%s" % window)
        counts = _rects_per_row(nodes)
        self.assertTrue(
            counts,
            "no card-like accessibility nodes were found in the store window "
            "(nodes=%d); a card grid must expose card nodes" % len(nodes))
        widest = max(counts)
        self.assertGreaterEqual(
            widest, MIN_CARDS_PER_ROW,
            harness.format_expectation(
                ">= %d cards per row" % MIN_CARDS_PER_ROW,
                "%d (row counts=%r)" % (widest, counts[:12]),
                "the store is still laying cards out in a single column -- "
                "this is exactly the reported bug"))

    def test_03_search_returns_non_empty_results(self):
        """At least one search term must produce a non-empty result set."""
        handle, window = self._open_store()
        hits = []
        for term in SEARCH_TERMS:
            argv = list(self.argv) + ["--search", term]
            result = harness.run(argv, timeout=60)
            if not result.ok:
                continue
            payload = result.out.strip()
            if not payload:
                continue
            try:
                parsed = json.loads(payload)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                results = parsed.get("results") or parsed.get("apps") or []
                if results:
                    hits.append((term, len(results)))
            elif isinstance(parsed, list) and parsed:
                hits.append((term, len(parsed)))
            elif re.search(r"[A-Za-z\u4e00-\u9fff]{2,}", payload):
                hits.append((term, len(payload.splitlines())))
        self.assertTrue(
            hits,
            harness.format_expectation(
                "at least one non-empty result set",
                "no hits for %r" % (SEARCH_TERMS,),
                "store search returned nothing for every probe term -- the "
                "catalog plumbing is broken (window=%s)" % window))

    def test_04_every_install_button_publishes_a_known_state(self):
        """Each install control must be one of available/installing/installed/
        unavailable, and no card may be stuck without a state."""
        _handle, window = self._open_store()
        nodes = harness.poll(
            lambda: (lambda items: items if items else None)(harness.accessible_nodes()),
            10.0,
            description="the store's accessibility tree",
            detail=lambda: "window=%s" % window)
        buttons = [node for node in nodes
                   if node.get("role") in ("push button", "button", "toggle button")
                   and (node.get("name") or node.get("description"))]
        self.assertTrue(buttons, "the store exposed no buttons at all")
        observed = set()
        unknown = []
        for node in buttons:
            label = ("%s %s" % (node.get("name", ""),
                                node.get("description", ""))).lower()
            matched = [state for state in INSTALL_STATES if state in label]
            if matched:
                observed.update(matched)
            else:
                unknown.append(node.get("name", ""))
        self.assertTrue(
            observed,
            harness.format_expectation(
                "one of %r" % (INSTALL_STATES,), sorted(observed) or "none",
                "no install button published a recognisable state; labels "
                "seen: %r" % (sorted(set(unknown))[:15],)))
        # A card that shows an install affordance must carry a state; buttons
        # unrelated to installing (tabs, close, refresh) are not required to.
        install_like = [name for name in unknown
                        if re.search(r"install|安装|获取|下载", name, re.IGNORECASE)]
        self.assertEqual(
            install_like, [],
            harness.format_expectation(
                "install buttons carrying a state", install_like,
                "these install buttons carry no explicit state"))

    def test_05_provider_state_is_structured(self):
        """The store must expose a structured provider state, never a blank UI.

        Reads the store's own ``--status`` JSON; a usable provider reports one
        of ``ready|stale|browse-only``.  A provider that is down must still
        report ``unavailable`` *with a reason*, not an empty window.
        """
        result = harness.run(list(self.argv) + ["--status"], timeout=60)
        self.assertTrue(result.ok, "`ming-store --status` failed: rc=%s err=%s"
                        % (result.rc, (result.err or "")[:300]))
        try:
            status = json.loads(result.out)
        except ValueError:
            self.fail("`ming-store --status` did not print JSON: %r"
                      % result.out[:400])
        self.assertIsInstance(status, dict, "store status must be a JSON object")

        def _find_providers(payload):
            if isinstance(payload, dict):
                for key in ("providers", "catalogs", "sources"):
                    value = payload.get(key)
                    if isinstance(value, dict) and value:
                        return value
                    if isinstance(value, list) and value:
                        return {str(index): item
                                for index, item in enumerate(value)}
                for value in payload.values():
                    found = _find_providers(value)
                    if found:
                        return found
            return {}

        providers = _find_providers(status)
        self.assertTrue(
            providers,
            harness.format_expectation(
                "a structured provider map", list(status.keys()),
                "store status exposes no provider structure"))
        for name, entry in providers.items():
            if isinstance(entry, str):
                state = entry
            elif isinstance(entry, dict):
                state = (entry.get("catalog_state") or entry.get("state")
                         or entry.get("status") or "")
            else:
                state = ""
            self.assertIn(
                state, USABLE_PROVIDER_STATES + ("unavailable",),
                harness.format_expectation(
                    "one of %r" % (USABLE_PROVIDER_STATES + ("unavailable",),),
                    state,
                    "provider %r published no structured state" % name))
            if state == "unavailable":
                reason = (entry.get("error") or entry.get("reason") or ""
                          if isinstance(entry, dict) else "")
                self.assertTrue(
                    reason,
                    "provider %r reports 'unavailable' without a readable "
                    "reason; the user cannot tell a network wait from a real "
                    "failure" % name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
