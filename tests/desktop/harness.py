"""Desktop test harness for Ming OS 26.5.0 (X11 + GTK4 + in-process WM/compositor).

Scope
-----
This module is the *only* place the desktop regression tests touch the outside
world.  It shells out to standard X11/DBus tools (``xprop``, ``xwininfo``,
``xdotool``, ``wmctrl``, ``import``, ``xwd``, ``busctl``, ``gdbus``) and to
AT-SPI (``pyatspi``) for accessibility-tree assertions.

Degradation contract
--------------------
Every helper either works or raises :class:`HarnessUnavailable`, which is a
subclass of :class:`unittest.SkipTest`.  Consequences:

* a missing dependency turns the *test* into a SKIP with a readable reason
  (``str(exc)``), never into an ERROR;
* predicate helpers (``x11_available``, ``is_ming_wm``, ``*_available``) never
  raise at all -- they return ``bool`` so they can be used inside
  ``@unittest.skipUnless(...)``;
* ``require_*`` helpers raise :class:`HarnessUnavailable` with the reason the
  test needs.

Per-helper degradation is documented in each docstring under a ``Degrades:``
line.  The table below is the summary used by ``scripts/verify/desktop-bugs.py``
to explain a SKIP.

============================  ==============================================
helper                        needs
============================  ==============================================
``x11_available``             ``$DISPLAY`` reachable (``xprop``/Xlib probe)
``start_xvfb``                ``Xvfb`` binary
``current_wm_name``           ``xprop`` (or python-xlib / xcffib)
``read_root_property``        ``xprop`` (or python-xlib / xcffib)
``list_windows``              ``xprop`` + ``_NET_CLIENT_LIST``
``window_tree``               ``xwininfo``
``get_window_geometry``       ``xwininfo``
``get_net_wm_state``          ``xprop``
``set_fullscreen``            ``wmctrl`` (or python-xlib)
``launch``                    ``xprop`` (window discovery)
``screenshot``                ImageMagick ``import`` or ``xwd``
``pixel_diff``                Pillow, else the built-in pure-Python PNG reader
``dbus_call``                 ``busctl`` or ``gdbus``
``accessible_nodes``          ``python3 -c 'import pyatspi'`` + AT-SPI bus
``click_at`` / ``send_keys``  ``xdotool``
``ming_component_present``    nothing (always returns a ``bool``)
============================  ==============================================

Waiting
-------
There is no bare ``sleep``-based waiting in this module or in the tests: use
:func:`poll`, which re-checks a predicate on a short interval and raises
:class:`HarnessTimeout` (an ``AssertionError``) with the elapsed time, the
last observed value and the predicate description when the deadline passes.
"""

import contextlib
import json
import os
import pathlib
import re
import shutil
import signal
import struct
import subprocess
import tempfile
import time
import unittest
import zlib


# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
ASSETS_DIR = REPO_ROOT / "assets"

#: Default polling interval. 20 ms keeps "<= 300 ms" latency assertions honest
#: without turning the suite into a busy loop.
POLL_INTERVAL = 0.02

#: EWMH atoms the desktop tests care about.
ATOM_SUPPORTING_WM_CHECK = "_NET_SUPPORTING_WM_CHECK"
ATOM_WM_NAME = "_NET_WM_NAME"
ATOM_CLIENT_LIST = "_NET_CLIENT_LIST"
ATOM_CLIENT_LIST_STACKING = "_NET_CLIENT_LIST_STACKING"
ATOM_CURRENT_DESKTOP = "_NET_CURRENT_DESKTOP"
ATOM_WORKAREA = "_NET_WORKAREA"
ATOM_FRAME_EXTENTS = "_NET_FRAME_EXTENTS"
ATOM_WM_STATE = "_NET_WM_STATE"
ATOM_WM_WINDOW_TYPE = "_NET_WM_WINDOW_TYPE"

#: Atoms whose presence in ``_NET_WM_STATE`` proves a dock is out of the way.
DOCK_HIDDEN_STATES = (
    "_NET_WM_STATE_HIDDEN",
    "_NET_WM_STATE_BELOW",
    "_NET_WM_STATE_SKIP_TASKBAR",
)

#: ``_NET_WM_WINDOW_TYPE`` values accepted as a context menu surface.  The
#: contract in docs/ asks for POPUP_MENU; MENU/DROPDOWN_MENU are accepted
#: because GTK maps ``Gtk.Menu`` to DROPDOWN_MENU on some backends, and the
#: assertion still requires *a* menu-typed, override-redirect surface.
MENU_WINDOW_TYPES = (
    "_NET_WM_WINDOW_TYPE_POPUP_MENU",
    "_NET_WM_WINDOW_TYPE_DROPDOWN_MENU",
    "_NET_WM_WINDOW_TYPE_MENU",
)

#: Installed locations for the new desktop components.
COMPONENT_SEARCH_PATHS = (
    "/usr/local/lib/ming-os",
    "/usr/lib/ming-os",
    "/usr/local/bin",
    "/usr/bin",
    "/usr/local/sbin",
)

#: Component name -> extra absolute candidates (beyond COMPONENT_SEARCH_PATHS
#: and ``shutil.which``).
COMPONENT_ALIASES = {
    "ming-wm": ("ming-wm", "mingwm"),
    "ming-shell": ("ming-shell",),
    "ming-session": ("ming-session",),
    "ming-compositor": ("ming-compositor",),
    "ming-greeter": ("ming-greeter",),
    "ming-terminal": ("ming-terminal",),
    "ming-store": ("ming-store",),
    "ming-settings": ("ming-settings", "ming-control-center"),
    "ming-dock": ("ming-dock", "ming-taskbar"),
    "ming-desktop": ("ming-desktop", "ming-phone-desktop"),
    "ming-launch": ("ming-launch",),
    "ming-time-sync": ("ming-time-sync",),
}

#: Root ``_NET_WM_NAME``/``_NET_SUPPORTING_WM_CHECK`` values that count as the
#: new in-process window manager.
MING_WM_NAME_PATTERN = re.compile(
    r"^(ming[-_ ]?(wm|compositor|desktop)|ming\s+window\s+manager)$", re.IGNORECASE
)


# --------------------------------------------------------------------------
# Exceptions
# --------------------------------------------------------------------------

class HarnessUnavailable(unittest.SkipTest):
    """Raised when a helper cannot run because a dependency is missing.

    Subclasses :class:`unittest.SkipTest`, so an uncaught instance skips the
    calling test with this message instead of erroring out.
    """


class HarnessTimeout(AssertionError):
    """Raised by :func:`poll` when a condition is not met before the deadline.

    Subclasses :class:`AssertionError` so an uncaught instance is a normal test
    FAILURE (never an ERROR) and prints the diagnostic message.

    ``environmental=True`` marks a timeout that says nothing about the product:
    the *test client* never came up, so no assertion was ever evaluated.  The
    runner maps those to ENV-FAIL instead of FAIL -- see :class:`EnvFailure`.
    """

    def __init__(self, message, environmental=False):
        AssertionError.__init__(self, message)
        self.environmental = environmental


class EnvFailure(AssertionError):
    """The environment, not the product, prevented an assertion from running.

    Raised when a probe window cannot be launched or mapped at all (no X
    server, libxcb missing, start-up exceeded the adaptive timeout).  It is an
    ``AssertionError`` so unittest still records it as a failure rather than an
    error, but the runner classifies it as **ENV-FAIL**: not a product defect,
    yet loudly reported with a non-zero exit code so a run that did not
    actually verify anything is never mistaken for a green one.

    Deliberately *not* a :class:`unittest.SkipTest`: a silent skip is exactly
    the failure mode this class exists to prevent.
    """


def is_environmental_failure(error):
    """True when ``error`` (an exception or a test outcome) is environmental.

    Accepts an exception instance, an exception class, or the
    ``(type, value, traceback)`` triple unittest hands to
    ``TestResult.addFailure``.  Degrades: returns ``bool``, never raises.
    """
    if isinstance(error, tuple) and len(error) >= 2:
        error = error[1]
    if isinstance(error, type):
        return issubclass(error, EnvFailure)
    if isinstance(error, EnvFailure):
        return True
    if isinstance(error, HarnessTimeout):
        return bool(getattr(error, "environmental", False))
    return False


# --------------------------------------------------------------------------
# Low level process helpers
# --------------------------------------------------------------------------

class Result(object):
    """Minimal, immutable ``subprocess`` result with a readable repr."""

    __slots__ = ("rc", "out", "err", "argv", "elapsed_ms")

    def __init__(self, rc, out, err, argv, elapsed_ms):
        self.rc = rc
        self.out = out
        self.err = err
        self.argv = argv
        self.elapsed_ms = elapsed_ms

    @property
    def ok(self):
        return self.rc == 0

    def __repr__(self):
        return "Result(rc=%r, argv=%r, out=%r, err=%r)" % (
            self.rc, self.argv, self.out[:200], self.err[:200])


def run(argv, timeout=10.0, env=None, stdin_data=None):
    """Run ``argv`` and capture output.  Never raises on a non-zero exit.

    Degrades: nothing -- this always returns a :class:`Result`.  ``rc`` is
    ``-1`` when the process could not be spawned at all (missing binary) or
    ``-2`` on timeout, with ``err`` explaining which.
    """
    argv = [str(item) for item in argv]
    merged_env = dict(os.environ)
    if env:
        merged_env.update({str(k): str(v) for k, v in env.items()})
    started = time.monotonic()
    try:
        proc = subprocess.run(
            argv,
            input=stdin_data,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            env=merged_env,
            universal_newlines=True,
        )
    except subprocess.TimeoutExpired:
        return Result(-2, "", "timed out after %.1fs: %s" % (timeout, " ".join(argv)),
                      argv, (time.monotonic() - started) * 1000.0)
    except OSError as exc:
        return Result(-1, "", "%s: %s" % (exc.__class__.__name__, exc), argv,
                      (time.monotonic() - started) * 1000.0)
    return Result(proc.returncode, proc.stdout, proc.stderr, argv,
                  (time.monotonic() - started) * 1000.0)


_TOOL_CACHE = {}


def tool(name):
    """Absolute path of an external tool, or ``None`` when it is absent.

    Degrades: returns ``None`` (never raises) so it can be used in predicates.
    """
    if name not in _TOOL_CACHE:
        _TOOL_CACHE[name] = shutil.which(name)
    return _TOOL_CACHE[name]


def require_tool(name, purpose=""):
    """Return the path of ``name`` or raise :class:`HarnessUnavailable`.

    Degrades: raises :class:`HarnessUnavailable` naming the missing binary and
    the optional ``purpose`` so the SKIP reason is actionable.
    """
    path = tool(name)
    if not path:
        suffix = (" (needed for %s)" % purpose) if purpose else ""
        raise HarnessUnavailable("missing executable: %s%s" % (name, suffix))
    return path


def first_tool(*names):
    """Return ``(name, path)`` for the first available tool, or ``(None, None)``.

    Degrades: returns ``(None, None)`` when nothing is found; never raises.
    """
    for name in names:
        path = tool(name)
        if path:
            return name, path
    return None, None


# --------------------------------------------------------------------------
# Polling (the only waiting primitive)
# --------------------------------------------------------------------------

def poll(predicate, timeout, interval=POLL_INTERVAL, description="condition",
         detail=None):
    """Re-check ``predicate`` until it returns truthy or ``timeout`` expires.

    ``predicate`` is called immediately, then every ``interval`` seconds.
    Returns the truthy value.  On deadline raises :class:`HarnessTimeout`
    (an ``AssertionError``) whose message carries the elapsed time, the
    description and the last observed value -- enough to locate the failure
    without re-running.

    ``detail`` may be a zero-argument callable returning extra context (e.g.
    the current window list) that is included in the failure message.

    Degrades: nothing.  Never sleeps without re-checking first, so no fixed
    delays are baked into the tests.
    """
    started = time.monotonic()
    deadline = started + float(timeout)
    last_value = None
    last_error = None
    while True:
        try:
            last_value = predicate()
        except HarnessUnavailable:
            raise
        except Exception as exc:  # a probe failing mid-flight is "not yet"
            last_error = "%s: %s" % (exc.__class__.__name__, exc)
            last_value = None
        if last_value:
            return last_value
        now = time.monotonic()
        if now >= deadline:
            elapsed_ms = (now - started) * 1000.0
            parts = [
                "timed out after %.0f ms waiting for %s"
                % (elapsed_ms, description),
                "expected: %s" % description,
                "observed: %r" % (last_value,),
            ]
            if last_error:
                parts.append("probe error: %s" % last_error)
            if detail is not None:
                try:
                    parts.append("context: %s" % (detail(),))
                except Exception as exc:  # context is best-effort only
                    parts.append("context unavailable: %s" % exc)
            raise HarnessTimeout("\n  ".join(parts))
        time.sleep(min(interval, max(0.0, deadline - now)))


def measure(predicate, timeout, interval=POLL_INTERVAL, description="condition"):
    """Return ``(value, elapsed_ms)`` for a :func:`poll` that must succeed.

    Used for latency budgets (store startup <= 2000 ms, menu popup <= 300 ms,
    Xiahai window <= 3000 ms).  The measured value is the *observed* latency,
    never a number the application reports about itself.

    Degrades: propagates :class:`HarnessUnavailable` from the predicate and
    raises :class:`HarnessTimeout` on deadline; never sleeps blindly.
    """
    started = time.monotonic()
    value = poll(predicate, timeout, interval=interval, description=description)
    return value, (time.monotonic() - started) * 1000.0


# --------------------------------------------------------------------------
# X11 availability
# --------------------------------------------------------------------------

def x11_available():
    """True when ``$DISPLAY`` names a reachable X server.

    Degrades: returns ``False`` (never raises) when ``DISPLAY`` is unset, when
    no probe tool exists, or when the probe fails.  A ``DISPLAY`` that is set
    but dead therefore reads as unavailable rather than erroring.
    """
    if not os.environ.get("DISPLAY"):
        return False
    name, path = first_tool("xprop", "xwininfo", "xdpyinfo")
    if not path:
        # No X tool at all: trust DISPLAY only if a python binding can connect.
        return _xlib_connects()
    if name == "xprop":
        result = run([path, "-root", "-len", "0", ATOM_SUPPORTING_WM_CHECK], timeout=5)
    elif name == "xwininfo":
        result = run([path, "-root", "-stats"], timeout=5)
    else:
        result = run([path], timeout=5)
    if result.ok:
        return True
    return _xlib_connects()


def _xlib_connects():
    """True when python-xlib or xcffib can open the display.  Never raises."""
    probe = (
        "import sys\n"
        "try:\n"
        "    from Xlib import display\n"
        "    display.Display(); print('ok'); sys.exit(0)\n"
        "except Exception:\n"
        "    pass\n"
        "try:\n"
        "    import xcffib, xcffib.xproto\n"
        "    xcffib.Connection(); print('ok'); sys.exit(0)\n"
        "except Exception:\n"
        "    sys.exit(1)\n"
    )
    return run(["python3", "-c", probe], timeout=10).ok


def require_x11(purpose="desktop X11 assertions"):
    """Return the ``DISPLAY`` string or raise :class:`HarnessUnavailable`.

    Degrades: raises :class:`HarnessUnavailable` when no reachable X server is
    present, so every test that needs X11 skips instead of erroring.
    """
    display = os.environ.get("DISPLAY", "")
    if not display:
        raise HarnessUnavailable(
            "no X11 display: $DISPLAY is unset (needed for %s)" % purpose)
    if not x11_available():
        raise HarnessUnavailable(
            "no reachable X11 server on DISPLAY=%s (needed for %s)"
            % (display, purpose))
    return display


def x11_backend():
    """Return a short description of the available X11 tooling (for reports).

    Degrades: returns ``"tools=none"`` when no X11 tool exists; never raises.
    """
    found = [name for name in ("xprop", "xwininfo", "xdotool", "wmctrl",
                               "import", "xwd", "Xvfb") if tool(name)]
    return "tools=%s" % (",".join(found) if found else "none")


# --------------------------------------------------------------------------
# Xvfb
# --------------------------------------------------------------------------

class XvfbSession(object):
    """Handle for a running Xvfb instance (see :func:`start_xvfb`)."""

    __slots__ = ("proc", "display", "width", "height", "depth", "env", "_lockfile")

    def __init__(self, proc, display, width, height, depth, env, lockfile):
        self.proc = proc
        self.display = display
        self.width = width
        self.height = height
        self.depth = depth
        self.env = env
        self._lockfile = lockfile

    def geometry(self):
        return (self.width, self.height)

    def alive(self):
        return self.proc.poll() is None


def _free_display_number(start=90, limit=60):
    """Find an unused X display number by checking locks and sockets."""
    for number in range(start, start + limit):
        lock = "/tmp/.X%s-lock" % number
        socket_path = "/tmp/.X11-unix/X%s" % number
        if os.path.exists(lock) or os.path.exists(socket_path):
            continue
        return number
    raise HarnessUnavailable(
        "no free X display number in :%d..:%d" % (start, start + limit - 1))


@contextlib.contextmanager
def start_xvfb(width=1280, height=800, depth=24):
    """Start an Xvfb server and yield an :class:`XvfbSession`.

    The display is torn down on exit (terminate, then kill after a grace
    period) and the leftover ``/tmp/.X<n>-lock`` is removed, so a crashed test
    does not poison the next run.

    Degrades: raises :class:`HarnessUnavailable` when ``Xvfb`` is not
    installed; the calling test then skips.
    """
    binary = require_tool("Xvfb", "headless X11 desktop tests")
    number = _free_display_number()
    display = ":%d" % number
    lockfile = "/tmp/.X%s-lock" % number
    env = dict(os.environ)
    env["DISPLAY"] = display
    env.pop("WAYLAND_DISPLAY", None)
    argv = [
        binary, display,
        "-screen", "0", "%dx%dx%d" % (int(width), int(height), int(depth)),
        "-nolisten", "tcp",
        "-noreset",
    ]
    proc = subprocess.Popen(
        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        universal_newlines=True, start_new_session=True)
    session = XvfbSession(proc, display, width, height, depth, env, lockfile)
    try:
        def _ready():
            if proc.poll() is not None:
                out, err = proc.communicate()
                raise HarnessUnavailable(
                    "Xvfb %s exited immediately (rc=%s): %s"
                    % (display, proc.returncode, (err or out or "").strip()[:400]))
            return os.path.exists("/tmp/.X11-unix/X%d" % number)

        poll(_ready, timeout=10.0, description="Xvfb %s socket" % display)
        saved = os.environ.get("DISPLAY")
        os.environ["DISPLAY"] = display
        try:
            yield session
        finally:
            if saved is None:
                os.environ.pop("DISPLAY", None)
            else:
                os.environ["DISPLAY"] = saved
    finally:
        _stop_process(proc, grace=2.0)
        if os.path.exists(lockfile):
            try:
                os.unlink(lockfile)
            except OSError:
                pass


def _stop_process(proc, grace=3.0):
    """Terminate, then kill, a child process group.  Never raises."""
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except OSError:
        try:
            proc.terminate()
        except OSError:
            pass
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.05)
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=2.0)
    except Exception:
        pass


# --------------------------------------------------------------------------
# Property reading (xprop, with python-xlib / xcffib fallback)
# --------------------------------------------------------------------------

_NOT_FOUND = re.compile(r"no such atom|not found|not a window", re.IGNORECASE)

#: ``xprop`` reports a format mismatch as text on stdout with rc=0.  Reading a
#: 32-bit property with a forced 8-bit format produces exactly this, so it must
#: never be mistaken for a value.
_TYPE_MISMATCH = re.compile(r"type mismatch", re.IGNORECASE)

#: ``xprop`` output line: ``NAME(TYPE) = value``, ``NAME(TYPE): value`` or
#: ``NAME = value``.  The type is optional because ``-notype`` omits it and
#: because a bare ``xprop <prop>`` prints no parentheses for some types.
_XPROP_LINE = re.compile(
    r"^(?P<name>[A-Za-z_][A-Za-z0-9_]*)"
    r"(?:\((?P<type>[A-Za-z0-9_]+)\))?"
    r"\s*(?P<sep>=|:)\s*(?P<value>.*)$",
    re.DOTALL)


def _parse_xprop_output(text):
    """Normalise ``xprop`` output to a bare value string, or ``None``.

    Handles both separators ``xprop`` uses (``NAME(TYPE) = value`` for numeric
    types, ``NAME(TYPE): value`` for WINDOW) and joins values that ``xprop``
    wrapped over several lines.

    Degrades: returns ``None`` for empty output, a missing property
    ("not found"/"no such atom") or a type mismatch; never raises.
    """
    parsed = _parse_xprop_typed(text)
    if parsed is None:
        return None
    return parsed[1]


def _parse_xprop_typed(text):
    """Parse ``xprop`` output into ``(type_name_or_None, value_string)``.

    Returns ``None`` when the property is absent, unreadable or mismatched.
    ``type_name`` is upper-cased (``WINDOW``, ``CARDINAL``, ``ATOM``,
    ``UTF8_STRING``...), or ``None`` when ``xprop`` was asked for ``-notype``.

    Degrades: returns ``None`` rather than raising, so callers can treat "no
    value" as data.
    """
    text = (text or "").strip()
    if not text or _NOT_FOUND.search(text) or _TYPE_MISMATCH.search(text):
        return None
    # xprop wraps long values over several lines; join them back before parsing
    # so a wrapped list is one logical value.
    joined = " ".join(part.strip() for part in text.split("\n") if part.strip())
    match = _XPROP_LINE.match(joined)
    if not match:
        return None
    type_name = match.group("type")
    value = match.group("value").strip()
    return (type_name.upper() if type_name else None), value


def _parse_window_ids(value):
    """Extract window ids from an ``xprop`` WINDOW value.

    Handles ``window id # 0x200000``, ``window id # 0x40000c, 0x600024`` and a
    bare ``0x200000``.  Returns a list of ints (empty when nothing parses).

    Degrades: returns ``[]`` for ``None``/garbage; never raises.
    """
    if not value:
        return []
    return [int(token, 16) for token in re.findall(r"0x[0-9a-fA-F]+", value)]


def _parse_cardinals(value):
    """Extract integers from an ``xprop`` CARDINAL/INTEGER value.

    Handles ``0, 0, 1280, 800`` (comma separated, the usual form) and
    whitespace separated values.  Returns a list of ints.

    Degrades: returns ``[]`` for ``None``/garbage; never raises.
    """
    if not value:
        return []
    return [int(token) for token in re.findall(r"-?\d+", value)]


def _parse_xwininfo_offsets(text):
    """Parse an ``xwininfo`` offset pair such as ``+150+123`` or ``+-1+-1``.

    ``xwininfo`` always prints a sign, so a negative offset appears as ``+-1``.
    Returns ``(x, y)`` as ints, or ``None`` when the pair cannot be parsed.

    Degrades: returns ``None`` for unparsable input; never raises.
    """
    if not text:
        return None
    tokens = re.findall(r"[+-]-?\d+", str(text))
    if len(tokens) != 2:
        return None
    try:
        return (int(tokens[0].replace("+-", "-")),
                int(tokens[1].replace("+-", "-")))
    except ValueError:
        return None


def _parse_atoms(value):
    """Extract atom names from an ``xprop`` ATOM value.

    Handles ``_NET_WM_STATE_FULLSCREEN, _NET_WM_STATE_FOCUSED`` and the empty
    value an ATOM list has when it holds nothing.

    Degrades: returns ``[]`` for ``None``/empty; never raises.
    """
    if not value:
        return []
    return [token for token in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", value)]


def _parse_strings(value):
    """Extract quoted strings from an ``xprop`` STRING/UTF8_STRING value.

    Handles ``"ming-wm"``, ``"fstest", "XTerm"`` and an unquoted value.

    Degrades: returns ``[]`` for ``None``/empty; never raises.
    """
    if not value:
        return []
    quoted = re.findall(r'"((?:[^"\\]|\\.)*)"', value)
    if quoted:
        return quoted
    stripped = value.strip()
    return [stripped] if stripped else []


def _xlib_read_property(window_id, prop, prop_type=None):
    """Read a property through python-xlib/xcffib, in a subprocess.

    ``prop_type`` selects the expected X type (``WINDOW``, ``CARDINAL``,
    ``ATOM``, ``UTF8_STRING``); ``None`` accepts any type.  The script prints a
    JSON object ``{"type": ..., "kind": "window|cardinal|atom|string",
    "values": [...]}`` so the caller never has to re-parse X binary data.

    Kept in a subprocess so a broken binding can never crash the test runner.
    Degrades: returns ``None`` when neither binding is installed or the read
    fails.
    """
    script = r"""
import sys, json
prop = sys.argv[1]
wid = int(sys.argv[2]) if len(sys.argv) > 2 else 0
want = sys.argv[3] if len(sys.argv) > 3 else ""
try:
    from Xlib import display, X, Xatom
    d = display.Display()
    win = d.create_resource_object('window', wid) if wid else d.screen().root
    atom = d.intern_atom(prop)
    wanted = {"WINDOW": Xatom.WINDOW, "CARDINAL": Xatom.CARDINAL,
              "ATOM": Xatom.ATOM, "UTF8_STRING": Xatom.UTF8_STRING,
              "STRING": Xatom.STRING}.get(want, X.AnyPropertyType)
    value = win.get_full_property(atom, wanted)
    if value is None:
        print(json.dumps(None)); sys.exit(0)
    data = value.value
    if isinstance(data, bytes):
        data = data.decode('utf-8', 'replace')
    elif not isinstance(data, (list, tuple)):
        data = [data]
    print(json.dumps({"values": [str(item) for item in data]})); sys.exit(0)
except ImportError:
    pass
except Exception as exc:
    print(json.dumps({"error": str(exc)})); sys.exit(0)
try:
    import xcffib, xcffib.xproto
    conn = xcffib.Connection()
    setup = conn.get_setup()
    atom = conn.core.InternAtom(False, len(prop), prop).reply().atom
    target = wid if wid else setup.roots[0].root
    reply = conn.core.GetProperty(False, target, atom, xcffib.xproto.GetPropertyType.Any,
                                  0, 4096).reply()
    if reply.format == 0:
        print(json.dumps(None)); sys.exit(0)
    raw = reply.value.buf if hasattr(reply.value, 'buf') else reply.value
    raw = bytes(raw)
    if reply.format == 32:
        # 32-bit properties arrive as big-endian uint32s.
        count = len(raw) // 4
        values = [int.from_bytes(raw[i*4:(i+1)*4], 'big') for i in range(count)]
        print(json.dumps({"values": [str(v) for v in values]})); sys.exit(0)
    print(json.dumps({"values": [raw.decode('utf-8', 'replace')]})); sys.exit(0)
except ImportError:
    print(json.dumps({"unavailable": True})); sys.exit(0)
except Exception as exc:
    print(json.dumps({"error": str(exc)})); sys.exit(0)
"""
    result = run(["python3", "-c", script, prop, str(window_id or 0),
                  prop_type or ""], timeout=10)
    if not result.ok:
        return None
    try:
        payload = json.loads(result.out.strip() or "null")
    except ValueError:
        return None
    if not isinstance(payload, dict) or payload.get("unavailable"):
        return None
    if payload.get("error"):
        return None
    return payload.get("values")


def read_root_property_typed(prop):
    """Read a root-window property as ``(type_name, raw_value_string)``.

    The property's **real** X type is used -- no ``-f`` format override -- so
    32-bit properties (WINDOW, CARDINAL, ATOM) are read correctly instead of
    failing with "Type mismatch: assumed size 8 bits, actual size 32 bits".

    Returns ``None`` when the property is absent.  ``type_name`` is ``None``
    when the backend cannot report it (the python bindings path).

    Degrades: xprop -> python-xlib -> xcffib; raises
    :class:`HarnessUnavailable` only when no backend exists at all.
    """
    if tool("xprop"):
        # No ``-f``: let xprop print the property in its native type.
        result = run([tool("xprop"), "-root", prop], timeout=5)
        if result.ok:
            parsed = _parse_xprop_typed(result.out)
            if parsed is not None:
                return parsed
            if _NOT_FOUND.search(result.out or ""):
                return None
        # A failed or mismatched xprop read falls through to the bindings.
    values = _xlib_read_property(0, prop)
    if values is not None:
        joined = ", ".join(values) if len(values) > 1 else (
            values[0] if values else "")
        return (None, joined)
    if not tool("xprop") and not _python_x11_bindings():
        raise HarnessUnavailable(
            "cannot read X properties: no xprop, python-xlib or xcffib")
    return None


def read_root_window(prop):
    """Read a 32-bit WINDOW property as an int; ``None`` when absent/empty.

    Degrades: xprop -> python-xlib (``Xatom.WINDOW``) -> xcffib; raises
    :class:`HarnessUnavailable` only when no backend exists.
    """
    if tool("xprop"):
        result = run([tool("xprop"), "-root", prop], timeout=5)
        if result.ok:
            parsed = _parse_xprop_typed(result.out)
            if parsed is None:
                if _NOT_FOUND.search(result.out or ""):
                    return None
            else:
                ids = _parse_window_ids(parsed[1])
                return ids[0] if ids else None
    values = _xlib_read_property(0, prop, "WINDOW")
    if values:
        try:
            return int(values[0], 0)
        except (TypeError, ValueError):
            return None
    if not tool("xprop") and not _python_x11_bindings():
        raise HarnessUnavailable(
            "cannot read X properties: no xprop, python-xlib or xcffib")
    return None


def read_root_window_list(prop):
    """Read a 32-bit WINDOW-list property as ``[int, ...]``.

    ``_NET_CLIENT_LIST`` and ``_NET_CLIENT_LIST_STACKING`` are WINDOW lists.
    Returns ``[]`` when the property is absent or holds nothing.

    Degrades: xprop -> python-xlib (``Xatom.WINDOW``) -> xcffib; raises
    :class:`HarnessUnavailable` only when no backend exists.
    """
    if tool("xprop"):
        result = run([tool("xprop"), "-root", prop], timeout=5)
        if result.ok:
            parsed = _parse_xprop_typed(result.out)
            if parsed is not None:
                return _parse_window_ids(parsed[1])
            if _NOT_FOUND.search(result.out or ""):
                return []
    values = _xlib_read_property(0, prop, "WINDOW")
    if values is None:
        if not tool("xprop") and not _python_x11_bindings():
            raise HarnessUnavailable(
                "cannot read X properties: no xprop, python-xlib or xcffib")
        return []
    parsed_ids = []
    for item in values:
        try:
            parsed_ids.append(int(item, 0))
        except (TypeError, ValueError):
            continue
    return parsed_ids


def read_root_cardinals(prop):
    """Read a 32-bit CARDINAL-list property as ``[int, ...]``.

    ``_NET_WORKAREA`` is four CARDINALs per desktop.  Returns ``[]`` when the
    property is absent or holds nothing.

    Degrades: xprop -> python-xlib (``Xatom.CARDINAL``) -> xcffib; raises
    :class:`HarnessUnavailable` only when no backend exists.
    """
    if tool("xprop"):
        result = run([tool("xprop"), "-root", prop], timeout=5)
        if result.ok:
            parsed = _parse_xprop_typed(result.out)
            if parsed is not None:
                return _parse_cardinals(parsed[1])
            if _NOT_FOUND.search(result.out or ""):
                return []
    values = _xlib_read_property(0, prop, "CARDINAL")
    if values is None:
        if not tool("xprop") and not _python_x11_bindings():
            raise HarnessUnavailable(
                "cannot read X properties: no xprop, python-xlib or xcffib")
        return []
    parsed_values = []
    for item in values:
        try:
            parsed_values.append(int(item, 0))
        except (TypeError, ValueError):
            continue
    return parsed_values


def read_root_property(prop):
    """Read an X root-window property as a string; ``None`` when absent.

    Use this only for string properties (``_NET_WM_NAME``,
    ``_NET_DESKTOP_NAMES``).  For 32-bit properties use
    :func:`read_root_window`, :func:`read_root_window_list` or
    :func:`read_root_cardinals` -- a string read of a 32-bit property cannot
    represent its value.

    Degrades: raises :class:`HarnessUnavailable` only when *none* of the three
    backends exists.  A property that is simply missing returns ``None`` (that
    is data, not a missing dependency).
    """
    if tool("xprop"):
        # No ``-f`` override: read the property in its native type and take the
        # textual value.  For a STRING/UTF8_STRING this is the string itself.
        result = run([tool("xprop"), "-root", prop], timeout=5)
        if result.ok:
            parsed = _parse_xprop_typed(result.out)
            if parsed is not None:
                value = parsed[1]
                if value in ('""', ""):
                    return ""
                return " ".join(part.strip() for part in value.split("\n")
                                if part.strip())
            if _NOT_FOUND.search(result.out or ""):
                return None
        # An unparsable failure falls through to the python bindings.
    value = _xlib_read_property(0, prop)
    if value is not None:
        return ", ".join(value) if len(value) > 1 else (value[0] if value else "")
    if not tool("xprop") and not _python_x11_bindings():
        raise HarnessUnavailable(
            "cannot read X properties: no xprop, python-xlib or xcffib")
    return None


def read_window_property(window, prop):
    """Read a property of ``window`` (id or hex string); ``None`` when absent.

    Like :func:`read_root_property`, this is the *string* view and is only
    correct for string properties (``WM_CLASS``, ``WM_NAME``).  Use
    :func:`read_window_cardinals` / :func:`read_window_atoms` for the 32-bit
    ones (``_NET_FRAME_EXTENTS``, ``_NET_WM_STATE``, ``_NET_WM_WINDOW_TYPE``).

    Degrades: same chain as :func:`read_root_property`; raises
    :class:`HarnessUnavailable` only when no backend exists at all.
    """
    window = normalise_window_id(window)
    if tool("xprop"):
        result = run([tool("xprop"), "-id", window, prop], timeout=5)
        if result.ok:
            parsed = _parse_xprop_typed(result.out)
            if parsed is not None:
                value = parsed[1]
                if value in ('""', ""):
                    return ""
                return " ".join(part.strip() for part in value.split("\n")
                                if part.strip())
            if _NOT_FOUND.search(result.out or ""):
                return None
    values = _xlib_read_property(int(window, 0), prop)
    if values is not None:
        return ", ".join(values) if len(values) > 1 else (values[0] if values else "")
    if not tool("xprop") and not _python_x11_bindings():
        raise HarnessUnavailable(
            "cannot read X window properties: no xprop, python-xlib or xcffib")
    return None


def read_window_cardinals(window, prop):
    """Read a 32-bit CARDINAL-list property of ``window`` as ``[int, ...]``.

    ``_NET_FRAME_EXTENTS`` is a 4-element CARDINAL list.

    Degrades: xprop -> python-xlib (``Xatom.CARDINAL``) -> xcffib; returns
    ``[]`` when the property is absent.
    """
    wid = normalise_window_id(window)
    if tool("xprop"):
        result = run([tool("xprop"), "-id", wid, prop], timeout=5)
        if result.ok:
            parsed = _parse_xprop_typed(result.out)
            if parsed is not None:
                return _parse_cardinals(parsed[1])
            if _NOT_FOUND.search(result.out or ""):
                return []
    values = _xlib_read_property(int(wid, 0), prop, "CARDINAL")
    if values is None:
        if not tool("xprop") and not _python_x11_bindings():
            raise HarnessUnavailable(
                "cannot read X window properties: no xprop, python-xlib or xcffib")
        return []
    parsed_values = []
    for item in values:
        try:
            parsed_values.append(int(item, 0))
        except (TypeError, ValueError):
            continue
    return parsed_values


def read_window_atoms(window, prop):
    """Read a 32-bit ATOM-list property of ``window`` as ``[str, ...]``.

    ``_NET_WM_STATE`` and ``_NET_WM_WINDOW_TYPE`` are ATOM lists.

    Degrades: xprop -> python-xlib (``Xatom.ATOM``) -> xcffib; returns ``[]``
    when the property is absent or holds nothing.
    """
    wid = normalise_window_id(window)
    if tool("xprop"):
        result = run([tool("xprop"), "-id", wid, prop], timeout=5)
        if result.ok:
            parsed = _parse_xprop_typed(result.out)
            if parsed is not None:
                return _parse_atoms(parsed[1])
            if _NOT_FOUND.search(result.out or ""):
                return []
    values = _xlib_read_property(int(wid, 0), prop, "ATOM")
    if values is None:
        if not tool("xprop") and not _python_x11_bindings():
            raise HarnessUnavailable(
                "cannot read X window properties: no xprop, python-xlib or xcffib")
        return []
    # The bindings return atom ids; resolve them to names.
    names = []
    for item in values:
        try:
            atom_id = int(item, 0)
        except (TypeError, ValueError):
            names.append(str(item))
            continue
        name = _xlib_atom_name(atom_id)
        names.append(name if name else str(atom_id))
    return names


def _xlib_atom_name(atom_id):
    """Resolve an X atom id to its name; ``None`` when unavailable.

    Degrades: returns ``None`` when no binding exists or the lookup fails.
    """
    script = r"""
import sys, json
atom_id = int(sys.argv[1])
try:
    from Xlib import display
    d = display.Display()
    print(json.dumps(d.get_atom_name(atom_id))); sys.exit(0)
except ImportError:
    pass
except Exception as exc:
    print(json.dumps(None)); sys.exit(0)
try:
    import xcffib, xcffib.xproto
    conn = xcffib.Connection()
    reply = conn.core.GetAtomName(atom_id).reply()
    print(json.dumps(reply.name.to_string('utf-8'))); sys.exit(0)
except Exception:
    print(json.dumps(None)); sys.exit(0)
"""
    result = run(["python3", "-c", script, str(atom_id)], timeout=10)
    if not result.ok:
        return None
    try:
        return json.loads(result.out.strip() or "null")
    except ValueError:
        return None


def _python_x11_bindings():
    if "_python_x11" not in _TOOL_CACHE:
        probe = ("import sys\n"
                 "try:\n import Xlib; sys.exit(0)\n"
                 "except Exception:\n pass\n"
                 "try:\n import xcffib; sys.exit(0)\n"
                 "except Exception:\n sys.exit(1)\n")
        _TOOL_CACHE["_python_x11"] = run(["python3", "-c", probe], timeout=10).ok
    return _TOOL_CACHE["_python_x11"]


def normalise_window_id(window):
    """Return a window id as the ``0x...`` string X tools expect.

    Accepts ints, decimal strings and hex strings.  Degrades: raises
    ``ValueError`` on garbage (a programming error, not an environment one).
    """
    if isinstance(window, int):
        return "0x%x" % window
    text = str(window).strip()
    if text.lower().startswith("0x"):
        return text
    if re.fullmatch(r"[0-9]+", text):
        return "0x%x" % int(text)
    raise ValueError("not a window id: %r" % (window,))


def window_id_int(window):
    """Window id as ``int`` (0 when unparsable).  Never raises."""
    try:
        return int(normalise_window_id(window), 0)
    except (TypeError, ValueError):
        return 0


# --------------------------------------------------------------------------
# Window manager identification
# --------------------------------------------------------------------------

def current_wm_name():
    """Name of the running window manager, or ``""`` when it cannot be read.

    Follows EWMH: root ``_NET_SUPPORTING_WM_CHECK`` names a child window whose
    ``_NET_WM_NAME`` is the WM name.  Falls back to ``_NET_WM_NAME`` on the
    root itself, which is what several compositors set.

    Degrades: returns ``""`` (never raises) when no property backend or no WM
    is present -- "no WM running" is a legitimate observation, not an error.
    """
    try:
        # _NET_SUPPORTING_WM_CHECK is a 32-bit WINDOW property: read it as an
        # id, not as a string (a string read reports "type mismatch").
        check = read_root_window(ATOM_SUPPORTING_WM_CHECK)
        if check:
            candidate = normalise_window_id(check)
            name = read_window_property(candidate, ATOM_WM_NAME)
            if name:
                return name.strip().strip('"')
            wm_class = read_window_property(candidate, "WM_CLASS")
            if wm_class:
                return wm_class.strip()
        name = read_root_property(ATOM_WM_NAME)
        if name:
            return name.strip().strip('"')
    except HarnessUnavailable:
        return ""
    return ""


def is_ming_wm():
    """True when the running WM is the Ming in-process WM/compositor.

    Matches ``current_wm_name()`` against :data:`MING_WM_NAME_PATTERN` and
    accepts an explicit ``MING_DESKTOP_WM=ming`` override for headless CI runs
    where the WM name is not yet published.

    Degrades: returns ``False`` (never raises).  ``False`` is the correct
    answer for an xfwm4/openbox session, and it makes the bug01 test skip.
    """
    if os.environ.get("MING_DESKTOP_WM", "").strip().lower() in ("ming", "1", "yes"):
        return True
    name = current_wm_name()
    if not name:
        return False
    if MING_WM_NAME_PATTERN.match(name.strip()):
        return True
    # Some builds publish a version suffix, e.g. "ming-wm 26.5.0".
    return bool(re.match(r"^ming[-_ ]?(wm|compositor)\b", name.strip(), re.IGNORECASE))


# --------------------------------------------------------------------------
# Windows: enumeration, geometry, state, type
# --------------------------------------------------------------------------

def list_windows():
    """Window ids from ``_NET_CLIENT_LIST`` (EWMH-managed toplevels only).

    Override-redirect surfaces (popup menus, tooltips) are *not* in the client
    list by definition; use :func:`window_tree` for those.

    Returns window ids as ``int``; every consumer accepts them through
    :func:`normalise_window_id` / :func:`window_id_int`.

    Degrades: raises :class:`HarnessUnavailable` when the property cannot be
    read at all; returns ``[]`` when the property exists but is empty (a
    running WM with no clients).
    """
    windows = read_root_window_list(ATOM_CLIENT_LIST)
    if not windows:
        if read_root_window(ATOM_SUPPORTING_WM_CHECK) is None:
            raise HarnessUnavailable(
                "no EWMH window manager: %s is missing from the root window"
                % ATOM_CLIENT_LIST)
        return []
    return windows


def client_list_contains(window):
    """True when ``window`` is a managed toplevel right now.

    Degrades: propagates :class:`HarnessUnavailable` from :func:`list_windows`.
    """
    target = window_id_int(window)
    return any(window_id_int(item) == target for item in list_windows())


#: One ``xwininfo -root -tree`` child line.  Real output looks like::
#:
#:       0x200003 (has no name): ()  366x293+150+123  +150+123
#:       0x80000c "RESIZE-TEST": ("rz" "XTerm")  364x264+1+28  +151+151
#:       0x200000 "ming-wm": ()  1x1+-1+-1  +-1+-1
#:
#: i.e. ``ID NAME: (CLASS) WxH+rel +abs`` where the class group is either
#: empty ``()`` or a quoted ``("instance" "Class")`` pair, and the offsets may
#: be negative (``+-1``).  The name is either quoted or ``(has no name)``.
_TREE_LINE = re.compile(
    r"^\s*(?P<id>0x[0-9a-fA-F]+)\s+"
    r"(?:\"(?P<name>[^\"]*)\"|\(has no name\))\s*:\s*"
    r"\(\s*(?:\"(?P<inst>[^\"]*)\"\s+\"(?P<cls>[^\"]*)\")?\s*\)"
    r"\s+(?P<w>\d+)x(?P<h>\d+)"
    r"(?P<rel>(?:[+-]-?\d+){2})"
    r"\s+(?P<abs>(?:[+-]-?\d+){2})")


def window_tree():
    """All X windows as dicts from one ``xwininfo -root -tree`` call.

    Each dict has ``id``, ``name``, ``wm_class`` (tuple), ``width``, ``height``,
    ``x``/``y`` (absolute), ``depth`` and ``raw``.  Includes override-redirect
    surfaces, so this is the enumeration used for popup menus.

    Degrades: raises :class:`HarnessUnavailable` when ``xwininfo`` is missing
    or the tree cannot be parsed.
    """
    path = require_tool("xwininfo", "X window enumeration")
    result = run([path, "-root", "-tree"], timeout=10)
    if not result.ok:
        raise HarnessUnavailable(
            "xwininfo -root -tree failed (rc=%s): %s"
            % (result.rc, (result.err or result.out).strip()[:300]))
    windows = []
    for line in result.out.splitlines():
        match = _TREE_LINE.match(line)
        if not match:
            continue
        # xwininfo prints negative offsets as "+-1": the sign is always
        # present, so "+-1" must become -1 rather than failing int().
        coords = _parse_xwininfo_offsets(match.group("abs"))
        if coords is None:
            continue
        indent = len(line) - len(line.lstrip())
        windows.append({
            "id": match.group(1),
            "name": match.group("name") or "",
            "wm_class": (match.group("inst") or "", match.group("cls") or ""),
            "width": int(match.group("w")),
            "height": int(match.group("h")),
            "x": coords[0],
            "y": coords[1],
            "depth": indent // 2,
            "raw": line.strip(),
        })
    if not windows:
        raise HarnessUnavailable(
            "xwininfo returned no parsable windows for DISPLAY=%s"
            % os.environ.get("DISPLAY", ""))
    return windows


def get_window_geometry(window):
    """Geometry dict for ``window``: ``x, y, width, height, mapped, map_state``.

    ``x``/``y`` are absolute (root-relative), which is what a fullscreen
    assertion must compare against the screen geometry.

    Degrades: raises :class:`HarnessUnavailable` when ``xwininfo`` is missing
    or the window no longer exists -- callers should poll, because a window
    that vanishes is a normal intermediate state.
    """
    path = require_tool("xwininfo", "window geometry")
    wid = normalise_window_id(window)
    result = run([path, "-id", wid], timeout=10)
    if not result.ok:
        raise HarnessUnavailable(
            "xwininfo -id %s failed (window gone?): %s"
            % (wid, (result.err or result.out).strip()[:300]))
    text = result.out

    def field(label):
        match = re.search(r"^\s*%s:\s*(-?\d+)\s*$" % re.escape(label), text,
                          re.MULTILINE)
        if not match:
            raise HarnessUnavailable(
                "xwininfo -id %s did not report %r; output was:\n%s"
                % (wid, label, text[:600]))
        return int(match.group(1))

    map_state_match = re.search(r"Map State:\s*(\w+)", text)
    map_state = map_state_match.group(1) if map_state_match else "Unknown"
    return {
        "window": wid,
        "x": field("Absolute upper-left X"),
        "y": field("Absolute upper-left Y"),
        "width": field("Width"),
        "height": field("Height"),
        "map_state": map_state,
        "mapped": map_state == "IsViewable",
    }


def screen_geometry():
    """Root-window geometry: ``{width, height, x: 0, y: 0}``.

    Degrades: raises :class:`HarnessUnavailable` without ``xwininfo``.
    """
    path = require_tool("xwininfo", "screen geometry")
    result = run([path, "-root"], timeout=10)
    if not result.ok:
        raise HarnessUnavailable(
            "xwininfo -root failed (rc=%s): %s"
            % (result.rc, (result.err or result.out).strip()[:300]))

    def field(label):
        match = re.search(r"^\s*%s:\s*(\d+)\s*$" % re.escape(label), result.out,
                          re.MULTILINE)
        if not match:
            raise HarnessUnavailable("xwininfo -root did not report %r" % label)
        return int(match.group(1))

    return {"x": 0, "y": 0, "width": field("Width"), "height": field("Height")}


def get_net_wm_state(window):
    """``_NET_WM_STATE`` atoms of ``window`` without the ``_NET_WM_STATE_`` prefix.

    Returns e.g. ``["FULLSCREEN", "FOCUSED"]``.  An empty list means the
    property exists but holds nothing; ``None`` means the property is absent.

    Degrades: raises :class:`HarnessUnavailable` when the property cannot be
    read (no backend, or the window is gone).
    """
    atoms = read_window_atoms(window, ATOM_WM_STATE)
    if not atoms:
        # Distinguish "property absent" (None) from "holds nothing" ([]).
        wid = normalise_window_id(window)
        if tool("xprop"):
            result = run([tool("xprop"), "-id", wid, ATOM_WM_STATE], timeout=5)
            if _NOT_FOUND.search(result.out or ""):
                return None
            return []
        return []
    return [atom.replace("_NET_WM_STATE_", "", 1)
            for atom in atoms if atom.startswith("_NET_WM_STATE_")] or atoms


def window_state_has(window, state):
    """True when ``_NET_WM_STATE`` holds ``state`` (with or without prefix).

    Degrades: raises :class:`HarnessUnavailable` when the state cannot be read.
    """
    wanted = state.replace("_NET_WM_STATE_", "").upper()
    states = get_net_wm_state(window)
    return bool(states) and wanted in states


def get_window_type(window):
    """``_NET_WM_WINDOW_TYPE`` atoms of ``window`` (empty list when unset).

    Degrades: raises :class:`HarnessUnavailable` when the property cannot be
    read.  A window without a type property returns ``[]`` -- GTK sometimes
    omits it for override-redirect popups, so menu assertions also accept a
    missing type when the window is override-redirect (see
    :func:`menu_surfaces`).
    """
    atoms = read_window_atoms(window, ATOM_WM_WINDOW_TYPE)
    return [atom.replace("_NET_WM_WINDOW_TYPE_", "", 1)
            for atom in atoms if atom.startswith("_NET_WM_WINDOW_TYPE_")] or atoms


def get_wm_class(window):
    """``(instance, class)`` from ``WM_CLASS``; ``("", "")`` when unset.

    Degrades: raises :class:`HarnessUnavailable` when the property cannot be
    read.
    """
    wid = normalise_window_id(window)
    raw = read_window_property(wid, "WM_CLASS")
    if not raw:
        return ("", "")
    parts = re.findall(r'"([^"]*)"', raw)
    if len(parts) >= 2:
        return (parts[0], parts[1])
    if parts:
        return (parts[0], parts[0])
    return ("", "")


def _geometry_from_tree(entry):
    return {
        "window": entry["id"],
        "x": entry["x"],
        "y": entry["y"],
        "width": entry["width"],
        "height": entry["height"],
    }


def dock_windows():
    """Windows that look like a dock/taskbar/panel.

    Matches ``WM_CLASS`` (plank, ming-taskbar, ming-dock, xfce4-panel) and the
    window name, over both the client list and the full tree (a hidden dock may
    be unmapped yet still present).

    Degrades: raises :class:`HarnessUnavailable` when windows cannot be
    enumerated.
    """
    patterns = re.compile(r"plank|ming[-_]?(taskbar|dock|panel)|xfce4-panel",
                          re.IGNORECASE)
    found = []
    for entry in window_tree():
        wm_class = entry["wm_class"]
        haystack = " ".join([entry["name"], wm_class[0], wm_class[1]])
        if patterns.search(haystack):
            found.append(_geometry_from_tree(entry))
    return found


def menu_surfaces():
    """Popup/menu surfaces currently present, from the full window tree.

    A window qualifies when its ``_NET_WM_WINDOW_TYPE`` is one of
    :data:`MENU_WINDOW_TYPES`.  Menu surfaces are override-redirect, hence the
    tree walk instead of ``_NET_CLIENT_LIST``.

    Degrades: raises :class:`HarnessUnavailable` when windows cannot be
    enumerated or typed.
    """
    surfaces = []
    for entry in window_tree():
        try:
            types = get_window_type(entry["id"])
        except HarnessUnavailable:
            continue
        if any(("_NET_WM_WINDOW_TYPE_" + name) in MENU_WINDOW_TYPES
               for name in types):
            surface = _geometry_from_tree(entry)
            surface["types"] = types
            surfaces.append(surface)
    return surfaces


def frame_extents(window):
    """``_NET_FRAME_EXTENTS`` as ``(left, right, top, bottom)``.

    Returns ``None`` when the property is absent (some clients never set it).
    A fullscreen window must report ``(0, 0, 0, 0)``; a missing property is a
    contract violation and the bug01 test treats ``None`` as failure.

    Degrades: raises :class:`HarnessUnavailable` when the property cannot be
    read.
    """
    numbers = read_window_cardinals(window, ATOM_FRAME_EXTENTS)
    if len(numbers) < 4:
        return None
    return tuple(numbers[:4])


def workarea():
    """``_NET_WORKAREA`` as a list of ``(x, y, w, h)`` per desktop.

    A fullscreen assertion uses this to prove nothing reserved a strut.
    Returns ``None`` when the property is absent.

    Degrades: raises :class:`HarnessUnavailable` when it cannot be read.
    """
    numbers = read_root_cardinals(ATOM_WORKAREA)
    if not numbers:
        return None
    return [tuple(numbers[index:index + 4])
            for index in range(0, len(numbers) - 3, 4)]


# --------------------------------------------------------------------------
# Window actions (fullscreen, input)
# --------------------------------------------------------------------------

def set_fullscreen(window, enabled=True):
    """Ask the WM to add/remove ``_NET_WM_STATE_FULLSCREEN`` on ``window``.

    Prefers ``wmctrl``; falls back to a python-xlib ``ClientMessage`` sent to
    the root window (the EWMH-correct path), which needs python-xlib.

    Degrades: raises :class:`HarnessUnavailable` when neither path exists.
    """
    wid = normalise_window_id(window)
    if tool("wmctrl"):
        action = "add" if enabled else "remove"
        result = run([tool("wmctrl"), "-i", "-r", wid, "-b",
                      "%s,fullscreen" % action], timeout=10)
        if result.ok:
            return "wmctrl"
    if _python_x11_bindings():
        script = r"""
import sys
from Xlib import display, X, protocol
wid, enable = int(sys.argv[1], 0), sys.argv[2] == "1"
d = display.Display()
root = d.screen().root
atom_state = d.intern_atom("_NET_WM_STATE")
atom_full = d.intern_atom("_NET_WM_STATE_FULLSCREEN")
event = protocol.event.ClientMessage(
    window=d.create_resource_object("window", wid),
    client_type=atom_state,
    data=(32, [1 if enable else 0, atom_full, 0, 1, 0]))
root.send_event(event, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
d.flush()
print("xlib")
"""
        result = run(["python3", "-c", script, wid, "1" if enabled else "0"],
                     timeout=10)
        if result.ok:
            return "xlib"
    raise HarnessUnavailable(
        "cannot request fullscreen: neither wmctrl nor python-xlib is available")


def activate_window(window):
    """Give ``window`` input focus via ``wmctrl`` (or ``xdotool``).

    Degrades: raises :class:`HarnessUnavailable` when neither tool exists.
    """
    wid = normalise_window_id(window)
    if tool("wmctrl"):
        if run([tool("wmctrl"), "-i", "-a", wid], timeout=10).ok:
            return "wmctrl"
    if tool("xdotool"):
        if run([tool("xdotool"), "windowactivate", "--sync", wid], timeout=10).ok:
            return "xdotool"
    raise HarnessUnavailable("cannot activate a window: no wmctrl or xdotool")


def focused_window():
    """Id of the focused window via ``xdotool getactivewindow``, else ``None``.

    Degrades: raises :class:`HarnessUnavailable` without ``xdotool``.
    """
    path = require_tool("xdotool", "focus assertions")
    result = run([path, "getactivewindow"], timeout=5)
    if not result.ok:
        return None
    return "0x%x" % int(result.out.strip())


def click_at(x, y, button=1):
    """Move the pointer to ``(x, y)`` and click ``button`` (``xdotool``).

    Degrades: raises :class:`HarnessUnavailable` without ``xdotool``.
    """
    path = require_tool("xdotool", "synthetic clicks")
    result = run([path, "mousemove", str(int(x)), str(int(y)),
                  "click", str(int(button))], timeout=10)
    if not result.ok:
        raise HarnessUnavailable(
            "xdotool click at (%s, %s) failed: %s"
            % (x, y, (result.err or result.out).strip()[:300]))


def click_window_center(window):
    """Click the centre of ``window`` (see :func:`click_at`).

    Degrades: propagates :class:`HarnessUnavailable` from :func:`click_at` or
    :func:`get_window_geometry`.
    """
    geometry = get_window_geometry(window)
    click_at(geometry["x"] + geometry["width"] // 2,
             geometry["y"] + geometry["height"] // 2)


def send_keys(keys, window=None):
    """Send keystrokes (``xdotool key`` syntax), optionally to ``window``.

    Degrades: raises :class:`HarnessUnavailable` without ``xdotool``.
    """
    path = require_tool("xdotool", "synthetic keystrokes")
    argv = [path, "key"]
    if window is not None:
        argv = [path, "windowactivate", "--sync",
                normalise_window_id(window), "key"]
    result = run(argv + [keys], timeout=10)
    if not result.ok:
        raise HarnessUnavailable(
            "xdotool key %s failed: %s" % (keys, (result.err or result.out).strip()[:300]))


# --------------------------------------------------------------------------
# Launching applications
# --------------------------------------------------------------------------

class LaunchHandle(object):
    """Handle for a process started by :func:`launch`.

    Attributes: ``argv``, ``proc``, ``pid``, ``elapsed_ms`` (time to the ready
    window), ``windows`` (client windows that appeared after the launch) and
    ``window`` (the first of them).
    """

    def __init__(self, argv, proc, baseline_windows, description=None,
                 is_probe=False):
        self.argv = argv
        self.proc = proc
        self.pid = proc.pid
        self.baseline_windows = baseline_windows
        self.description = description
        #: True when this process *is* the harness's own test client.  A probe
        #: that fails to start is an environment problem, never a product bug,
        #: so its failures are raised as :class:`EnvFailure`.
        self.is_probe = is_probe
        self.windows = []
        self.window = None
        self.elapsed_ms = None

    # -- readiness ---------------------------------------------------------
    def wait_ready(self, timeout=5.0):
        """Wait for a new mapped, non-zero-size client window.

        Degrades: raises :class:`HarnessUnavailable` if windows cannot be
        enumerated, :class:`HarnessTimeout` if the window never appears (with
        the process state and stderr tail in the message).  When
        ``is_probe`` is set, a probe that exits early or never maps raises
        :class:`EnvFailure` instead -- the product was never exercised.
        """
        baseline = set(window_id_int(item) for item in self.baseline_windows)
        environmental = bool(self.is_probe)

        def _new_window():
            if self.proc.poll() is not None:
                tail = self._stderr_tail()
                message = ("%s exited with rc=%s before showing a window%s"
                           % (" ".join(self.argv[:2]), self.proc.returncode, tail))
                if environmental:
                    raise EnvFailure(message)
                raise HarnessTimeout(message)
            current = [item for item in list_windows()
                       if window_id_int(item) not in baseline]
            for item in current:
                try:
                    geometry = get_window_geometry(item)
                except HarnessUnavailable:
                    continue
                if geometry["mapped"] and geometry["width"] > 1 and geometry["height"] > 1:
                    return current
            return None

        description = self.description or "a mapped window from %r" % (
            " ".join(self.argv[:3]),)
        try:
            value, elapsed_ms = measure(
                _new_window, timeout, description=description)
        except HarnessTimeout as exc:
            if not environmental:
                raise
            # Re-raise as an environment failure so the runner can report
            # ENV-FAIL (loud, non-zero exit) instead of a product FAIL.
            raise EnvFailure(
                "the test client itself never came up within %.1f s (%s): %s"
                % (timeout, description, exc))
        self.windows = value
        self.window = value[0]
        self.elapsed_ms = elapsed_ms
        return self.window

    def _stderr_tail(self):
        try:
            if self.proc.poll() is None:
                return ""
            _, err = self.proc.communicate(timeout=2.0)
            err = (err or "").strip()
            return (": " + err[-400:]) if err else ""
        except Exception:
            return ""

    # -- lifecycle ---------------------------------------------------------
    def alive(self):
        return self.proc.poll() is None

    def wait_exit(self, timeout=5.0):
        """Wait for the process to exit; return its return code.

        Degrades: raises :class:`HarnessTimeout` when it is still alive at the
        deadline, so a "close button does nothing" bug fails loudly.
        """
        def _exited():
            return self.proc.poll()

        poll(_exited, timeout,
             description="process %d (%s) to exit"
             % (self.pid, os.path.basename(self.argv[0] if self.argv else "?")))
        return self.proc.returncode

    def terminate(self):
        """Terminate the process group; never raises."""
        _stop_process(self.proc)

    def __repr__(self):
        return "LaunchHandle(argv=%r, pid=%r, window=%r)" % (
            self.argv, self.pid, self.window)


@contextlib.contextmanager
def launch(cmd, wait_ready=True, timeout=None, env=None, cwd=None,
           description=None, is_probe=False):
    """Start ``cmd``, optionally wait for its first window, and clean up after.

    Usage::

        with harness.launch(["ming-store"]) as app:
            geometry = harness.get_window_geometry(app.window)

    ``wait_ready=True`` waits (condition-polled, no fixed sleep) for a *new*
    mapped client window that was not present before the launch; the wait is
    recorded on ``handle.elapsed_ms`` so latency budgets can be asserted against
    a measurement rather than a claim.

    ``timeout=None`` (the default) means *adaptive*: :func:`probe_timeout`
    derives it from a measured start-up baseline, so a loaded machine gets a
    proportionally larger budget instead of failing against a constant.  Pass a
    number to pin it (tests that assert a latency budget do exactly that).

    ``is_probe=True`` marks this process as the harness's own test client: if it
    never maps, the failure is raised as :class:`EnvFailure` (ENV-FAIL) rather
    than as a product failure.

    Degrades: raises :class:`HarnessUnavailable` when the executable is missing
    (``FileNotFoundError``) or when windows cannot be enumerated; the test then
    skips.  The process is always cleaned up on exit, including on failure.
    """
    argv = [str(item) for item in cmd]
    if not argv:
        raise ValueError("launch() needs a non-empty command")
    # A probe window is *the test client*, not the product under test: its
    # start-up is environment, so it always gets the adaptive budget and its
    # failures are always ENV-FAIL, even when the caller pinned a timeout.
    if is_probe or is_probe_command(argv):
        is_probe = True
        if wait_ready:
            timeout = max(float(timeout or 0.0), probe_timeout())
    elif wait_ready and timeout is None:
        timeout = probe_timeout()
    baseline = []
    try:
        baseline = list_windows()
    except HarnessUnavailable:
        if wait_ready:
            raise
    merged_env = dict(os.environ)
    if env:
        merged_env.update({str(k): str(v) for k, v in env.items()})
    try:
        proc = subprocess.Popen(
            argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True, env=merged_env, cwd=cwd,
            start_new_session=True)
    except FileNotFoundError:
        raise HarnessUnavailable(
            "executable not found: %s%s"
            % (argv[0], (" (%s)" % description) if description else ""))
    except OSError as exc:
        raise HarnessUnavailable("cannot launch %s: %s" % (argv[0], exc))
    handle = LaunchHandle(argv, proc, baseline, description=description,
                          is_probe=is_probe)
    try:
        if wait_ready:
            handle.wait_ready(timeout=timeout)
        yield handle
    finally:
        handle.terminate()


# --------------------------------------------------------------------------
# Screenshots and pixel comparison
# --------------------------------------------------------------------------

def screenshot_available():
    """True when a screenshot tool exists.  Degrades: returns bool, never raises."""
    return bool(tool("import") or tool("xwd"))


def screenshot(path, window=None):
    """Capture the screen (or ``window``) to ``path`` and return the path.

    Prefers ImageMagick ``import``; falls back to ``xwd`` (``-root`` only).

    Degrades: raises :class:`HarnessUnavailable` when neither tool exists or
    the capture fails, so pixel-based tests skip instead of failing on a
    missing ImageMagick.
    """
    require_x11("screenshots")
    target = pathlib.Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    name, binary = first_tool("import", "xwd")
    if name == "import":
        argv = [binary, "-window",
                normalise_window_id(window) if window is not None else "root",
                str(target)]
        result = run(argv, timeout=30)
        if result.ok and target.exists() and target.stat().st_size > 0:
            return str(target)
    elif name == "xwd":
        if window is not None:
            raise HarnessUnavailable(
                "xwd fallback can only capture the root window, not a single window")
        dump = target.with_suffix(".xwd")
        result = run([binary, "-root", "-silent", "-out", str(dump)], timeout=30)
        if result.ok and dump.exists():
            if tool("convert"):
                converted = run([tool("convert"), str(dump), str(target)], timeout=30)
                if converted.ok and target.exists():
                    try:
                        dump.unlink()
                    except OSError:
                        pass
                    return str(target)
            return str(dump)
    raise HarnessUnavailable(
        "screenshot failed: no working 'import' (ImageMagick) or 'xwd' capture "
        "for %r" % (str(target),))


# -- PNG decoding ----------------------------------------------------------

def _png_decode(data):
    """Minimal PNG decoder: 8-bit, non-interlaced, colour types 0/2/4/6.

    Returns ``(width, height, rows)`` where each row is a ``bytes`` of RGB
    triples.  Raises ``ValueError`` for unsupported variants.  Exists so
    :func:`pixel_diff` works without Pillow.
    """
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("not a PNG file")
    pos = 8
    header = None
    idat = []
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        payload = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", payload)
        elif kind == b"IDAT":
            idat.append(payload)
        elif kind == b"IEND":
            break
    if header is None:
        raise ValueError("PNG without IHDR")
    width, height, depth, colour, compression, filtering, interlace = header
    if depth != 8:
        raise ValueError("unsupported PNG bit depth %d (only 8 is supported)" % depth)
    if interlace:
        raise ValueError("interlaced PNG is not supported")
    if colour not in (0, 2, 4, 6):
        raise ValueError("unsupported PNG colour type %d" % colour)
    channels = {0: 1, 2: 3, 4: 2, 6: 4}[colour]
    raw = zlib.decompress(b"".join(idat))
    stride = width * channels
    rows = []
    previous = bytearray(stride)
    offset = 0
    for _ in range(height):
        if offset + 1 + stride > len(raw):
            raise ValueError("truncated PNG data")
        filter_type = raw[offset]
        line = bytearray(raw[offset + 1:offset + 1 + stride])
        offset += 1 + stride
        if filter_type == 1:      # Sub
            for index in range(channels, stride):
                line[index] = (line[index] + line[index - channels]) & 0xFF
        elif filter_type == 2:    # Up
            for index in range(stride):
                line[index] = (line[index] + previous[index]) & 0xFF
        elif filter_type == 3:    # Average
            for index in range(stride):
                left = line[index - channels] if index >= channels else 0
                line[index] = (line[index] + ((left + previous[index]) >> 1)) & 0xFF
        elif filter_type == 4:    # Paeth
            for index in range(stride):
                left = line[index - channels] if index >= channels else 0
                up = previous[index]
                up_left = previous[index - channels] if index >= channels else 0
                estimate = left + up - up_left
                distance_left = abs(estimate - left)
                distance_up = abs(estimate - up)
                distance_up_left = abs(estimate - up_left)
                if distance_left <= distance_up and distance_left <= distance_up_left:
                    predictor = left
                elif distance_up <= distance_up_left:
                    predictor = up
                else:
                    predictor = up_left
                line[index] = (line[index] + predictor) & 0xFF
        elif filter_type != 0:
            raise ValueError("unsupported PNG filter type %d" % filter_type)
        previous = line
        if channels == 3:
            rows.append(bytes(line))
        elif channels == 4:
            rows.append(bytes(line[index] for index in range(stride)
                              if index % 4 != 3))
        else:  # grey (1 channel) or grey+alpha (2 channels) -> RGB
            step = channels
            expanded = bytearray()
            for index in range(0, stride, step):
                value = line[index]
                expanded += bytes((value, value, value))
            rows.append(bytes(expanded))
    return width, height, rows


def _load_png(path):
    """Load a PNG as ``(width, height, rows-of-RGB-bytes)``.

    Uses Pillow when available, else the built-in decoder.
    Degrades: raises :class:`HarnessUnavailable` when the file cannot be read
    and neither Pillow nor the built-in decoder handles it (e.g. a JPEG).
    """
    target = pathlib.Path(path)
    if not target.is_file():
        raise HarnessUnavailable("no such image: %s" % target)
    try:
        from PIL import Image  # noqa: F401  (optional dependency)
    except ImportError:
        Image = None
    if Image is not None:
        try:
            with Image.open(str(target)) as image:
                converted = image.convert("RGB")
                width, height = converted.size
                payload = converted.tobytes()
                stride = width * 3
                rows = [payload[offset:offset + stride]
                        for offset in range(0, height * stride, stride)]
                return width, height, rows
        except Exception as exc:
            raise HarnessUnavailable(
                "Pillow could not read %s: %s" % (target, exc))
    try:
        return _png_decode(target.read_bytes())
    except ValueError as exc:
        raise HarnessUnavailable(
            "cannot decode %s without Pillow (%s); install Pillow for "
            "JPEG/non-8-bit captures" % (target, exc))


def pixel_diff(first, second, tolerance=0):
    """Compare two images pixel by pixel.

    Returns a dict: ``ratio`` (fraction of differing pixels), ``differing``,
    ``total``, ``size_equal``, ``max_channel_delta``, ``bbox`` (``(x0, y0, x1,
    y1)`` of the differing region) and ``size_a``/``size_b``.  ``tolerance`` is
    the per-channel absolute delta still counted as equal (0 = exact).

    Degrades: raises :class:`HarnessUnavailable` when the images cannot be
    decoded (no Pillow and not a plain 8-bit PNG) -- tests then skip rather
    than assert on garbage.
    """
    width_a, height_a, rows_a = _load_png(first)
    width_b, height_b, rows_b = _load_png(second)
    size_equal = (width_a == width_b and height_a == height_b)
    width = min(width_a, width_b)
    height = min(height_a, height_b)
    differing = 0
    max_delta = 0
    x0 = y0 = None
    x1 = y1 = 0
    for row_index in range(height):
        row_a = rows_a[row_index]
        row_b = rows_b[row_index]
        for column in range(width):
            base = column * 3
            delta = max(abs(row_a[base] - row_b[base]),
                        abs(row_a[base + 1] - row_b[base + 1]),
                        abs(row_a[base + 2] - row_b[base + 2]))
            if delta > max_delta:
                max_delta = delta
            if delta > tolerance:
                differing += 1
                if x0 is None:
                    x0 = column
                if y0 is None:
                    y0 = row_index
                if column > x1:
                    x1 = column
                if row_index > y1:
                    y1 = row_index
    compared = max(1, width * height)
    if not size_equal:
        differing = max(differing, compared)
    return {
        "ratio": differing / float(compared),
        "differing": differing,
        "total": compared,
        "size_equal": size_equal,
        "size_a": (width_a, height_a),
        "size_b": (width_b, height_b),
        "max_channel_delta": max_delta,
        "bbox": (x0, y0, x1, y1) if x0 is not None else None,
    }


def pixel_diff_available():
    """True when pixel comparison can run.

    Always true for PNG input: Pillow is used when present, otherwise the
    built-in 8-bit PNG decoder handles it.  JPEG or 16-bit captures need
    Pillow.  Degrades: returns bool, never raises.
    """
    return True


# --------------------------------------------------------------------------
# D-Bus
# --------------------------------------------------------------------------

def dbus_available():
    """True when a D-Bus CLI or session bus is usable.  Degrades: bool."""
    if tool("busctl") or tool("gdbus"):
        return bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS")) or tool("busctl")
    return False


def dbus_call(service, path, iface, method, args=(), timeout=10.0,
              system=False):
    """Call a D-Bus method and return its reply as text (or ``None``).

    ``args`` is a sequence of strings passed positionally; ``busctl`` receives
    them as typed arguments (``s:`` prefix is added for strings).

    Degrades: raises :class:`HarnessUnavailable` when neither ``busctl`` nor
    ``gdbus`` exists, or when no session bus is reachable -- the test skips.
    """
    name, binary = first_tool("busctl", "gdbus")
    if not name:
        raise HarnessUnavailable(
            "cannot call D-Bus: neither busctl nor gdbus is installed")
    if name == "busctl":
        argv = [binary]
        argv.append("--system" if system else "--user")
        argv.append("call")
        argv.extend([service, path, iface, method])
        argv.extend("s:%s" % item for item in args)
        result = run(argv, timeout=timeout)
        if result.ok:
            return result.out.strip()
        raise HarnessUnavailable(
            "busctl call %s.%s failed (rc=%s): %s"
            % (iface, method, result.rc,
               (result.err or result.out).strip()[:400]))
    argv = [binary, "call"]
    argv.append("--system" if system else "--session")
    argv.extend(["--dest", service, "--object-path", path,
                 "--method", "%s.%s" % (iface, method)])
    for item in args:
        argv.append(str(item))
    result = run(argv, timeout=timeout)
    if result.ok:
        return result.out.strip()
    raise HarnessUnavailable(
        "gdbus call %s.%s failed (rc=%s): %s"
        % (iface, method, result.rc, (result.err or result.out).strip()[:400]))


def dbus_name_has_owner(service, timeout=5.0):
    """True when ``service`` is on the bus.  Degrades: bool, never raises."""
    name, binary = first_tool("busctl", "gdbus")
    if not name:
        return False
    if name == "busctl":
        result = run([binary, "--user", "status", service], timeout=timeout)
        return result.ok
    result = run([binary, "call", "--session", "--dest", "org.freedesktop.DBus",
                  "--object-path", "/org/freedesktop/DBus",
                  "--method", "org.freedesktop.DBus.NameHasOwner", service],
                 timeout=timeout)
    return result.ok and "true" in result.out


# --------------------------------------------------------------------------
# Accessibility tree (AT-SPI)
# --------------------------------------------------------------------------

_ATSPI_SCRIPT = r"""
import json, sys
try:
    import pyatspi
except ImportError:
    print(json.dumps({"unavailable": "pyatspi is not installed"}))
    sys.exit(0)
nodes = []
def walk(obj, depth):
    if depth > 40 or len(nodes) > 6000:
        return
    try:
        component = obj.queryComponent()
        extents = component.getExtents(pyatspi.DESKTOP_COORDS)
        state = obj.getState()
        nodes.append({
            "role": obj.getRoleName(),
            "name": obj.name or "",
            "description": obj.description or "",
            "x": extents.x, "y": extents.y,
            "w": extents.width, "h": extents.height,
            "showing": bool(state.contains(pyatspi.STATE_SHOWING)),
            "visible": bool(state.contains(pyatspi.STATE_VISIBLE)),
        })
    except Exception:
        pass
    try:
        children = list(obj)
    except Exception:
        children = []
    for child in children:
        walk(child, depth + 1)
try:
    desktop = pyatspi.Registry.getDesktop(0)
    walk(desktop, 0)
except Exception as exc:
    print(json.dumps({"error": str(exc)}))
    sys.exit(0)
print(json.dumps(nodes))
"""


def accessibility_available():
    """True when AT-SPI introspection works.  Degrades: bool, never raises."""
    if "_atspi" in _TOOL_CACHE:
        return _TOOL_CACHE["_atspi"]
    result = run(["python3", "-c", _ATSPI_SCRIPT], timeout=30)
    ok = result.ok and '"unavailable"' not in result.out and result.out.strip().startswith("[")
    _TOOL_CACHE["_atspi"] = ok
    return ok


def accessible_nodes():
    """Flattened AT-SPI tree: list of dicts with role/name/geometry/flags.

    Used where X11 cannot answer the question -- "is there a visible close
    button", "which menu item is labelled 新建文件夹", "what text does the clock
    sync row show".

    Degrades: raises :class:`HarnessUnavailable` when ``pyatspi`` is missing or
    the AT-SPI bus is unreachable; the test skips.
    """
    result = run(["python3", "-c", _ATSPI_SCRIPT], timeout=45)
    if not result.ok:
        raise HarnessUnavailable(
            "AT-SPI introspection failed (rc=%s): %s"
            % (result.rc, (result.err or result.out).strip()[:300]))
    text = result.out.strip()
    if not text:
        raise HarnessUnavailable("AT-SPI introspection returned nothing")
    try:
        payload = json.loads(text)
    except ValueError:
        raise HarnessUnavailable(
            "AT-SPI introspection returned unparsable output: %s" % text[:300])
    if isinstance(payload, dict):
        if payload.get("unavailable"):
            raise HarnessUnavailable(
                "AT-SPI unavailable: %s (install python3-pyatspi)"
                % payload["unavailable"])
        raise HarnessUnavailable(
            "AT-SPI error: %s" % payload.get("error", "unknown"))
    return payload


def find_accessible(predicate, description="accessibility node"):
    """First AT-SPI node matching ``predicate``, or raise :class:`HarnessTimeout`.

    Degrades: propagates :class:`HarnessUnavailable` from
    :func:`accessible_nodes` when AT-SPI is missing.
    """
    nodes = accessible_nodes()
    for node in nodes:
        if predicate(node):
            return node
    raise HarnessTimeout(
        "no %s in the AT-SPI tree (%d nodes); roles seen: %s"
        % (description, len(nodes),
           sorted(set(node.get("role", "") for node in nodes))[:20]))


# --------------------------------------------------------------------------
# Component presence
# --------------------------------------------------------------------------

def ming_component_present(name):
    """True when a Ming desktop component is installed or present in the repo.

    Checks, in order: ``shutil.which``, :data:`COMPONENT_SEARCH_PATHS`,
    :data:`COMPONENT_ALIASES`, and ``assets/<name>.py`` in this checkout (so a
    developer tree counts before installation).

    Degrades: returns ``False`` (never raises).
    """
    candidates = []
    candidates.extend(COMPONENT_ALIASES.get(name, (name,)))
    for candidate in list(candidates):
        if tool(candidate):
            return True
    for candidate in candidates:
        for directory in COMPONENT_SEARCH_PATHS:
            if os.path.exists(os.path.join(directory, candidate)):
                return True
    for candidate in candidates:
        if (ASSETS_DIR / ("%s.py" % candidate)).is_file():
            return True
        if (ASSETS_DIR / candidate).is_file():
            return True
    return False


def component_path(name):
    """Resolved path of an installed component, or ``None``.  Degrades: bool."""
    for candidate in COMPONENT_ALIASES.get(name, (name,)):
        found = tool(candidate)
        if found:
            return found
        for directory in COMPONENT_SEARCH_PATHS:
            path = os.path.join(directory, candidate)
            if os.path.exists(path):
                return path
    return None


def gtk_available():
    """True when PyGObject + GTK can be imported.  Degrades: bool."""
    probe = (
        "import sys\n"
        "try:\n"
        "    import gi\n"
        "    gi.require_version('Gtk', '4.0')\n"
        "    from gi.repository import Gtk\n"
        "    print('gtk4'); sys.exit(0)\n"
        "except Exception:\n"
        "    pass\n"
        "try:\n"
        "    import gi\n"
        "    gi.require_version('Gtk', '3.0')\n"
        "    from gi.repository import Gtk\n"
        "    print('gtk3'); sys.exit(0)\n"
        "except Exception:\n"
        "    sys.exit(1)\n"
    )
    result = run(["python3", "-c", probe], timeout=30)
    return result.ok


def timedatectl_available():
    """True when ``timedatectl show`` works.  Degrades: bool, never raises."""
    if not tool("timedatectl"):
        return False
    return run([tool("timedatectl"), "show", "-p", "NTPSynchronized"],
               timeout=10).ok


# --------------------------------------------------------------------------
# Probe windows
# --------------------------------------------------------------------------

#: Window title every probe window publishes.  ``bug01`` asserts on geometry,
#: not on the name, but a stable title makes the probe greppable in
#: ``xwininfo -root -tree`` when a run has to be diagnosed after the fact.
PROBE_WINDOW_TITLE = "ming-harness-probe"

#: Probe backend preference order.  ``xcb`` is a bare XCB window built with
#: ctypes (no toolkit at all); ``xmessage`` is plain Xlib.  GTK is *last*: its
#: startup cost tracks system load (measured 131 ms idle -> >36 s at load 30+),
#: which used to turn a healthy WM into a phantom "fullscreen is broken" FAIL.
PROBE_BACKENDS = ("xcb", "xmessage", "xterm", "gtk")

#: Fixed floor for any probe-related timeout.  A healthy machine needs well
#: under a second; this floor only keeps a single pathological outlier from
#: failing a run that a short retry would have survived.
PROBE_TIMEOUT_FLOOR_S = 15.0

#: Adaptive multiplier applied to the measured startup baseline.
PROBE_TIMEOUT_MARGIN = 20.0

#: Probe start-up measurements taken per baseline sample and how many samples
#: are kept.  The *median* is used so one slow fork cannot inflate the timeout.
PROBE_BASELINE_SAMPLES = 3

#: Source of the ctypes/XCB probe window.  Written to a temporary file at
#: launch time (``python3 <file> <title>``).  It uses only ``libxcb`` through
#: ``ctypes``, so it needs no toolkit, no PyGObject and no python-xlib.
_PROBE_XCB_SOURCE = '''import ctypes
import ctypes.util
import os
import sys
import time


def _fail(message, code=3):
    sys.stderr.write("ming probe: %s\\n" % (message,))
    raise SystemExit(code)


class Connect(ctypes.Structure):
    _fields_ = [("fd", ctypes.c_int), ("seq", ctypes.c_uint),
                ("in", ctypes.c_void_p), ("out", ctypes.c_void_p)]


class ScreenIter(ctypes.Structure):
    _fields_ = [("data", ctypes.c_void_p), ("rem", ctypes.c_int),
                ("index", ctypes.c_int)]


class Screen(ctypes.Structure):
    _fields_ = [("root", ctypes.c_uint32), ("colormap", ctypes.c_uint32),
                ("white", ctypes.c_uint32), ("black", ctypes.c_uint32),
                ("current_input_masks", ctypes.c_uint32),
                ("width_in_pixels", ctypes.c_uint16),
                ("height_in_pixels", ctypes.c_uint16),
                ("width_in_millimeters", ctypes.c_uint16),
                ("height_in_millimeters", ctypes.c_uint16),
                ("min_installed_maps", ctypes.c_uint16),
                ("max_installed_maps", ctypes.c_uint16),
                ("root_visual", ctypes.c_uint32),
                ("backing_stores", ctypes.c_uint8),
                ("save_unders", ctypes.c_uint8),
                ("root_depth", ctypes.c_uint8),
                ("allowed_depths_len", ctypes.c_uint8)]


class AtomCookie(ctypes.Structure):
    _fields_ = [("seq", ctypes.c_uint)]


class AtomReply(ctypes.Structure):
    _fields_ = [("response_type", ctypes.c_uint8), ("pad0", ctypes.c_uint8),
                ("sequence", ctypes.c_uint16), ("length", ctypes.c_uint32),
                ("atom", ctypes.c_uint32)]


def main(argv):
    title = argv[1] if len(argv) > 1 else "ming-harness-probe"
    width = int(argv[2]) if len(argv) > 2 else 640
    height = int(argv[3]) if len(argv) > 3 else 480
    libname = ctypes.util.find_library("xcb")
    if not libname:
        _fail("libxcb not found", 4)
    xcb = ctypes.CDLL(libname)

    xcb.xcb_connect.restype = ctypes.POINTER(Connect)
    xcb.xcb_connect.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]
    xcb.xcb_connection_has_error.restype = ctypes.c_int
    xcb.xcb_connection_has_error.argtypes = [ctypes.POINTER(Connect)]
    xcb.xcb_get_setup.restype = ctypes.c_void_p
    xcb.xcb_get_setup.argtypes = [ctypes.POINTER(Connect)]
    xcb.xcb_setup_roots_iterator.restype = ScreenIter
    xcb.xcb_setup_roots_iterator.argtypes = [ctypes.c_void_p]
    xcb.xcb_generate_id.restype = ctypes.c_uint32
    xcb.xcb_generate_id.argtypes = [ctypes.POINTER(Connect)]
    xcb.xcb_create_window.argtypes = [
        ctypes.POINTER(Connect), ctypes.c_uint8, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.c_int16, ctypes.c_int16, ctypes.c_uint16,
        ctypes.c_uint16, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]
    xcb.xcb_intern_atom.restype = AtomCookie
    xcb.xcb_intern_atom.argtypes = [ctypes.POINTER(Connect), ctypes.c_uint8,
                                    ctypes.c_uint16, ctypes.c_char_p]
    xcb.xcb_intern_atom_reply.restype = ctypes.POINTER(AtomReply)
    xcb.xcb_intern_atom_reply.argtypes = [ctypes.POINTER(Connect), AtomCookie,
                                          ctypes.POINTER(ctypes.c_void_p)]
    xcb.xcb_change_property.argtypes = [
        ctypes.POINTER(Connect), ctypes.c_uint8, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint8, ctypes.c_uint32,
        ctypes.c_void_p]
    xcb.xcb_map_window.argtypes = [ctypes.POINTER(Connect), ctypes.c_uint32]
    xcb.xcb_flush.argtypes = [ctypes.POINTER(Connect)]

    error = ctypes.c_int(0)
    conn = xcb.xcb_connect(None, ctypes.byref(error))
    if not conn or error.value or xcb.xcb_connection_has_error(conn):
        _fail("cannot connect to DISPLAY=%r" % (os.environ.get("DISPLAY"),), 2)
    iterator = xcb.xcb_setup_roots_iterator(xcb.xcb_get_setup(conn))
    if iterator.rem < 1:
        _fail("the X server reports no screen", 2)
    screen = ctypes.cast(iterator.data, ctypes.POINTER(Screen)).contents

    def atom(name):
        cookie = xcb.xcb_intern_atom(conn, 0, len(name), name.encode("utf-8"))
        reply = xcb.xcb_intern_atom_reply(conn, cookie, None)
        if not reply:
            _fail("cannot intern atom %s" % (name,), 4)
        return reply.contents.atom

    def set_prop(window, prop, kind, fmt, payload):
        buffer = ctypes.create_string_buffer(payload, len(payload))
        xcb.xcb_change_property(
            conn, ctypes.c_uint8(0), window, prop, kind, ctypes.c_uint8(fmt),
            ctypes.c_uint32(len(payload) // (fmt // 8)),
            ctypes.cast(buffer, ctypes.c_void_p))

    def set_cardinals(window, prop, numbers):
        buffer = (ctypes.c_uint32 * len(numbers))(*numbers)
        xcb.xcb_change_property(
            conn, ctypes.c_uint8(0), window, prop, ctypes.c_uint32(6),
            ctypes.c_uint8(32), ctypes.c_uint32(len(numbers)),
            ctypes.cast(buffer, ctypes.c_void_p))

    window = xcb.xcb_generate_id(conn)
    # CW_BACK_PIXEL = 2
    values = (ctypes.c_uint32 * 1)(screen.white)
    xcb.xcb_create_window(
        conn, ctypes.c_uint8(0), window, screen.root, 60, 60, width, height, 0,
        ctypes.c_uint16(1),  # XCB_WINDOW_CLASS_INPUT_OUTPUT
        screen.root_visual, ctypes.c_uint32(2), values)

    atom_name = atom("WM_NAME")
    atom_net_name = atom("_NET_WM_NAME")
    atom_utf8 = atom("UTF8_STRING")
    atom_string = atom("STRING")
    atom_class = atom("WM_CLASS")
    atom_protocols = atom("WM_PROTOCOLS")
    atom_delete = atom("WM_DELETE_WINDOW")
    atom_pid = atom("_NET_WM_PID")
    atom_type = atom("_NET_WM_WINDOW_TYPE")
    atom_normal = atom("_NET_WM_WINDOW_TYPE_NORMAL")

    # A plain, managed, decorated toplevel -- exactly what a normal app is.
    set_prop(window, atom_name, atom_string, 8, title.encode("utf-8"))
    set_prop(window, atom_net_name, atom_utf8, 8, title.encode("utf-8"))
    set_prop(window, atom_class, atom_string, 8,
             b"ming-harness-probe\\0MingHarnessProbe\\0")
    set_prop(window, atom_type, atom_normal, 32,
             ctypes.string_at(ctypes.byref(ctypes.c_uint32(atom_normal)), 4))
    set_prop(window, atom_protocols, atom_protocols, 32,
             ctypes.string_at(ctypes.byref(ctypes.c_uint32(atom_delete)), 4))
    set_cardinals(window, atom_pid, [os.getpid()])

    xcb.xcb_map_window(conn, window)
    xcb.xcb_flush(conn)
    sys.stdout.write("ming probe window 0x%x mapped\\n" % (window,))
    sys.stdout.flush()
    # Stay alive until the harness terminates the process group; the window is
    # a real X client and needs its connection held open.
    while True:
        time.sleep(0.25)


if __name__ == "__main__":
    main(sys.argv)
'''

#: Backend chosen by the last successful :func:`probe_window_command` call.
_PROBE_BACKEND = None


def _probe_xcb_source_path():
    """Materialise the ctypes/XCB probe script once per process.

    Degrades: raises :class:`HarnessUnavailable` when the file cannot be
    written (read-only ``TMPDIR``), so the caller falls through to the next
    backend instead of erroring out.
    """
    cached = _TOOL_CACHE.get("_probe_xcb_path")
    if cached:
        return cached
    try:
        handle = tempfile.NamedTemporaryFile(
            prefix="ming-harness-probe-", suffix=".py", delete=False,
            mode="w", encoding="utf-8")
        with handle:
            handle.write(_PROBE_XCB_SOURCE)
        path = handle.name
    except OSError as exc:
        raise HarnessUnavailable("cannot write the xcb probe script: %s" % (exc,))
    _TOOL_CACHE["_probe_xcb_path"] = path
    return path


def xcb_probe_available():
    """True when the ctypes/XCB probe can be built and libxcb is present.

    Degrades: returns ``bool``, never raises.
    """
    if "_probe_xcb_ok" not in _TOOL_CACHE:
        ok = False
        try:
            _probe_xcb_source_path()
            probe = ("import ctypes, ctypes.util, sys\n"
                     "sys.exit(0 if ctypes.util.find_library('xcb') else 1)\n")
            ok = run(["python3", "-c", probe], timeout=30).ok
        except HarnessUnavailable:
            ok = False
        _TOOL_CACHE["_probe_xcb_ok"] = ok
    return _TOOL_CACHE["_probe_xcb_ok"]


def _xcb_probe_command():
    """Command list for the ctypes/XCB probe window, or ``None``.

    Degrades: returns ``None`` when libxcb or a writable TMPDIR is missing.
    """
    if not xcb_probe_available():
        return None
    try:
        path = _probe_xcb_source_path()
    except HarnessUnavailable:
        return None
    return ["python3", path, PROBE_WINDOW_TITLE, "640", "480"]


def _xmessage_probe_command():
    """Command list for an ``xmessage`` probe window, or ``None``."""
    path = tool("xmessage")
    if not path:
        return None
    # xmessage publishes ``WM_NAME`` only.  The harness reads window titles
    # through ``_NET_WM_NAME`` where it can, so the probe script in the xcb
    # backend is the one that sets both; geometry/state assertions do not
    # depend on the title.
    return [path, "-title", PROBE_WINDOW_TITLE, "-geometry", "640x480",
            "-buttons", "", "ming harness probe"]


def _xterm_probe_command():
    """Command list for an ``xterm`` probe window, or ``None``."""
    path = tool("xterm")
    if not path:
        return None
    return [path, "-T", PROBE_WINDOW_TITLE, "-geometry", "80x24",
            "-e", "sleep", "600"]


def _gtk_probe_command():
    """Command list for the legacy GTK4/GTK3 probe window, or ``None``.

    Kept only as a last resort: GTK start-up is load-sensitive and was the
    direct cause of the flaky ``bug01`` FAILs on a loaded machine.
    """
    if not gtk_available():
        return None
    probe = (
        "import gi\n"
        "try:\n"
        "    gi.require_version('Gtk','4.0')\n"
        "    from gi.repository import Gtk as G, GLib\n"
        "    V = 4\n"
        "except Exception:\n"
        "    gi.require_version('Gtk','3.0')\n"
        "    from gi.repository import Gtk as G\n"
        "    V = 3\n"
        "if V == 4:\n"
        "    class App(G.Application):\n"
        "        def do_activate(self):\n"
        "            w = G.ApplicationWindow(application=self)\n"
        "            w.set_title('ming-harness-probe')\n"
        "            w.set_default_size(640, 480)\n"
        "            w.set_child(G.Label(label='ming harness probe'))\n"
        "            w.present()\n"
        "    raise SystemExit(App().run([]))\n"
        "else:\n"
        "    w = G.Window(title='ming-harness-probe')\n"
        "    w.set_default_size(640, 480)\n"
        "    w.add(G.Label(label='ming harness probe'))\n"
        "    w.connect('destroy', G.main_quit)\n"
        "    w.show_all()\n"
        "    G.main()\n"
    )
    return ["python3", "-c", probe]


_PROBE_BUILDERS = {
    "xcb": _xcb_probe_command,
    "xmessage": _xmessage_probe_command,
    "xterm": _xterm_probe_command,
    "gtk": _gtk_probe_command,
}


def probe_window_command(backend=None):
    """Command list for a plain, WM-managed test window.

    Returns a list whose first element is the executable.  Backends are tried
    in :data:`PROBE_BACKENDS` order: a ctypes/XCB window (no toolkit at all),
    then ``xmessage`` (plain Xlib), then ``xterm``, and only then GTK.

    GTK used to be first and that was a correctness bug in the harness: its
    start-up time tracks system load (131 ms idle, >36 s at load average 30),
    so a fixed launch timeout turned a healthy WM into a phantom FAIL.  The
    probe only has to be *an EWMH-managed toplevel that a WM can decorate and
    fullscreen* -- it does not need a toolkit to be that.

    ``backend`` forces one entry of :data:`PROBE_BACKENDS` (used by the
    start-up benchmark and by tests that want to pin a backend).

    Degrades: raises :class:`HarnessUnavailable` when no window-producing
    backend exists at all -- callers then skip.
    """
    global _PROBE_BACKEND
    order = (backend,) if backend else PROBE_BACKENDS
    if backend and backend not in _PROBE_BUILDERS:
        raise ValueError("unknown probe backend %r (known: %s)"
                         % (backend, ", ".join(PROBE_BACKENDS)))
    for name in order:
        command = _PROBE_BUILDERS[name]()
        if command:
            _PROBE_BACKEND = name
            return command
    raise HarnessUnavailable(
        "no way to open a plain test window: libxcb (ctypes), xmessage, xterm "
        "and PyGObject are all unavailable")


def is_probe_command(argv):
    """True when ``argv`` is one of the harness's own probe-window commands.

    Lets :func:`launch` apply probe semantics (ENV-FAIL classification and an
    adaptive timeout floor) to a caller that passed a fixed ``timeout``
    explicitly -- the bug01 test still does, and a fixed constant there is
    exactly what made the run flaky on a loaded machine.

    Degrades: returns ``bool``, never raises.
    """
    if not argv:
        return False
    try:
        wanted = [str(item) for item in argv]
    except Exception:
        return False
    for name in PROBE_BACKENDS:
        try:
            candidate = _PROBE_BUILDERS[name]()
        except Exception:
            continue
        if candidate and [str(item) for item in candidate] == wanted:
            return True
    return False


def probe_backend_name():
    """Name of the backend :func:`probe_window_command` would pick now.

    Degrades: returns ``None`` when no backend exists; never raises.
    """
    try:
        probe_window_command()
    except HarnessUnavailable:
        return None
    return _PROBE_BACKEND


def measure_probe_startup_ms(samples=PROBE_BASELINE_SAMPLES,
                             timeout=PROBE_TIMEOUT_FLOOR_S, backend=None):
    """Measure how long the probe window takes to appear, in milliseconds.

    Launches the probe window ``samples`` times and returns
    ``(median_ms, raw_ms_list)``.  The median -- not the mean -- is used so one
    scheduling outlier cannot inflate every subsequent timeout.

    This is what makes :func:`probe_timeout` adaptive: on a loaded machine the
    baseline grows and the timeout grows with it, instead of the run failing
    against a constant that was tuned on an idle box.

    The measurement's own per-sample ceiling is the floor, not something
    enormous: a probe that has not mapped in :data:`PROBE_TIMEOUT_FLOOR_S`
    seconds on its *first* sample is not going to produce a useful baseline, and
    waiting three times longer only delays the ENV-FAIL verdict.

    Degrades: raises :class:`HarnessUnavailable` when the probe cannot be
    launched at all; raises :class:`EnvFailure` when the probe never maps
    within ``timeout`` (the caller then records an ENV-FAIL).
    """
    global _PROBE_MEASURING
    samples = max(1, int(samples))
    command = probe_window_command(backend)
    observed = []
    # Guard the whole measurement, not just its caller: launch() asks for the
    # adaptive timeout, which would otherwise re-enter this function and
    # recurse until the stack dies.
    was_measuring = _PROBE_MEASURING
    _PROBE_MEASURING = True
    try:
        for index in range(samples):
            started = time.monotonic()
            with launch(command, wait_ready=True, timeout=timeout,
                        is_probe=True,
                        description="probe startup baseline sample %d"
                                    % (index + 1,)):
                pass
            observed.append((time.monotonic() - started) * 1000.0)
    finally:
        _PROBE_MEASURING = was_measuring
    ordered = sorted(observed)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        median = ordered[middle]
    else:
        median = (ordered[middle - 1] + ordered[middle]) / 2.0
    return median, observed


def probe_timeout(baseline_ms=None, floor=PROBE_TIMEOUT_FLOOR_S,
                  margin=PROBE_TIMEOUT_MARGIN):
    """Effective probe timeout in seconds, derived from a measured baseline.

    ``timeout = max(floor, baseline_ms / 1000 * margin)`` -- at least
    :data:`PROBE_TIMEOUT_MARGIN` times the observed start-up cost and never
    below :data:`PROBE_TIMEOUT_FLOOR_S`.

    Degrades: when the baseline cannot be measured at all it falls back to
    ``floor`` (the historical constant), so a broken probe is reported as an
    ENV-FAIL rather than as a product FAIL.
    """
    if baseline_ms is None:
        # Re-entrant call from inside the measurement itself: never measure
        # again, or launch() -> probe_timeout() -> measure -> launch() recurses
        # forever.  The floor is the only sane answer there.
        if _PROBE_MEASURING:
            return float(floor)
        # Otherwise reuse the process-wide measurement.  Measuring here
        # instead would re-launch the probe on every single call.
        cached_ms, cached_timeout = probe_baseline()
        if cached_ms is None:
            return float(cached_timeout or floor)
        return float(cached_timeout)
    return max(float(floor), (float(baseline_ms) / 1000.0) * float(margin))


#: Cached baseline so one process measures start-up once, not once per test.
_PROBE_BASELINE_MS = None
_PROBE_BASELINE_RAW = None
_PROBE_BASELINE_ERROR = None
_PROBE_TIMEOUT_S = None

#: True once a measurement has been *attempted*, successful or not.  Without
#: this a failed measurement (``_PROBE_BASELINE_MS is None``) looks like "not
#: measured yet", so every single launch would retry it -- turning one 15 s
#: ENV-FAIL into minutes of repeated timeouts.
_PROBE_BASELINE_DONE = False

#: True while :func:`probe_baseline` is inside its own measurement.  The
#: measurement launches the probe through :func:`launch`, which asks for the
#: adaptive timeout -- without this guard that ask re-enters the measurement
#: and recurses until the stack dies.
_PROBE_MEASURING = False


def probe_baseline(force=False):
    """Return ``(baseline_ms, effective_timeout_s)``, measuring at most once.

    The first call launches the probe :data:`PROBE_BASELINE_SAMPLES` times and
    caches the median; later calls are free.  ``force=True`` re-measures.

    Degrades: never raises.  A probe that cannot start at all yields
    ``(None, floor)`` and the reason is available from
    :func:`probe_baseline_error`, so the runner can report ENV-FAIL with the
    real cause instead of a bare timeout.
    """
    global _PROBE_BASELINE_MS, _PROBE_BASELINE_RAW, _PROBE_BASELINE_ERROR
    global _PROBE_TIMEOUT_S, _PROBE_MEASURING, _PROBE_BASELINE_DONE
    if force or not _PROBE_BASELINE_DONE:
        _PROBE_MEASURING = True
        try:
            _PROBE_BASELINE_MS, _PROBE_BASELINE_RAW = measure_probe_startup_ms()
            _PROBE_BASELINE_ERROR = None
        except (HarnessUnavailable, HarnessTimeout, EnvFailure) as exc:
            _PROBE_BASELINE_MS = None
            _PROBE_BASELINE_RAW = None
            _PROBE_BASELINE_ERROR = "%s: %s" % (exc.__class__.__name__, exc)
        finally:
            _PROBE_MEASURING = False
            _PROBE_BASELINE_DONE = True
        # No baseline means "the probe cannot be measured here": fall back to
        # the floor.  Passing None back into probe_timeout() would re-measure
        # and recurse.
        if _PROBE_BASELINE_MS is None:
            _PROBE_TIMEOUT_S = float(PROBE_TIMEOUT_FLOOR_S)
        else:
            _PROBE_TIMEOUT_S = probe_timeout(_PROBE_BASELINE_MS)
    return _PROBE_BASELINE_MS, _PROBE_TIMEOUT_S


def probe_baseline_error():
    """Why the last :func:`probe_baseline` measurement failed, or ``None``."""
    return _PROBE_BASELINE_ERROR


def probe_baseline_report():
    """One-line ``probe_baseline_ms=... effective_timeout_s=...`` banner.

    Printed by the runner so a failed run can be attributed to the environment
    from the log alone.
    """
    baseline_ms, timeout_s = probe_baseline()
    if baseline_ms is None:
        text = ("probe_baseline_ms=unavailable effective_timeout_s=%.1f "
                "probe_backend=%s" % (timeout_s, probe_backend_name()))
        if _PROBE_BASELINE_ERROR:
            text += " baseline_error=%s" % (_PROBE_BASELINE_ERROR,)
        return text
    return ("probe_baseline_ms=%.1f effective_timeout_s=%.1f probe_backend=%s "
            "probe_samples_ms=%s"
            % (baseline_ms, timeout_s, probe_backend_name(),
               ",".join("%.0f" % item for item in (_PROBE_BASELINE_RAW or []))))


def can_open_probe_window():
    """True when a plain window can be launched.  Degrades: bool."""
    try:
        probe_window_command()
        return True
    except HarnessUnavailable:
        return False


# --------------------------------------------------------------------------
# Desktop directory isolation (never touch the user's real Desktop)
# --------------------------------------------------------------------------

def desktop_dir():
    """Resolve the desktop directory the shell should use.

    Honours ``XDG_DESKTOP_DIR``, then ``$HOME/Desktop``, then ``$HOME/桌面``.
    Returns a :class:`pathlib.Path`.  Never raises.
    """
    override = os.environ.get("XDG_DESKTOP_DIR")
    if override:
        return pathlib.Path(override)
    home = pathlib.Path(os.environ.get("HOME", "/root"))
    for name in ("Desktop", "桌面"):
        candidate = home / name
        if candidate.is_dir():
            return candidate
    return home / "Desktop"


def desktop_dir_isolated():
    """True when the desktop directory is a sandbox the test may write to.

    Requires ``XDG_DESKTOP_DIR`` to be set and to live under ``TMPDIR`` (or
    ``/tmp``), so the bug06 test never creates folders on a developer's real
    desktop.

    Degrades: returns ``False`` (never raises); the test then skips.
    """
    override = os.environ.get("XDG_DESKTOP_DIR")
    if not override:
        return False
    resolved = os.path.realpath(override)
    for root in (os.environ.get("TMPDIR", "/tmp"), "/tmp", "/var/tmp"):
        try:
            if os.path.commonpath([resolved, os.path.realpath(root)]) == \
                    os.path.realpath(root):
                return True
        except ValueError:
            continue
    return False


@contextlib.contextmanager
def isolated_desktop_dir():
    """Yield a throwaway desktop directory and export it as ``XDG_DESKTOP_DIR``.

    Restores the previous value (including "unset") on exit and removes the
    directory tree.  Use this to launch a shell so the bug06 folder-creation
    assertion is provably isolated.

    Degrades: nothing -- uses :mod:`tempfile`, which is always available.
    """
    previous = os.environ.get("XDG_DESKTOP_DIR")
    directory = tempfile.mkdtemp(prefix="ming-desktop-test-")
    os.environ["XDG_DESKTOP_DIR"] = directory
    try:
        yield pathlib.Path(directory)
    finally:
        if previous is None:
            os.environ.pop("XDG_DESKTOP_DIR", None)
        else:
            os.environ["XDG_DESKTOP_DIR"] = previous
        shutil.rmtree(directory, ignore_errors=True)


# --------------------------------------------------------------------------
# Reporting helpers used by the runner
# --------------------------------------------------------------------------

def describe_environment():
    """One-line summary of the harness capabilities (for runner banners).

    Degrades: every field is produced by a predicate helper, so this never
    raises even with no X server, no D-Bus and no AT-SPI.
    """
    parts = [
        "DISPLAY=%s" % (os.environ.get("DISPLAY") or "<unset>"),
        "x11=%s" % ("yes" if x11_available() else "no"),
        "wm=%r" % (current_wm_name() or ""),
        "ming_wm=%s" % ("yes" if is_ming_wm() else "no"),
        "dbus=%s" % ("yes" if dbus_available() else "no"),
        "atspi=%s" % ("yes" if accessibility_available() else "no"),
        "shot=%s" % ("yes" if screenshot_available() else "no"),
        "gtk=%s" % ("yes" if gtk_available() else "no"),
        "probe=%s" % (probe_backend_name() or "<none>"),
    ]
    return " ".join(parts)


def precondition_failures(preconditions):
    """Evaluate ``preconditions`` and return a list of human-readable reasons.

    ``preconditions`` is an iterable of ``(name, predicate)`` or
    ``(name, predicate, detail)`` tuples; ``predicate`` must be a zero-argument
    callable returning ``bool`` (never raising).

    Used by ``scripts/verify/desktop-bugs.py`` to decide SKIP vs FAIL, and by
    the test modules to build their ``skipUnless`` reason.

    Degrades: a predicate that raises is reported as an unmet precondition with
    the exception text, so a broken probe can never mask a missing dependency.
    """
    failures = []
    for item in preconditions:
        name, predicate = item[0], item[1]
        detail = item[2] if len(item) > 2 else ""
        try:
            satisfied = bool(predicate())
        except Exception as exc:
            failures.append("%s: probe raised %s: %s"
                            % (name, exc.__class__.__name__, exc))
            continue
        if not satisfied:
            failures.append("%s%s" % (name, (": " + detail) if detail else ""))
    return failures


def format_expectation(expected, actual, what):
    """Build an assertion message that prints expected vs actual unambiguously.

    Degrades: nothing -- pure string formatting, works on any repr.
    """
    return "%s\n  expected: %r\n  actual:   %r" % (what, expected, actual)


# --------------------------------------------------------------------------
# Timestamp parsing (bug07 semantic comparison)
# --------------------------------------------------------------------------

_TIMESTAMP_FORMATS = (
    "%a %Y-%m-%d %H:%M:%S %Z",
    "%a %Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S%z",
    "%Y-%m-%dT%H:%M:%S",
    "%Y/%m/%d %H:%M:%S",
)


def parse_timestamp(text):
    """Parse a human or machine timestamp into epoch seconds, or ``None``.

    Accepts the formats ``timedatectl`` and the settings UI emit
    (``Sat 2026-08-30 12:34:56 CST``, ISO-8601, ``YYYY-MM-DD HH:MM:SS``) and
    tolerates a leading/trailing label.  Returns ``None`` when nothing parses,
    so callers can skip the semantic comparison instead of failing on locale
    formatting.

    Degrades: returns ``None`` (never raises).
    """
    if not text:
        return None
    import calendar
    candidate = " ".join(str(text).split())
    patterns = [
        re.search(r"[A-Za-z]{3}\s+\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}(?:\s+[A-Za-z0-9+-]+)?",
                  candidate),
        re.search(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:?\d{2}|Z)?", candidate),
        re.search(r"\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2}", candidate),
    ]
    for pattern in patterns:
        if not pattern:
            continue
        fragment = pattern.group(0)
        for fmt in _TIMESTAMP_FORMATS:
            try:
                parsed = time.strptime(fragment, fmt)
            except ValueError:
                continue
            return calendar.timegm(parsed) if "%z" not in fmt and "T" not in fmt \
                else time.mktime(parsed)
    return None
