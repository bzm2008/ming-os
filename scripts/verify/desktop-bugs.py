#!/usr/bin/env python3
"""Dual-mode runner for the seven Ming OS desktop regression bugs.

Two modes, one command:

``--mode=lenient`` (default, part of the main-suite gate)
    A bug whose preconditions are not met is reported as SKIP and does not fail
    the run.  This is the correct mode while the new X11/GTK4 desktop
    components do not exist yet: the main suite stays green and the runner
    documents exactly which precondition is still missing.

``--mode=strict`` (M1+ milestone gate)
    The same preconditions are *requirements*.  Anything not met is a FAIL, and
    any FAIL or SKIP makes the exit code non-zero.  Use this to prove a
    milestone actually implemented a bug fix rather than silently skipping it.

Output
    One line per bug::

        PASS  bug01-fullscreen    6/6 tests, 4213 ms -- fullscreen geometry,
                                  frame extents and dock hiding all hold
        SKIP  bug03-terminal-close  -- preconditions unmet: no terminal binary
                                  (ming-terminal/xterm/...) is available
        ENV-FAIL bug01-fullscreen  -- the probe client never came up
                                  (probe_baseline_ms=..., effective_timeout_s=...)
        FAIL  bug05-widget-toggle  -- 2 failures: test_01_ten_toggles...,
                                  test_03_expanded_content...

    Followed by a summary and, on failure, the full assertion text so the
    failing expected/actual pair is visible without re-running anything.

    ``ENV-FAIL`` is the third verdict, and it exists because "timeout" used to
    mean "FAIL": a machine under heavy load could not start the GTK probe
    window, and the harness reported the resulting missing window as a broken
    fullscreen implementation.  ENV-FAIL means *the environment prevented the
    assertion from running* -- no assertion was evaluated, so it says nothing
    about the product.  It never counts as a product FAIL, but it always exits
    non-zero (even in lenient mode) and is always printed, so "we did not
    actually verify this" can never be mistaken for a green run.

Exit codes
    0  every bug PASSed (lenient: FAIL-free; skips allowed)
    1  at least one FAIL (always), at least one SKIP (strict only), or at least
       one ENV-FAIL (always)
    2  usage error (bad --mode, missing test module)

Examples
    # Lenient run: shows what is still skipped and why.
    python3 scripts/verify/desktop-bugs.py

    # Strict gate for a milestone: skips become failures.
    python3 scripts/verify/desktop-bugs.py --mode=strict

    # One bug only, verbose, inside a headless X server you started yourself.
    python3 scripts/verify/desktop-bugs.py --only bug01 --verbose

    # Machine-readable output for CI.
    python3 scripts/verify/desktop-bugs.py --mode=strict --json

    # List the bugs and their declared preconditions without running anything.
    python3 scripts/verify/desktop-bugs.py --list
"""

import argparse
import importlib.util
import io
import json
import os
import pathlib
import sys
import time
import traceback
import unittest


REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
DESKTOP_TESTS = REPO_ROOT / "tests" / "desktop"

#: Bug id -> test module file name.  Order is the report order.
BUG_MODULES = (
    ("bug01", "bug01-fullscreen", "test_bug01_fullscreen.py"),
    ("bug02", "bug02-store-grid", "test_bug02_store_grid.py"),
    ("bug03", "bug03-terminal-close", "test_bug03_terminal_close.py"),
    ("bug04", "bug04-xiahai-launch", "test_bug04_xiahai_launch.py"),
    ("bug05", "bug05-widget-toggle", "test_bug05_widget_toggle.py"),
    ("bug06", "bug06-context-menu", "test_bug06_context_menu.py"),
    ("bug07", "bug07-clock-sync", "test_bug07_clock_sync.py"),
)

#: Longer reasons are truncated so one bug stays on one line.
REASON_WIDTH = 118

#: Exit code for usage errors (bad --mode, missing module, bad selector).
EXIT_USAGE = 2


def _die(message):
    """Print a usage error to stderr and exit with :data:`EXIT_USAGE`."""
    sys.stderr.write(message.rstrip() + "\n")
    raise SystemExit(EXIT_USAGE)


# --------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------

def load_harness():
    """Import ``tests/desktop/harness.py`` as a module.

    The module is registered in ``sys.modules`` under *both* names it is known
    by -- ``desktop_harness`` here and plain ``harness`` inside the test
    modules.  Without that registration the tests' ``import harness`` would
    build a **second, independent** module instance, and the exception classes
    would differ: a ``harness.EnvFailure`` raised by a test would not be an
    instance of the ``EnvFailure`` the runner classifies against, so every
    environmental failure would silently be reported as a product FAIL.

    Degrades: raises ``SystemExit(2)`` with a readable message when the harness
    file is missing, because the runner is useless without it.
    """
    path = DESKTOP_TESTS / "harness.py"
    if not path.is_file():
        _die("error: %s is missing; the desktop harness must exist before this "
             "runner can work" % path)
    if str(DESKTOP_TESTS) not in sys.path:
        sys.path.insert(0, str(DESKTOP_TESTS))
    cached = sys.modules.get("harness")
    if cached is not None and getattr(cached, "__file__", None) == str(path):
        return cached
    spec = importlib.util.spec_from_file_location("desktop_harness", str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Same object under both names: the tests and the runner must agree on the
    # exception classes and on the cached probe baseline.
    sys.modules["desktop_harness"] = module
    sys.modules["harness"] = module
    return module


def load_test_module(file_name):
    """Import one ``tests/desktop/test_*.py`` module.

    Degrades: raises ``SystemExit(2)`` when the file is missing or cannot be
    imported -- a broken test module is a runner problem, not a bug result.
    """
    path = DESKTOP_TESTS / file_name
    if not path.is_file():
        _die("error: test module %s is missing" % path)
    if str(DESKTOP_TESTS) not in sys.path:
        sys.path.insert(0, str(DESKTOP_TESTS))
    module_name = "desktop_%s" % path.stem
    spec = importlib.util.spec_from_file_location(module_name, str(path))
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception:
        _die("error: cannot import %s:\n%s" % (path, traceback.format_exc()))
    return module


# --------------------------------------------------------------------------
# Running one bug
# --------------------------------------------------------------------------

class BugResult(object):
    """Outcome of one bug: ``status`` in PASS/FAIL/ENV-FAIL/SKIP plus evidence."""

    __slots__ = ("key", "label", "status", "reason", "tests", "failures",
                 "details", "elapsed_ms", "preconditions", "environmental")

    def __init__(self, key, label):
        self.key = key
        self.label = label
        self.status = "SKIP"
        self.reason = ""
        self.tests = 0
        self.failures = []
        self.details = []
        self.elapsed_ms = 0.0
        self.preconditions = []
        #: Tests whose failure was environmental (test client never started).
        self.environmental = []

    def as_dict(self):
        return {
            "key": self.key,
            "label": self.label,
            "status": self.status,
            "reason": self.reason,
            "tests": self.tests,
            "failures": self.failures,
            "environmental": self.environmental,
            "details": self.details,
            "elapsed_ms": round(self.elapsed_ms, 1),
            "preconditions": self.preconditions,
        }


class _CollectingResult(unittest.TestResult):
    """TestResult that keeps full failure/error/skip text for the report."""

    def __init__(self, harness=None):
        unittest.TestResult.__init__(self)
        self.skipped_details = []
        self.details = []
        #: Names of tests whose outcome was an *environment* failure (the test
        #: client never came up) rather than a product failure.
        self.environmental = []
        self._harness = harness

    def addFailure(self, test, err):
        unittest.TestResult.addFailure(self, test, err)
        kind = "ENV-FAIL" if self._is_environmental(err) else "FAIL"
        if kind == "ENV-FAIL":
            self.environmental.append(test.id().split(".")[-1])
        self._record(test, err, kind)

    def addError(self, test, err):
        unittest.TestResult.addError(self, test, err)
        self._record(test, err, "ERROR")

    def addSkip(self, test, reason):
        unittest.TestResult.addSkip(self, test, reason)
        self.skipped_details.append((test.id().split(".")[-1], reason))

    def _is_environmental(self, err):
        """True when ``err`` came from the harness's environment classification."""
        classify = getattr(self._harness, "is_environmental_failure", None)
        if classify is None:
            return False
        try:
            return bool(classify(err))
        except Exception:
            return False

    def _record(self, test, err, kind):
        text = self._exc_info_to_string(err, test)
        self.details.append({
            "test": test.id().split(".")[-1],
            "kind": kind,
            "text": text,
        })


def _probe_evidence(harness):
    """``(baseline_ms, effective_timeout_s)`` from the harness, or ``(None, 0)``.

    Used to explain an ENV-FAIL line: the numbers say whether the machine was
    merely slow (baseline high, timeout scaled with it) or the probe was broken
    (baseline unavailable).  Degrades: never raises.
    """
    getter = getattr(harness, "probe_baseline", None)
    if getter is None:
        return None, 0.0
    try:
        baseline_ms, timeout_s = getter()
    except Exception:
        return None, 0.0
    return baseline_ms, float(timeout_s or 0.0)


def _probe_evidence_dict(harness):
    """JSON-friendly probe evidence: baseline, timeout, backend, error."""
    baseline_ms, timeout_s = _probe_evidence(harness)
    backend = getattr(harness, "probe_backend_name", None)
    error = getattr(harness, "probe_baseline_error", None)
    return {
        "baseline_ms": round(baseline_ms, 1) if baseline_ms is not None else None,
        "effective_timeout_s": round(timeout_s, 2),
        "backend": (backend() if callable(backend) else None),
        "error": (error() if callable(error) else None),
    }


def print_probe_banner(harness):
    """Print the adaptive-timeout evidence line before any bug runs.

    Always printed (not only in verbose mode): when a run has to be judged
    after the fact, ``probe_baseline_ms`` and ``effective_timeout_s`` are the
    two numbers that separate "the machine was on fire" from "the WM broke".
    Degrades: never raises -- a broken probe prints ``unavailable``.
    """
    reporter = getattr(harness, "probe_baseline_report", None)
    if reporter is None:
        return
    try:
        print("probe: %s" % (reporter(),))
    except Exception as exc:
        print("probe: unavailable (%s: %s)" % (exc.__class__.__name__, exc))


def _is_probe_precondition(reason):
    """True when an unmet-precondition reason is about the harness's test client.

    ``probe_window: ...`` means "this machine cannot open a plain test window".
    That is the environment, not the product: the same class of problem as a
    probe that times out, and it must land in ENV-FAIL for the same reason.

    Deliberately narrow.  ``x11_display`` is *not* included: "no X server at
    all" is the documented lenient-mode SKIP (see tests/desktop/README.md) and
    changing that would silently widen this change's blast radius.

    Degrades: returns ``bool``, never raises.
    """
    name = str(reason).split(":", 1)[0].strip()
    return name == "probe_window"


def run_bug(key, label, file_name, mode, harness, verbose=False):
    """Evaluate preconditions and, if satisfied, run one bug's tests.

    Preconditions are evaluated first: in ``lenient`` mode an unmet
    precondition is a SKIP with the reasons listed, in ``strict`` mode it is a
    FAIL.  Tests only run when every precondition holds, so a half-implemented
    component produces one clear SKIP/FAIL line instead of a pile of tracebacks.
    """
    result = BugResult(key, label)
    module = load_test_module(file_name)
    started = time.monotonic()

    declared = []
    if hasattr(module, "preconditions"):
        try:
            declared = list(module.preconditions())
        except Exception as exc:
            result.status = "FAIL"
            result.reason = "the module's preconditions() raised %s: %s" % (
                exc.__class__.__name__, exc)
            result.elapsed_ms = (time.monotonic() - started) * 1000.0
            return result

    unmet = harness.precondition_failures(declared)
    result.preconditions = [
        {"name": item[0],
         "met": not any(failure.startswith(item[0] + ":") or failure == item[0]
                        for failure in unmet),
         "detail": (item[2] if len(item) > 2 else "")}
        for item in declared
    ]
    if unmet:
        ordered = _order_reasons(unmet)
        # A precondition that names the *test client* (the harness's own probe
        # window) is an environment problem: without a probe no assertion about
        # the product can even be attempted.  Report it as ENV-FAIL rather than
        # as "the product is broken", in every mode.
        probe_reasons = [reason for reason in ordered
                         if _is_probe_precondition(reason)]
        if probe_reasons and len(probe_reasons) == len(ordered):
            baseline_ms, timeout_s = _probe_evidence(harness)
            result.status = "ENV-FAIL"
            result.reason = ("the test client cannot be opened, so no assertion "
                             "can run (probe_baseline_ms=%s, "
                             "effective_timeout_s=%.1f): %s"
                             % (("%.1f" % baseline_ms) if baseline_ms else "unavailable",
                                timeout_s, "; ".join(probe_reasons)))
        elif mode == "strict":
            result.status = "FAIL"
            result.reason = "preconditions unmet (strict): " + "; ".join(ordered)
        else:
            result.status = "SKIP"
            result.reason = "preconditions unmet: " + "; ".join(ordered)
        result.elapsed_ms = (time.monotonic() - started) * 1000.0
        return result

    loader = unittest.TestLoader()
    suite = loader.loadTestsFromModule(module)
    collector = _CollectingResult(harness)
    suite.run(collector)
    result.tests = collector.testsRun
    result.elapsed_ms = (time.monotonic() - started) * 1000.0
    result.failures = [test.id().split(".")[-1] for test, _ in collector.failures]
    result.failures += [test.id().split(".")[-1] for test, _ in collector.errors]
    result.details = collector.details
    result.environmental = list(collector.environmental)

    product_failures = [name for name in result.failures
                        if name not in collector.environmental]
    skipped = collector.skipped_details
    if product_failures or collector.errors:
        # A real product verdict.  Even when *some* tests were ENV-FAIL, one
        # genuine product failure makes the whole bug a FAIL: an environment
        # problem must never launder a defect.
        result.status = "FAIL"
        kinds = []
        if product_failures:
            kinds.append("%d failure(s)" % len(product_failures))
        if collector.errors:
            kinds.append("%d error(s)" % len(collector.errors))
        if collector.environmental:
            kinds.append("%d env-failure(s)" % len(collector.environmental))
        result.reason = "%s: %s" % (", ".join(kinds),
                                    ", ".join(product_failures[:4]
                                              or result.failures[:4]))
    elif collector.environmental:
        # Nothing about the product was verified: the test client never came
        # up.  Loud, non-zero, but not a product FAIL.
        baseline_ms, timeout_s = _probe_evidence(harness)
        result.status = "ENV-FAIL"
        result.reason = ("the test client never came up, so no assertion ran "
                         "(%d/%d tests, probe_baseline_ms=%s, "
                         "effective_timeout_s=%.1f): %s"
                         % (len(collector.environmental), result.tests,
                            ("%.1f" % baseline_ms) if baseline_ms else "unavailable",
                            timeout_s, ", ".join(collector.environmental[:3])))
    elif skipped:
        # Tests that ran but skipped themselves (a mid-test dependency, e.g.
        # "no screenshot tool").  Strict mode treats those as gate failures.
        reasons = sorted(set(reason.split("\n")[0] for _test, reason in skipped))
        if mode == "strict":
            result.status = "FAIL"
            result.reason = ("%d/%d tests skipped at runtime (strict): %s"
                             % (len(skipped), result.tests, "; ".join(reasons[:3])))
        else:
            result.status = "SKIP"
            result.reason = ("%d/%d tests skipped at runtime: %s"
                             % (len(skipped), result.tests, "; ".join(reasons[:3])))
    else:
        result.status = "PASS"
        result.reason = _pass_reason(module, result.tests)
    return result


def _pass_reason(module, tests):
    """One-line description of what a PASS actually proved."""
    doc = (module.__doc__ or "").strip().splitlines()
    headline = ""
    for line in doc:
        stripped = line.strip()
        if stripped and not stripped.startswith(("Bug", "===", "---")):
            headline = stripped
            break
    if headline:
        return "%d/%d tests passed -- %s" % (tests, tests, headline.rstrip("."))
    return "%d/%d tests passed" % (tests, tests)


# --------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------

#: Precondition tiers, most informative first.  A report line leads with the
#: cause that tells a reader what to *build*, not with the fact that this
#: machine happens to lack a tool.
#:
#:   0 -- the product component the bug is about is missing/not running
#:   1 -- a tool or capability the assertion needs is missing
#:   2 -- the whole environment is missing (no X server at all)
COMPONENT_PRECONDITIONS = (
    "ming_wm", "store_installed", "terminal_installed", "launch_broker",
    "app_present", "shell_installed", "settings_installed", "time_sync_helper",
)
ENVIRONMENT_PRECONDITIONS = ("x11_display",)


def _reason_tier(reason):
    """0 for a missing product component, 2 for a missing environment, 1 else."""
    name = reason.split(":", 1)[0].strip()
    if name in COMPONENT_PRECONDITIONS:
        return 0
    if name in ENVIRONMENT_PRECONDITIONS:
        return 2
    return 1


def _order_reasons(unmet):
    """Sort unmet-precondition strings: product gaps first, environment last."""
    return sorted(unmet, key=lambda reason: (_reason_tier(reason), reason))


def _shorten(text, width=REASON_WIDTH):
    """Condense a reason to one readable line.

    Multi-cause reasons ("a: ...; b: ...; c: ...") are condensed to the first
    cause plus a count, which stays informative instead of being cut mid-word;
    a single long cause is truncated at a word boundary.
    """
    text = " ".join(str(text).split())
    if len(text) <= width:
        return text
    parts = [part.strip() for part in text.split(";") if part.strip()]
    if len(parts) > 1:
        first = parts[0]
        suffix = " (+%d more)" % (len(parts) - 1)
        budget = width - len(suffix)
        if len(first) > budget:
            first = first[:budget - 1].rstrip() + "…"
        return first + suffix
    cut = text[:width - 1]
    if " " in cut[width // 2:]:
        cut = cut[:cut.rfind(" ")]
    return cut.rstrip(",;:") + "…"


def print_report(results, mode, verbose=False):
    """Print one line per bug, then the summary and any failure detail."""
    width = max(len(result.label) for result in results)
    print()
    print("Ming OS desktop bug regression -- mode=%s" % mode)
    print("-" * (width + 60))
    for result in results:
        status = result.status
        counter = ("%d/%d tests" % (result.tests, result.tests)
                   if result.status == "PASS" else
                   ("%d tests" % result.tests if result.tests else "-"))
        line = "%-4s  %-*s  %-12s  %s" % (
            status, width, result.label, counter, _shorten(result.reason))
        print(line)
    print("-" * (width + 60))
    passed = sum(1 for result in results if result.status == "PASS")
    failed = sum(1 for result in results if result.status == "FAIL")
    skipped = sum(1 for result in results if result.status == "SKIP")
    env_failed = sum(1 for result in results if result.status == "ENV-FAIL")
    total_ms = sum(result.elapsed_ms for result in results)
    print("summary: %d PASS, %d FAIL, %d ENV-FAIL, %d SKIP (%.0f ms)"
          % (passed, failed, env_failed, skipped, total_ms))
    if env_failed:
        print("note: ENV-FAIL = the environment prevented the assertions from "
              "running (test client never came up); not a product verdict, but "
              "this run did not verify %d bug(s) and exits non-zero"
              % (env_failed,))

    detail = [result for result in results
              if result.status in ("FAIL", "ENV-FAIL")
              or (verbose and result.status == "SKIP")]
    if detail:
        print()
        print("=" * 78)
        print("detail")
        print("=" * 78)
        for result in detail:
            print()
            print("[%s] %s -- %s" % (result.status, result.label, result.reason))
            if verbose and result.status == "SKIP":
                for item in result.preconditions:
                    if not item["met"]:
                        print("  unmet precondition %s: %s"
                              % (item["name"], item["detail"]))
                continue
            for entry in result.details:
                print()
                print("  %s (%s)" % (entry["test"], entry["kind"]))
                for line in entry["text"].rstrip().splitlines():
                    print("    " + line)


def print_list(results_modules, harness):
    """``--list``: show every bug and its declared preconditions."""
    print("Desktop regression bugs and their declared preconditions:")
    print("([--] marks the precondition that is keeping the bug's tests skipped)")
    print()
    for _key, label, file_name in results_modules:
        module = load_test_module(file_name)
        print("%s  (%s)" % (label, file_name))
        declared = list(module.preconditions()) if hasattr(module, "preconditions") else []
        unmet = harness.precondition_failures(declared)
        for item in declared:
            name = item[0]
            met = not any(failure.startswith(name + ":") or failure == name
                          for failure in unmet)
            if met:
                print("    [ok] %s" % name)
            else:
                detail = item[2] if len(item) > 2 else ""
                print("    [--] %-24s %s" % (name, detail))
        print()


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(
        prog="desktop-bugs.py",
        description="Run the seven Ming OS desktop regression bugs in lenient "
                    "(skips allowed) or strict (skips are failures) mode.",
        epilog=(
            "examples:\n"
            "  python3 scripts/verify/desktop-bugs.py\n"
            "      lenient run; unmet preconditions are SKIPs with reasons\n"
            "  python3 scripts/verify/desktop-bugs.py --mode=strict\n"
            "      milestone gate; any FAIL or SKIP exits non-zero\n"
            "  python3 scripts/verify/desktop-bugs.py --only bug03 --verbose\n"
            "      one bug, with the unmet-precondition detail printed\n"
            "  python3 scripts/verify/desktop-bugs.py --mode=strict --json\n"
            "      machine-readable report for CI\n"
            "  python3 scripts/verify/desktop-bugs.py --list\n"
            "      show the bugs and their preconditions without running\n"
            "\n"
            "exit codes: 0 all PASS (lenient: no FAIL), 1 FAIL or strict SKIP, "
            "2 usage error"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--mode", choices=("lenient", "strict"), default="lenient",
                        help="lenient (default): unmet preconditions skip; "
                             "strict: unmet preconditions fail and skips exit "
                             "non-zero")
    parser.add_argument("--only", action="append", default=None,
                        metavar="BUG",
                        help="run only the given bug id or label prefix, e.g. "
                             "--only bug01 or --only bug03-terminal-close "
                             "(repeatable)")
    parser.add_argument("--json", action="store_true",
                        help="print a JSON report instead of the table")
    parser.add_argument("--verbose", "-v", action="store_true",
                        help="print unmet preconditions and full failure text")
    parser.add_argument("--list", action="store_true",
                        help="list the bugs and their declared preconditions, "
                             "then exit")
    return parser


def select_bugs(only):
    """Filter BUG_MODULES by ``--only`` values (id or label prefix)."""
    if not only:
        return list(BUG_MODULES)
    selected = []
    unknown = []
    for token in only:
        matched = [entry for entry in BUG_MODULES
                   if entry[0] == token or entry[1] == token
                   or entry[1].startswith(token)]
        if not matched:
            unknown.append(token)
        for entry in matched:
            if entry not in selected:
                selected.append(entry)
    if unknown:
        _die("error: unknown bug selector(s): %s (known: %s)"
             % (", ".join(unknown),
                ", ".join(entry[0] for entry in BUG_MODULES)))
    return selected


def main(argv=None):
    args = build_parser().parse_args(argv)
    harness = load_harness()

    if args.list:
        print_list(select_bugs(args.only), harness)
        return 0

    selected = select_bugs(args.only)
    if not args.json:
        print_probe_banner(harness)
    if args.verbose and not args.json:
        print("environment: %s" % harness.describe_environment())

    results = []
    for key, label, file_name in selected:
        try:
            results.append(run_bug(key, label, file_name, args.mode, harness,
                                   verbose=args.verbose))
        except SystemExit:
            raise
        except Exception as exc:  # a broken module must not hide the others
            broken = BugResult(key, label)
            broken.status = "FAIL"
            broken.reason = "runner error: %s: %s" % (exc.__class__.__name__, exc)
            broken.details = [{"test": "<module>", "kind": "ERROR",
                               "text": traceback.format_exc()}]
            results.append(broken)

    if args.json:
        print(json.dumps({
            "mode": args.mode,
            "environment": harness.describe_environment(),
            "probe": _probe_evidence_dict(harness),
            "results": [result.as_dict() for result in results],
            "summary": {
                "pass": sum(1 for result in results if result.status == "PASS"),
                "fail": sum(1 for result in results if result.status == "FAIL"),
                "env_fail": sum(1 for result in results
                                if result.status == "ENV-FAIL"),
                "skip": sum(1 for result in results if result.status == "SKIP"),
            },
        }, ensure_ascii=False, indent=2))
    else:
        print_report(results, args.mode, verbose=args.verbose)

    failures = [result for result in results if result.status == "FAIL"]
    skips = [result for result in results if result.status == "SKIP"]
    env_failures = [result for result in results if result.status == "ENV-FAIL"]
    if failures:
        return 1
    if env_failures:
        # Not a product verdict, but a run that verified nothing must never
        # look green.  Non-zero in *both* modes, and never silent.
        if not args.json:
            print()
            print("ENV-FAIL: %d bug(s) could not be verified because the test "
                  "client never came up (%s).  This is an environment result, "
                  "not a product defect -- but it is not a pass either."
                  % (len(env_failures),
                     ", ".join(result.label for result in env_failures)))
        return 1
    if args.mode == "strict" and skips:
        if not args.json:
            print()
            print("strict mode: %d SKIP(s) count as failures for the milestone "
                  "gate" % len(skips))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
