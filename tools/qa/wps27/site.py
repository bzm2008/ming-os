"""One non-root desktop session. No WebDriver, extension, script or installer."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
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


class Stop(Exception):
    pass


def require(value, reason):
    if not value:
        raise Stop(reason)


class LocalPage(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path == "/":
            content = (b"<title>Offline fixture</title>"
                       b'<a href="/sample.deb" download>Download fixture</a>')
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
        elif self.path == "/sample.deb":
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
    with (gate.server() if online else HTTPServer(("127.0.0.1", 0), LocalPage)) as srv:
        srv.handle_error = lambda *_: None
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            yield wps.SITE if online else "http://127.0.0.1:%d/" % srv.server_port
        finally:
            srv.shutdown()
            thread.join(2)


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
            browser = wps._start(root, downloads)
            try:
                path, stamp = wps._receive(browser, downloads, fd, cancel, None, time.monotonic()+70)
                require(path == downloads / "sample.deb" and path.read_bytes() == SAMPLE
                        and wps._inspect(path) == stamp, "fixture_mismatch")
            finally:
                wps._close(browser)
        finally:
            os.close(fd)
    require(not root.exists(), "cleanup_failed")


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
        deb = {row.group for row, label in zip(controls, labels)
               if label == "64位deb格式" and row.group}
        version = {row.group for row, label in zip(controls, labels)
                   if re.fullmatch("版本" + re.escape(VERSION) + r"(?:20\d\d\.\d\d?\.\d\d?)?", label) and row.group}
        rpm = {row.group for row, label in zip(controls, labels) if "rpm" in label}
        valid = (deb & version) - rpm
        matches = [row for row, label in zip(controls, labels)
                   if row.kind == "link" and label == "forx64" and row.group in valid]
    else:
        if stage == "banner" and VERSION not in labels:
            return None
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


def observe(site, stage):
    for _ in range(100):
        if not GLib.MainContext.default().pending():
            break
        GLib.MainContext.default().iteration(False)
    desktop = Atspi.get_desktop(0)
    queue = deque()
    role = Atspi.Role
    for i in range(min(desktop.get_child_count(), 16)):
        app = desktop.get_child_at_index(i)
        if app and Path("/proc/%d/exe" % app.get_process_id()).resolve() == BROWSER.resolve():
            REPORT["browser_found"] = True
            queue.append((app, False, 0))
    controls = []
    docs = []
    for index in range(1, 1501):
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
            if not visible:
                continue
            REPORT["document_found"] = True
            url = document_url(node)
            if not url or url.startswith("about:"):
                continue
            require(page_allowed(url, site), "unexpected_site")
            REPORT["page_checked"] = True
            docs.append(node)
            inside = True
        if inside and kind == role.LIST_ITEM:
            group = index
        if inside and visible and kind in (role.CHECK_BOX, role.ENTRY):
            raise Stop("consent_or_prompt")
        if inside and visible and kind != role.DOCUMENT_WEB:
            label = node.get_name() or ""
            if not label and kind in (role.TEXT, role.PARAGRAPH, role.HEADING, role.STATIC):
                text = node.get_text_iface()
                if text:
                    label = text.get_text(0, min(160, text.get_character_count()))
            if label:
                link = kind == role.LINK and states.contains(Atspi.StateType.ENABLED)
                bounds = ()
                if link:
                    box = node.get_component_iface().get_extents(Atspi.CoordType.SCREEN)
                    bounds = (box.x, box.y, box.width, box.height)
                controls.append(Control("link" if link else "text", label, group, bounds, node))
        count = node.get_child_count()
        require(count <= 160, "tree_limit")
        queue.extend((node.get_child_at_index(i), inside, group) for i in range(count))
    require(not queue, "tree_limit")
    require(len(docs) <= 1, "unexpected_site")
    if not docs:
        return None
    target = choose(controls, stage)
    if not target:
        return None
    REPORT["control_found"] = True
    x, y, width, height = target.rect
    require(width >= 8 and height >= 8 and 0 <= x <= 1680-width and 0 <= y <= 1050-height,
            "control_not_visible")
    point = (x + width//2, y + height//2)
    # Do not click through another page element, pop-up or consent overlay.
    hit = docs[0]
    for _ in range(24):
        parent = hit
        for _ in range(5):
            if parent == target.node:
                return point
            if not parent or parent == docs[0]:
                break
            parent = parent.get_parent()
        component = hit.get_component_iface() if hit else None
        if not component:
            break
        child = component.get_accessible_at_point(*point, Atspi.CoordType.SCREEN)
        if not child or child == hit:
            break
        hit = child
    return None


def click(site, stage, task):
    from Xlib import X, display
    from Xlib.ext import xtest
    REPORT.update(stage=stage, control_found=False)
    until = time.monotonic() + (38 if stage != "deb" else 17)
    display_conn = display.Display()
    try:
        while time.monotonic() < until:
            if task.done():
                task.result()
                raise Stop("unsolicited_download")
            try:
                point = observe(site, stage)
                if point:
                    require(sandbox_seen(), "sandbox_not_observed")
                    REPORT["sandbox_observed"] = True
                    xtest.fake_input(display_conn, X.MotionNotify, x=point[0], y=point[1])
                    display_conn.sync()
                    time.sleep(.3)
                    if observe(site, stage) == point and not task.done():
                        xtest.fake_input(display_conn, X.ButtonPress, detail=1)
                        xtest.fake_input(display_conn, X.ButtonRelease, detail=1)
                        display_conn.sync()
                        return
            except GLib.Error:
                pass
            time.sleep(.35)
        raise Stop("control_not_found")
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
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    bus.call_sync("org.a11y.Bus", "/org/a11y/bus", "org.freedesktop.DBus.Properties",
                  "Set", GLib.Variant("(ssv)", ("org.a11y.Status", "IsEnabled",
                                                GLib.Variant("b", True))),
                  None, Gio.DBusCallFlags.NONE, 3000, None)
    Atspi.init()
    Atspi.set_timeout(800, 1500)
    Atspi.get_desktop(0)
    cancel = threading.Event()
    with endpoint(online) as site, ThreadPoolExecutor(max_workers=1) as pool:
        task = (pool.submit(wps.download, cancel=cancel, timeout=365) if online
                else pool.submit(offline, site, cancel))
        try:
            click(site, "banner" if online else "fixture", task)
            REPORT.update(website=online, download_clicked=True)
            if online:
                click(site, "deb", task)
                REPORT["deb_clicked"] = True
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
            cancel.set()
            if online and not REPORT["passed"]:
                try:
                    task.result().cleanup()
                except Exception:
                    pass


if __name__ == "__main__":
    try:
        require(sys.argv[1:] in (["offline"], ["official"]), "mode")
        session(sys.argv[1] == "official")
    except Stop as error:
        REPORT["reason"] = str(error)
    except wps.HandoffError as error:
        REPORT["reason"] = error.code
    except Exception:
        REPORT["reason"] = "session_error"
    print("WPS27 " + json.dumps(REPORT, sort_keys=True), flush=True)
    sys.exit(0 if REPORT["passed"] else 1)
