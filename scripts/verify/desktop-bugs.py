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
        FAIL  bug05-widget-toggle  -- 2 failures: test_01_ten_toggles...,
                                  test_03_expanded_content...

    Followed by a summary and, on failure, the full assertion text so the
    failing expected/actual pair is visible without re-running anything.

Exit codes
    0  every bug PASSed (lenient: FAIL-free; skips allowed)
    1  at least one FAIL (always) or at least one SKIP (strict only)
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

    Degrades: raises ``SystemExit(2)`` with a readable message when the harness
    file is missing, because the runner is useless without it.
    """
    path = DESKTOP_TESTS / "harness.py"
    if not path.is_file():
        _die("error: %s is missing; the desktop harness must exist before this "
             "runner can work" % path)
    if str(DESKTOP_TESTS) not in sys.path:
        sys.path.insert(0, str(DESKTOP_TESTS))
    spec = importlib.util.spec_from_file_location("desktop_harness", str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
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
    """Outcome of one bug: ``status`` in PASS/FAIL/SKIP plus the evidence."""

    __slots__ = ("key", "label", "status", "reason", "tests", "failures",
                 "details", "elapsed_ms", "preconditions")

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

    def as_dict(self):
        return {
            "key": self.key,
            "label": self.label,
            "status": self.status,
            "reason": self.reason,
            "tests": self.tests,
            "failures": self.failures,
            "details": self.details,
            "elapsed_ms": round(self.elapsed_ms, 1),
            "preconditions": self.preconditions,
        }


class _CollectingResult(unittest.TestResult):
    """TestResult that keeps full failure/error/skip text for the report."""

    def __init__(self):
        unittest.TestResult.__init__(self)
        self.skipped_details = []
        self.details = []

    def addFailure(self, test, err):
        unittest.TestResult.addFailure(self, test, err)
        self._record(test, err, "FAIL")

    def addError(self, test, err):
        unittest.TestResult.addError(self, test, err)
        self._record(test, err, "ERROR")

    def addSkip(self, test, reason):
        unittest.TestResult.addSkip(self, test, reason)
        self.skipped_details.append((test.id().split(".")[-1], reason))

    def _record(self, test, err, kind):
        text = self._exc_info_to_string(err, test)
        self.details.append({
            "test": test.id().split(".")[-1],
            "kind": kind,
            "text": text,
        })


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
        if mode == "strict":
            result.status = "FAIL"
            result.reason = "preconditions unmet (strict): " + "; ".join(ordered)
        else:
            result.status = "SKIP"
            result.reason = "preconditions unmet: " + "; ".join(ordered)
        result.elapsed_ms = (time.monotonic() - started) * 1000.0
        return result

    loader = unittest.TestLoader()
    suite = loader.loadTestsFromModule(module)
    collector = _CollectingResult()
    suite.run(collector)
    result.tests = collector.testsRun
    result.elapsed_ms = (time.monotonic() - started) * 1000.0
    result.failures = [test.id().split(".")[-1] for test, _ in collector.failures]
    result.failures += [test.id().split(".")[-1] for test, _ in collector.errors]
    result.details = collector.details

    skipped = collector.skipped_details
    if collector.failures or collector.errors:
        result.status = "FAIL"
        kinds = []
        if collector.failures:
            kinds.append("%d failure(s)" % len(collector.failures))
        if collector.errors:
            kinds.append("%d error(s)" % len(collector.errors))
        result.reason = "%s: %s" % (", ".join(kinds),
                                    ", ".join(result.failures[:4]))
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
    total_ms = sum(result.elapsed_ms for result in results)
    print("summary: %d PASS, %d FAIL, %d SKIP (%.0f ms)"
          % (passed, failed, skipped, total_ms))

    detail = [result for result in results
              if result.status == "FAIL" or (verbose and result.status == "SKIP")]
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
            "results": [result.as_dict() for result in results],
            "summary": {
                "pass": sum(1 for result in results if result.status == "PASS"),
                "fail": sum(1 for result in results if result.status == "FAIL"),
                "skip": sum(1 for result in results if result.status == "SKIP"),
            },
        }, ensure_ascii=False, indent=2))
    else:
        print_report(results, args.mode, verbose=args.verbose)

    failures = [result for result in results if result.status == "FAIL"]
    skips = [result for result in results if result.status == "SKIP"]
    if failures:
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
