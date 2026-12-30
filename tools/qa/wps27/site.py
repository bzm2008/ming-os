"""One non-root desktop session. No WebDriver, extension, script or installer."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate
import ming_wps_handoff as wps


SAMPLE = b"synthetic download location check only\n"
VERSION = "12.1.2.30327"
BROWSER = Path("/usr/bin/firefox-esr")
REPORT = dict(stage="environment", passed=False, sandbox_observed=False,
              browser_found=False, document_found=False, page_checked=False,
              control_found=False, website=False, download_clicked=False, deb_clicked=False,
              private_save=False, verified=False, cleaned=False,
              installed=False, launched=False, publisher_signature_verified=False)


_milestones = set()
_marker_lock = threading.Lock()


def mark(token):
    # Flush each event once before potentially blocking native calls/cleanup.
    with _marker_lock:
        if token not in _milestones:
            _milestones.add(token)
            print("WPS27@" + token, flush=True)


class Stop(Exception):
    pass


def require(value, reason):
    if not value:
        raise Stop(reason)


class LocalPage(BaseHTTPRequestHandler):
    # Firefox can preconnect without sending a request. Such a socket must
    # neither monopolize the HTTP server nor prevent shutdown.
    timeout = 4

    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path == "/":
            mark("fixture_page")
            content = (b"<title>Offline fixture</title>"
                       b'<style>body{display:grid;place-items:center;min-height:75vh}'
                       b'a{display:block;font:20px sans-serif;padding:18px}</style>'
                       b'<main><section><h2>Local sample</h2><ul><li><p>Offline only</p>'
                       b'<a href="/sample.deb" download>Download fixture</a>'
                       b'</li></ul></section></main>')
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
        elif self.path == "/sample.deb":
            mark("fixture_file")
            content = SAMPLE
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", 'attachment; filename="sample.deb"')
        else:
            self.send_error(404)
            return
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


@contextmanager
def endpoint(online):
    with (gate.server() if online else ThreadingHTTPServer(("127.0.0.1", 0), LocalPage)) as srv:
        srv.daemon_threads = True
        srv.handle_error = lambda *_: None
        thread = threading.Thread(target=srv.serve_forever, args=(.1,), daemon=True)
        thread.start()
        try:
            yield wps.SITE if online else "http://127.0.0.1:%d/" % srv.server_port
        finally:
            mark("stopping_endpoint")
            srv.shutdown()
            thread.join(2)
            mark("endpoint_stopped")


def offline(url, cancel):
    # A different, networkless container. Check the actual ESR save location,
    # never change the production digest or treat these bytes as a package.
    wps.SITE, wps.SIZE = url, len(SAMPLE)
    with tempfile.TemporaryDirectory(dir=Path.home()) as folder:
        root = Path(folder)
        downloads = root / "Downloads"
        downloads.mkdir(mode=0o700)
        fd = os.open(downloads, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            mark("starting_esr")
            browser = wps._start(root, downloads)
            try:
                mark("esr_started")
                for directory in (root, downloads, root / "profile"):
                    info = directory.lstat()
                    require(directory.is_dir() and not directory.is_symlink()
                            and info.st_uid == os.getuid() and info.st_mode & 0o777 == 0o700
                            and os.access(directory, os.W_OK | os.X_OK), "profile_permissions")
                mark("profile_private")
                path, stamp = wps._receive(browser, downloads, fd, cancel, None, time.monotonic()+70)
                mark("fixture_received")
                require(path == downloads / "sample.deb" and path.read_bytes() == SAMPLE
                        and wps._inspect(path) == stamp, "fixture_mismatch")
            finally:
                mark("closing_esr")
                wps._close(browser)
                mark("esr_closed")
        finally:
            os.close(fd)
    require(not root.exists(), "cleanup_failed")
    mark("profile_removed")


@dataclass
class Control:
    kind: str
    label: str
    group: int
    rect: tuple
    node: object = None


def choose(controls, stage):
    # The two package links have identical accessible labels. Never choose by
    # order; require the reviewed version and DEB heading in the same list item.
    labels = [re.sub(r"\s+", "", row.label).casefold() for row in controls]
    if any(row.kind == "prompt" for row in controls) or any(
            re.search(r"同意|协议|隐私|接受条款|consent|accept|agree", text) for text in labels):
        raise Stop("consent_or_prompt")
    if stage == "deb":
        if "立即下载" in labels:
            mark("banner_still_visible")
        if "64位deb格式" in labels:
            mark("deb_heading")
        if "forx64" in labels:
            mark("package_label")
        deb = {row.group for row, label in zip(controls, labels)
               if label == "64位deb格式" and row.group}
        version = {row.group for row, label in zip(controls, labels)
                   if re.fullmatch("版本" + re.escape(VERSION) + r"(?:20\d\d\.\d\d?\.\d\d?)?", label) and row.group}
        rpm = {row.group for row, label in zip(controls, labels) if "rpm" in label}
        valid = (deb & version) - rpm
        if valid:
            mark("deb_version_row")
        matches = [row for row, label in zip(controls, labels)
                   if row.kind == "link" and label == "forx64" and row.group in valid]
    else:
        if stage == "banner":
            if "立即下载" in labels:
                mark("banner_label")
            if VERSION not in labels:
                return None
            mark("banner_version")
        exact = "立即下载" if stage == "banner" else "downloadfixture"
        matches = [row for row, label in zip(controls, labels)
                   if row.kind == "link" and label == exact]
    require(len(matches) <= 1, "ambiguous_control")
    return matches[0] if matches else None


def page_allowed(url, site):
    if re.fullmatch(r"http://127[.]0[.]0[.]1:[0-9]+/", site):
        return url == site
    if site != "https://linux.wps.cn/":
        return False
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and (parsed.netloc, parsed.path.rstrip("/")) in {
        ("linux.wps.cn", ""), ("www.wps.cn", "/product/wpslinux")})


def sandbox_seen():
    # Docker seccomp alone is insufficient: require an additional content
    # process filter attached by Firefox. Never capture process arguments.
    def fields(path):
        return dict(line.split(":", 1) for line in path.read_text().splitlines() if ":" in line)
    inherited = int(fields(Path("/proc/self/status"))["Seccomp_filters"])
    for path in Path("/proc").glob("[0-9]*/status"):
        try:
            item = fields(path)
            if (item["Name"].strip().startswith(("Web Content", "Isolated Web", "WebCOOP"))
                    and item["Seccomp"].strip() == "2"
                    and int(item["Seccomp_filters"]) > inherited):
                return True
        except (OSError, KeyError, ValueError):
            continue
    return False


def document_url(node):
    doc = node.get_document_iface()
    for method in ("get_document_attribute_value", "get_attribute_value"):
        if hasattr(doc, method):
            value = getattr(doc, method)("DocURL")
            if value:
                return value
    return ""


def active_client(connection):
    from Xlib import X, Xatom
    root = connection.screen().root
    prop = root.get_full_property(connection.intern_atom("_NET_ACTIVE_WINDOW"), Xatom.WINDOW)
    if not prop or len(prop.value) != 1 or not prop.value[0]:
        return None
    window = connection.create_resource_object("window", int(prop.value[0]))
    owner = window.get_full_property(connection.intern_atom("_NET_WM_PID"), Xatom.CARDINAL)
    if not owner or len(owner.value) != 1 or window.get_attributes().map_state != X.IsViewable:
        return None
    pid = int(owner.value[0])
    if Path("/proc/%d/exe" % pid).resolve() != BROWSER.resolve():
        return None
    origin = root.translate_coords(window, 0, 0)
    size = window.get_geometry()
    return (pid, window.id, (origin.x, origin.y, size.width, size.height))


def visible_point(box, client, screen, relative):
    """Never clamp or guess: the complete control must be on screen and in the client."""
    x, y, width, height = box
    left, top, cw, ch = client
    if relative:
        x, y = x + left, y + top
    if (width >= 8 and height >= 8 and max(0, left) <= x and max(0, top) <= y
            and x + width <= min(screen[0], left + cw)
            and y + height <= min(screen[1], top + ch)):
        return x + width//2, y + height//2
    return None


def pointer_owned(connection, window_id, point):
    # Even a correctly bound DOM link must not be obscured by another
    # top-level popup at the time of the actual X11 button press.
    current = connection.screen().root
    for _ in range(12):
        pointer = current.query_pointer()
        if (pointer.root_x, pointer.root_y) != point:
            return False
        if current.id == window_id:
            return True
        current = pointer.child
        if not getattr(current, "id", 0):
            return False
    return False


def native_label(node, kind, role):
    """Read visible names, or short non-editable text on Firefox text roles."""
    mark("reading_name")
    name = node.get_name()
    if name:
        return name
    # Anonymous sections/containers are common on the publisher page.
    # Role names differ across AT-SPI typelibs, notably STATIC/STATIC_TEXT.
    mark("anonymous_node")
    if not any(kind == getattr(role, field, None) for field in (
            "TEXT", "PARAGRAPH", "HEADING", "STATIC", "STATIC_TEXT")):
        return ""
    mark("reading_text")
    iface = node.get_text_iface()
    if iface is None:
        return ""
    mark("label_iface")
    count = iface.get_character_count()
    if not count or count < 0:
        return ""
    # Accessible.get_text() and Text.get_text(start, end) share the same
    # Python name. Use the interface explicitly, as in citation27/proof.py.
    mark("label_range")
    value = Atspi.Text.get_text(iface, 0, min(160, count))
    mark("label_read")
    return value or ""


def observe(site, stage, connection):
    for _ in range(100):
        if not GLib.MainContext.default().pending():
            break
        GLib.MainContext.default().iteration(False)
    client = active_client(connection)
    if client is None:
        mark("client_wait")
        return None
    mark("client_active")
    mark("desktop_lookup")
    desktop = Atspi.get_desktop(0)
    queue = deque()
    role = Atspi.Role
    for i in range(min(desktop.get_child_count(), 16)):
        app = desktop.get_child_at_index(i)
        if app:
            mark("native_app")
        if app and app.get_process_id() == client[0]:
            mark("browser_found")
            REPORT["browser_found"] = True
            queue.append((app, False, 0))
    controls = []
    docs = []
    budget = time.monotonic() + 6
    for index in range(1, 1501):
        require(time.monotonic() < budget, "tree_timeout")
        if not queue:
            break
        node, inside, group = queue.popleft()
        if not node:
            continue
        kind = node.get_role()
        states = node.get_state_set()
        visible = states.contains(Atspi.StateType.SHOWING)
        if visible and kind in (role.DIALOG, role.PASSWORD_TEXT):
            raise Stop("consent_or_prompt")
        if kind == role.DOCUMENT_WEB:
            mark("web_document")
            if not visible:
                continue
            mark("document_found")
            REPORT["document_found"] = True
            url = document_url(node)
            if not url or url.startswith("about:"):
                mark("document_no_url" if not url else "internal_page")
                continue
            require(page_allowed(url, site), "unexpected_site")
            mark("page_checked")
            REPORT["page_checked"] = True
            docs.append(node)
            inside = True
        if inside and kind == role.LIST_ITEM:
            group = index
        if inside and visible and kind in (role.CHECK_BOX, role.ENTRY):
            raise Stop("consent_or_prompt")
        if inside and visible and kind != role.DOCUMENT_WEB:
            require(not states.contains(Atspi.StateType.EDITABLE), "consent_or_prompt")
            label = native_label(node, kind, role)
            if label:
                link = kind == role.LINK and states.contains(Atspi.StateType.ENABLED)
                if link:
                    mark("enabled_link")
                controls.append(Control("link" if link else "text", label, group, (), node))
        count = node.get_child_count()
        require(count <= 160, "tree_limit")
        queue.extend((node.get_child_at_index(i), inside, group) for i in range(count))
    require(not queue, "tree_limit")
    require(len(docs) <= 1, "unexpected_site")
    if not docs:
        return None
    mark("document_tree_ready")
    target = choose(controls, stage)
    if not target:
        return None
    # An accessible banner can precede initialization of the publisher's
    # dialog. Wait for the browser's load signal, never send a second click.
    if stage == "banner" and docs[0].get_state_set().contains(Atspi.StateType.BUSY):
        mark("document_busy")
        return None
    mark("control_found")
    REPORT["control_found"] = True
    screen = connection.screen()
    dimensions = screen.width_in_pixels, screen.height_in_pixels
    # Gecko may expose the accessible name before the first layout pass.
    # Retry invalid geometry within the same deadline. Use only coordinates
    # that pass a hit test in the space in which they were reported.
    for coord, relative in ((Atspi.CoordType.SCREEN, False), (Atspi.CoordType.WINDOW, True)):
        try:
            box = target.node.get_component_iface().get_extents(coord)
            point = visible_point((box.x, box.y, box.width, box.height),
                                  client[2], dimensions, relative)
            if not point:
                mark("geometry_empty" if min(box.width, box.height) < 8 else "geometry_outside")
                continue
            local = (box.x + box.width//2, box.y + box.height//2)
            if hit_link(docs[0], target.node, local, coord):
                mark("window_coords" if relative else "screen_coords")
                return client, point
            mark("hit_wait")
        except GLib.Error:
            mark("geometry_retry")
    return None


def hit_link(document, target, point, coord):
    # Do not click through another page element, pop-up or consent overlay.
    hit = document
    for _ in range(24):
        parent = hit
        for _ in range(5):
            if parent == target:
                return True
            if not parent or parent == document:
                break
            parent = parent.get_parent()
        component = hit.get_component_iface() if hit else None
        if not component:
            break
        child = component.get_accessible_at_point(*point, coord)
        if not child or child == hit:
            break
        hit = child
    return None


def click(site, stage, task):
    from Xlib import X, display, error
    from Xlib.ext import xtest
    REPORT.update(stage=stage, control_found=False)
    until = time.monotonic() + (38 if stage != "deb" else 17)
    mark(stage)
    display_conn = display.Display()
    mark("display_connected")
    try:
        while time.monotonic() < until:
            if task.done():
                task.result()
                raise Stop("unsolicited_download")
            try:
                match = observe(site, stage, display_conn)
                if match:
                    client, point = match
                    mark("hit_test")
                    require(sandbox_seen(), "sandbox_not_observed")
                    mark("sandbox_observed")
                    REPORT["sandbox_observed"] = True
                    xtest.fake_input(display_conn, X.MotionNotify, x=point[0], y=point[1])
                    display_conn.sync()
                    time.sleep(1.25 if stage == "banner" else .3)
                    if (observe(site, stage, display_conn) == match and not task.done()
                            and active_client(display_conn) == client
                            and pointer_owned(display_conn, client[1], point)):
                        mark("target_stable")
                        xtest.fake_input(display_conn, X.ButtonPress, detail=1)
                        xtest.fake_input(display_conn, X.ButtonRelease, detail=1)
                        display_conn.sync()
                        return
            except (GLib.Error, error.BadWindow, error.BadDrawable):
                mark("native_retry")
            time.sleep(.35)
        raise Stop("control_not_visible" if REPORT["control_found"] else "control_not_found")
    finally:
        display_conn.close()


def session(online):
    global GLib, Atspi
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi, GLib, Gio
    require(os.getuid() == os.geteuid() == 1000 and Path.home() == Path("/home/qa")
            and Path("/.dockerenv").exists()
            and not any(k.startswith("MOZ_DISABLE_") for k in os.environ)
            and {p.name for p in Path("/sys/class/net").iterdir()} == {"lo"}
            and Path("/gate/edge").is_socket() == online, "isolation")
    mark("isolated")
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    mark("bus_connected")
    bus.call_sync("org.a11y.Bus", "/org/a11y/bus", "org.freedesktop.DBus.Properties",
                  "Set", GLib.Variant("(ssv)", ("org.a11y.Status", "IsEnabled",
                                                GLib.Variant("b", True))),
                  None, Gio.DBusCallFlags.NONE, 3000, None)
    mark("a11y_enabled")
    Atspi.init()
    Atspi.set_timeout(800, 1500)
    Atspi.get_desktop(0)
    mark("atspi_ready")
    cancel = threading.Event()
    with endpoint(online) as site, ThreadPoolExecutor(max_workers=1) as pool:
        task = (pool.submit(wps.download, cancel=cancel, timeout=365) if online
                else pool.submit(offline, site, cancel))
        try:
            click(site, "banner" if online else "fixture", task)
            mark("download_clicked")
            REPORT.update(website=online, download_clicked=True)
            if online:
                click(site, "deb", task)
                mark("deb_clicked")
                REPORT["deb_clicked"] = True
            mark("receiving")
            REPORT["stage"] = "receiving"
            result = task.result()
            if online:
                try:
                    require(isinstance(result, wps.VerifiedDeb) and result.check()
                            and result.path.stat().st_size == wps.SIZE, "handoff_mismatch")
                    REPORT.update(verified=True, sha256=wps.SHA256, package=wps.PACKAGE,
                                  version=wps.VERSION, architecture=wps.ARCH, bytes=wps.SIZE)
                finally:
                    result.cleanup()
                require(not result.path.exists(), "cleanup_failed")
            REPORT["private_save"] = True
            require(not any((Path.home()/".cache").glob("ming-wps-*")), "cleanup_failed")
            REPORT.update(cleaned=True, passed=True, stage="complete")
        finally:
            mark("settling")
            cancel.set()
            if online and not REPORT["passed"]:
                try:
                    task.result().cleanup()
                except Exception:
                    pass


def classify_error(exc):
    # Never stringify the exception, a traceback, page text or request data.
    family = next((tag for cls, tag in (
        (AttributeError, "missing_attribute"), (TypeError, "type_error"),
        (UnicodeError, "text_error"), (ValueError, "value_error"),
        (OSError, "system_error"), (RuntimeError, "native_error"),
        (LookupError, "lookup_error")) if isinstance(exc, cls)), "other_error")
    mark(family)
    locations = {fn.__code__: tag for fn, tag in (
        (session, "in_session"), (click, "in_click"), (observe, "in_tree"),
        (document_url, "in_document"), (native_label, "in_label"),
        (choose, "in_selection"), (active_client, "in_client"),
        (hit_link, "in_hit_test"), (sandbox_seen, "in_sandbox_check"),
        (pointer_owned, "in_pointer_check"), (wps.download, "in_download"))}
    where = "in_session"
    frame = exc.__traceback__
    while frame:
        where = locations.get(frame.tb_frame.f_code, where)
        frame = frame.tb_next
    mark(where)


if __name__ == "__main__":
    mark("python_ready")
    try:
        require(sys.argv[1:] in (["offline"], ["official"]), "mode")
        session(sys.argv[1] == "official")
    except Stop as error:
        REPORT["reason"] = str(error)
    except wps.HandoffError as error:
        REPORT["reason"] = error.code
    except Exception as error:
        classify_error(error)
        REPORT["reason"] = "session_error"
    print("WPS27 " + json.dumps(REPORT, sort_keys=True), flush=True)
    sys.exit(0 if REPORT["passed"] else 1)
