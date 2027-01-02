"""Ordinary offline X11 guest. No injected scripts, application IPC commands or policy overrides."""
from collections import deque
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import select
import threading
import sqlite3
import subprocess
import sys
import time
import traceback
import zipfile

ROOT = Path('/usr/local/lib/ming-qa-workspace')
if not (__debug__ and sys.flags.isolated and Path(__file__) == ROOT/'workflow.py'
        and ROOT.resolve() == ROOT and ROOT.stat().st_uid == 0 and not ROOT.stat().st_mode & 0o022):
    raise SystemExit(1)
sys.path.insert(0, str(ROOT))
import workspace_guest
import base
from base import HOME, OUT, REPORT, ELECTRON, QUIET, wait, output, phase
from fixture import QUOTE, URL, SOURCE, TITLE, SEED, fixture
from proof import (writer_popup_rect, writer_format_pair, observed_start, EDIT, EVENTS, FAILURES, PINNED, accessible_text, check, citation_command,
                   approval_target, digest, document, locate, painted, permitted_title, runtime_title, session_home, word_format_button, writer_save_icon, reopen_work)

SENTINEL = '/usr/local/lib/ming-os/ming-sentinel'
AUDIT = HOME/'.config/ming/sentinel.db'
DEST = OUT/'Cedar.docx'
ROLE = 'os.ming.Sentinel1'
DESKTOP = HOME/'.local/state/ming-agent/desktop'
PAPYRUS = HOME/'.local/share/ming-papyrus'
USERDATA = (HOME/'.config/Ming Tea', HOME/'.config/ming-agent-chat')


def mark(event):
    check(event in EVENTS)
    events = REPORT.setdefault('events', [])
    if event not in events:
        events.append(event)


def x(*args):
    return output('xdotool', *map(str, args))


def windows(name):
    try:
        return x('search', '--onlyvisible', '--name', name).splitlines()
    except subprocess.CalledProcessError:
        return []


def pid_of(wid):
    pid = int(x('getwindowpid', wid))
    check(pid > 1 and Path('/proc', str(pid)).stat().st_uid == os.getuid())
    return pid


def active(pair):
    wid, pid = pair
    check(x('getactivewindow') == wid and pid_of(wid) == pid)


def foreground(wid, pid):
    check(pid_of(wid) == pid)
    if x('getactivewindow') != wid:
        x('windowactivate', '--sync', wid)
    active((wid, pid))
    return wid, pid


def key(pair, *actions):
    for action in actions:
        active(pair)
        x('key', '--clearmodifiers', action)
        time.sleep(.22)


def snapshot(pair, name=None):
    from PIL import Image
    active(pair)
    display = Gdk.Display.get_default() or Gdk.Display.open(os.environ['DISPLAY'])
    handle = GdkX11.X11Window.foreign_new_for_display(display, int(pair[0]))
    w, h = handle.get_width(), handle.get_height()
    check(300 <= w <= 1280 and 180 <= h <= 1000)
    raw = Gdk.pixbuf_get_from_window(handle, 0, 0, w, h)
    active(pair)
    check(raw is not None)
    image = Image.frombytes('RGBA' if raw.get_has_alpha() else 'RGB', (w,h),
                            raw.get_pixels(), 'raw', 'RGBA' if raw.get_has_alpha() else 'RGB',
                            raw.get_rowstride()).convert('RGB')
    if name:
        path = OUT/(name+'.png')
        image.save(path)
        REPORT[name] = digest(path.read_bytes())
        phase(REPORT['phase'])
    return image


def ocr(pair, marker):
    import io
    image = snapshot(pair)
    stream = io.BytesIO()
    image.save(stream, format='PNG')
    raw = subprocess.run(['tesseract','stdin','stdout','-l','eng','--psm','11'],
                         input=stream.getvalue(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         timeout=12, check=True).stdout.decode()
    return marker in re.sub('[^A-Z]', '', raw.upper())


def pump():
    for _ in range(100):
        if not GLib.MainContext.default().pending():
            break
        GLib.MainContext.default().iteration(False)


def items(pid):
    # Match the real application *before* traversing any descendants.
    pump()
    desktop = Atspi.get_desktop(0)
    queue = deque()
    for i in range(min(80, desktop.get_child_count())):
        try:
            app = desktop.get_child_at_index(i)
            if app and app.get_process_id() == pid:
                queue.append(app)
        except GLib.Error:
            continue
    for _ in range(1300):
        if not queue:
            return
        item = queue.popleft()
        if not item:
            continue
        try:
            role = item.get_role()
            if role == Atspi.Role.PASSWORD_TEXT:
                continue
            # Name-based discovery never requests the contents of an input field.
            yield item, item.get_name() or '', role
            queue.extend(item.get_child_at_index(i) for i in range(min(100,item.get_child_count())))
        except GLib.Error:
            continue


def button(pid, labels):
    roles = (Atspi.Role.PUSH_BUTTON, Atspi.Role.TOGGLE_BUTTON, Atspi.Role.MENU_ITEM,
             getattr(Atspi.Role, 'PUSH_BUTTON_MENU', None))
    for item, name, role in items(pid):
        if role in roles and name.strip().rstrip('…') in labels:
            if any(item.get_state_set().contains(state) for state in (Atspi.StateType.ENABLED, Atspi.StateType.SENSITIVE)):
                return item


def bounds(pair):
    active(pair)
    rows = dict(line.split('=',1) for line in x('getwindowgeometry','--shell',pair[0]).splitlines())
    return tuple(int(rows[key]) for key in ('X','Y','WIDTH','HEIGHT'))


def press(pair, node, kind, *, before=None):
    check(kind not in ('create','write'))
    # Some Gecko controls expose an Action object but return false on
    # do_action(0). Use AT-SPI only to locate and observe a control. Actual
    # activation always goes through the normal X11 pointer / keyboard path.
    label = node.get_name()
    role = node.get_role()
    sidebar = kind in ('preview','transfer')
    def record(action):
        mark(kind+'_'+action)
    def owned():
        try:
            active(pair)
        except (RuntimeError, subprocess.CalledProcessError):
            record('lost_focus')
            raise
        pump()
        if node.get_name() != label or node.get_role() != role:
            record('changed')
            raise RuntimeError('control changed')

    def position():
        owned()
        component = node.get_component_iface()
        if component is None:
            return 'no_geometry'
        rect = component.get_extents(Atspi.CoordType.SCREEN)
        state = node.get_state_set()
        check(state.contains(Atspi.StateType.ENABLED) or state.contains(Atspi.StateType.SENSITIVE))
        return locate(kind, bounds(pair), (rect.x,rect.y,rect.width,rect.height),
                      state.contains(Atspi.StateType.SHOWING))

    # Wait for opening animations and Firefox's copy.focus() auto-scroll.
    time.sleep(.28)
    for attempt in range(10):
        loc = position()
        if isinstance(loc, tuple):
            record('visible')
            x('mousemove', *loc)
            time.sleep(.14)
            if position() != loc:
                record('unstable')
                continue
            owned()
            if before:
                before()
                owned()
            x('click','1')
            record('pointer')
            return 'pointer'
        record(loc)
        if sidebar and attempt < 6:
            # Wheel only within the left pane of the verified synthetic
            # browser. Re-read bounds after each step. No fixed click target.
            left, top, width, height = bounds(pair)
            check(TITLE in x('getwindowname', pair[0]) and width >= 900 and height >= 450)
            rect = node.get_component_iface().get_extents(Atspi.CoordType.SCREEN) if loc != 'no_geometry' else None
            above = (rect and rect.height > 0 and rect.y != 0 and
                     -1000 < rect.y+rect.height//2 < top+210)
            x('mousemove', '--window', pair[0], 135, height-100)
            owned()
            x('click', '--repeat', 2, '--delay', 90, 4 if above else 5)
            record('scroll')
        elif kind in ('preview','transfer','save','editor'):
            # Bring the identified control into view without invoking it.
            # For an inaccessible rectangle require real focus on this exact
            # node before sending a key. Never use a blind key for Sentinel.
            if node.get_state_set().contains(Atspi.StateType.FOCUSED):
                owned()
                if before:
                    before()
                key(pair,'space')
                record('keyboard')
                return 'keyboard'
            comp = node.get_component_iface()
            if comp is not None:
                comp.grab_focus()
                record('focus')
        time.sleep(.38)
    record('unreachable')
    raise RuntimeError('unreachable control')


def audit():
    if not AUDIT.exists():
        return []
    check(AUDIT.resolve() == AUDIT and AUDIT.stat().st_uid == os.getuid())
    with sqlite3.connect(AUDIT.as_uri()+'?mode=ro', uri=True) as db:
        return db.execute("SELECT operation,decision,scope,details_digest FROM audit "
                          "WHERE operation in ('document.create','file.write') ORDER BY rowid").fetchall()


def start_browser(root, port):
    profile = root/'firefox'
    profile.mkdir(mode=0o700)
    mark('browser_profile')
    for name in ('cert9.db','key4.db'):
        shutil.copyfile(SEED/name, profile/name)
    prefs = {'network.proxy.type':1, 'network.proxy.ssl':'127.0.0.1', 'network.proxy.ssl_port':port,
             'accessibility.force_disabled':-1}
    (profile/'user.js').write_text(''.join(f'user_pref("{k}", {json.dumps(v)});\n' for k,v in prefs.items()))
    return subprocess.Popen(['/usr/bin/firefox-esr','--no-remote','--new-instance','--profile',str(profile),URL],
                            start_new_session=True, **QUIET)


def diagnose_sidebar(pair):
    # Only our fixed input page can be visible. Recover known status labels,
    # never a raw tree, address, status string or exception message.
    statuses = {
        '跨应用网页摘录': 'sidebar_heading',
        '请先在网页中框选一段文字。': 'sidebar_selection_empty',
        '请离开输入框或编辑区，再框选公开的网页文字。': 'sidebar_sensitive',
        '只支持生成普通 HTTPS 网页的引用。': 'sidebar_unavailable',
        '请在浏览器工具栏点击「若蘅」，授权当前网页。': 'sidebar_unreadable',
        '网页已切换，请重新预览。': 'sidebar_changed',
        '选区或来源已变化，请重新预览。': 'sidebar_changed',
        '核对后可交给本机铭荼、复制或导出。不会自动联网或写入文档。': 'sidebar_ready',
        '已请求铭荼在本机预览。请在铭荼中核对后另存。': 'sidebar_delivered',
        '未能交给铭荼，请检查安装或改用导出引用。': 'sidebar_native_error',
        '交接失败。可重新预览或导出引用。': 'sidebar_rejected',
    }
    try:
        active(pair)
        check(TITLE in x('getwindowname', pair[0]))
        if 'review' not in REPORT:
            snapshot(pair, 'review')
        for _, name, _ in items(pair[1]):
            if name in statuses:
                mark(statuses[name])
    except Exception:
        mark('sidebar_diagnostic_unavailable')


def selection(browser, root, server, launch):
    phase('https')
    def ready():
        check(browser.poll() is None)
        if server.served.is_set():
            addons = json.loads((root/'firefox/extensions.json').read_bytes())['addons']
            if any(a['id'] == 'ming-browser@ming-os' and a.get('active') and not a.get('appDisabled')
                   and not a.get('userDisabled') and a.get('version') == '0.7.7' for a in addons):
                for wid in windows(TITLE):
                    if pid_of(wid) == browser.pid:
                        return foreground(wid, browser.pid)
    pair = wait(ready, 45)
    REPORT.update(extension_active=True, https_served=True)
    phase('selection')
    time.sleep(1.1)
    def region():
        image = snapshot(pair)
        # Only the isolated paragraph has this background. Locate in actual
        # window pixels, independent of zoom, panel height and toolbar size.
        for b in range(90, image.height-22, 5):
            if all(image.getpixel((a,b)) == (246,216,146) for a in range(90,300,10)):
                return b
    top = wait(region, 12)
    active(pair)
    x('mousemove', '--window', pair[0], 118, top+29)
    active(pair)
    x('click', '--repeat', 3, '--delay', 95, 1)
    clipboard = Gtk.Clipboard.get(Gdk.SELECTION_PRIMARY)
    wait(lambda: (clipboard.wait_for_text() or '').strip() == QUOTE, 6)
    REPORT.update(selected_exact=True, user_gesture=True)
    snapshot(pair, 'selection')
    phase('toolbar')
    labels = ('若蘅：打开助手并授权当前页', '若蘅')
    try:
        opener = wait(lambda: button(browser.pid, labels), 6)
    except TimeoutError:
        extensions = wait(lambda: button(browser.pid, ('扩展','扩展管理','Extensions','扩展程序')), 5)
        press(pair, extensions, 'extensions')
        opener = wait(lambda: button(browser.pid, labels), 6)
    press(pair, opener, 'toolbar')
    mark('toolbar_pressed')
    phase('sidebar')
    try:
        sidebar(browser, pair, launch)
        return pair
    except Exception:
        diagnose_sidebar(pair)
        raise


def sidebar(browser, pair, launch):
    preview = wait(lambda: button(browser.pid, ('预览选中文字和出处',)), 16)
    mark('preview_found')
    press(pair, preview, 'preview')
    mark('preview_pressed')
    phase('review')
    transfer = wait(lambda: button(browser.pid, ('仅将以上选区和出处交给铭荼整理',)), 12)
    mark('transfer_found')
    time.sleep(.45)
    # The source and quotation must appear together in the sidebar, not
    # just once on the initial web page or in the URL bar.
    def reviewed():
        # Scope the check to the revealer containing the review button.
        # Firefox can flatten non-semantic containers at different depths.
        node = transfer
        for _ in range(8):
            node = node.get_parent()
            if not node:
                break
            names = []
            queue = deque([node])
            for _ in range(160):
                if not queue:
                    break
                child = queue.popleft()
                if not child or child.get_role() == Atspi.Role.PASSWORD_TEXT:
                    continue
                if child.get_state_set().contains(Atspi.StateType.EDITABLE):
                    continue
                try:
                    names.append(accessible_text(child, Atspi, mark))
                except GLib.Error:
                    mark('text_unavailable')
                queue.extend(child.get_child_at_index(j) for j in range(min(48,child.get_child_count())))
            review = ''.join(names)
            for key, token in [('review_source', SOURCE), ('review_quote', QUOTE),
                               ('review_title', TITLE), ('review_canary','QUERYCANARY')]:
                if token in review:
                    mark(key)
            if QUOTE in review and SOURCE in review and TITLE in review and 'QUERYCANARY' not in review:
                return True
            if node.get_role() == Atspi.Role.DOCUMENT_WEB:
                break
    snapshot(pair, 'review')
    wait(reviewed, 7)
    mark('review_verified')
    check(not windows('Ming Tea') and not audit() and not DEST.exists())
    REPORT.update(no_early_handoff=True, review_before_transfer=True)
    phase('handoff')
    press(pair, transfer, 'transfer', before=launch.arm)
    mark('transfer_pressed')
    launch.finish()


def fresh_user(root):
    # The TLS trust store and Firefox stay under the new throwaway profile.
    # The desktop and its D-Bus services use the same ordinary account HOME.
    check(HOME == Path('/home/mingtester') == Path.home() == HOME.resolve(strict=True)
          and root.parent == OUT and root.resolve() == root and not any(root.iterdir())
          and root.stat().st_uid == os.getuid() and not root.stat().st_mode & 0o077)
    for path in (DESKTOP, PAPYRUS, *USERDATA):
        check(not path.is_symlink() and path.resolve() == path)
        if path.exists():
            check(path.is_dir() and path.stat().st_uid == os.getuid() and not any(path.iterdir()))
    check(not windows('Ming Tea') and not bus.name_has_owner('cn.scahub.Papyrus') and not audit())
    check(not DEST.exists() and not DEST.is_symlink())
    mark('empty_profiles')


def start_tick(proc):
    return int((proc/'stat').read_text().rsplit(')',1)[1].split()[19])


class TeaLaunch:
    """Bounded non-privileged observation only. No tracing or process modification."""
    def __init__(self):
        self.ready = threading.Event()
        self.cancel = threading.Event()
        self.worker = None
        self.handle = None
        self.pid = None
        self.tick = None
        self.events = []

    def arm(self):
        check(self.worker is None)
        self.old = set(os.listdir('/proc'))
        self.minimum = int(time.clock_gettime(time.CLOCK_BOOTTIME)*os.sysconf('SC_CLK_TCK'))
        self.worker = threading.Thread(target=self.observe, daemon=True)
        self.worker.start()
        check(self.ready.wait(1))
        mark('watch_ready')

    def observe(self):
        try:
            end = time.monotonic()+8
            self.ready.set()
            while time.monotonic() < end and not self.cancel.is_set():
                # New PID names only. Never inspect other processes' command
                # lines, environments, file contents, or desktop state.
                # The short-lived original vector can be reordered by the
                # runtime before the first window appears. Test newest birth
                # candidates first and do no reporting in the sampling window.
                for pid in sorted((int(n) for n in os.listdir('/proc')
                                   if n.isdecimal() and n not in self.old), reverse=True):
                    name = str(pid)
                    proc = Path('/proc', name)
                    try:
                        if (os.getsid(pid) != pid or os.getpgid(pid) != pid
                                or proc.stat().st_uid != os.getuid() or os.readlink(proc/'exe') != str(ELECTRON)):
                            continue
                        born = start_tick(proc)
                        if born < self.minimum:
                            continue
                        fd = os.pidfd_open(pid)
                        try:
                            raw = (proc/'cmdline').read_bytes()
                            home = session_home((proc/'environ').read_bytes())
                            # Check only type, owner, size bound and the exact fd name.
                            # We never open the selection or export its contents.
                            channel = False
                            try:
                                stdin = proc/'fd/0'
                                if os.readlink(stdin) == '/memfd:ming-citation (deleted)':
                                    prop = stdin.stat()
                                    channel = (stat.S_ISREG(prop.st_mode) and prop.st_uid == os.getuid()
                                               and prop.st_nlink == 0 and 0 < prop.st_size <= 65536)
                            except OSError:
                                pass
                            original = observed_start(raw,home,channel)
                            # Electron may clear the original environment block
                            # between reading argv and HOME. Never retry an
                            # extra argument, a contradictory user directory,
                            # an unknown title, or another actor. Only re-read
                            # a blank transitional snapshot on the same pidfd.
                            if (not original and channel and home != 'rejected'
                                    and not raw.rstrip(b'\0')):
                                self.events.append('watch_transition')
                                for _ in range(6):
                                    self.cancel.wait(.002)
                                    if (select.select([fd], [], [], 0)[0] or start_tick(proc) != born
                                            or os.readlink(proc/'exe') != str(ELECTRON)
                                            or os.readlink(stdin) != '/memfd:ming-citation (deleted)'
                                            or not os.path.samestat(prop,stdin.stat())):
                                        self.events.append('watch_replaced')
                                        break
                                    raw = (proc/'cmdline').read_bytes()
                                    home = session_home((proc/'environ').read_bytes())
                                    if raw.rstrip(b'\0') or home == 'rejected':
                                        original = observed_start(raw,home,True)
                                        break
                            if not original:
                                reason = runtime_title(raw)
                                self.events.append(reason if reason in EVENTS else 'watch_unknown')
                            del raw
                        except BaseException:
                            os.close(fd)
                            raise
                    except (FileNotFoundError, PermissionError, ProcessLookupError):
                        continue
                    self.events.append('watch_candidate')
                    self.handle = fd
                    self.pid, self.tick = pid, born
                    self.events.append('watch_pidfd')
                    if channel:
                        self.events.append('watch_memfd')
                    if not original:
                        self.events.append('watch_wrong_home' if home=='rejected' else 'watch_missed_argv')
                        return
                    self.events.extend(original)
                    return
                # During the click and the native-host start, avoid a timer
                # slice that can span all of Electron's original argv lifetime.
                if time.monotonic() < end - 6.5:
                    os.sched_yield()
                else:
                    self.cancel.wait(.0005)
            self.events.append('watch_timeout')
        except Exception:
            self.events.append('watch_error')

    def finish(self):
        self.worker.join(9)
        check(not self.worker.is_alive())
        for event in self.events:
            mark(event)
        check(('watch_home' in self.events or
               {'watch_bound_input','watch_memfd','watch_profile_pending'}<=set(self.events))
              and not {'watch_error','watch_replaced'}.intersection(self.events))
        self.verify(self.pid)

    def verify(self, pid):
        proc = Path('/proc', str(pid))
        if self.handle is None or pid != self.pid or select.select([self.handle], [], [], 0)[0]:
            mark('watch_replaced')
            raise RuntimeError('original process gone')
        check(proc.stat().st_uid == os.getuid() and (proc/'exe').resolve(strict=True) == ELECTRON
              and os.getpgid(pid) == os.getsid(pid) == pid)
        mark('tea_runtime')
        if start_tick(proc) != self.tick or self.tick < self.minimum:
            mark('watch_replaced')
            raise RuntimeError('birth epoch changed')
        mark('watch_epoch')
        mark('tea_started')
        return proc

    def close(self):
        self.cancel.set()
        if self.worker:
            self.worker.join(1)
        if self.handle is not None:
            os.close(self.handle)
            self.handle = None


def tea_identity(pid, launch):
    proc = launch.verify(pid)
    mark('watch_continuity')
    raw = (proc/'cmdline').read_bytes()
    cmd = citation_command(raw)
    if cmd != 'tea_argv':
        mark('tea_title_rewrite')
        mark(runtime_title(raw) if cmd == 'tea_argv_rejected' else cmd)
    if not permitted_title(raw):
        mark('tea_argv_rejected')
    del raw
    env = session_home((proc/'environ').read_bytes())
    mark({'verified':'tea_home','missing':'tea_home_missing','rejected':'tea_home_rejected'}[env])
    check(env != 'rejected')
    check(DESKTOP.is_dir() and DESKTOP.resolve() == DESKTOP and DESKTOP.stat().st_uid == os.getuid()
          and not DESKTOP.stat().st_mode & 0o077)
    mark('tea_state')
    # When a runtime has cleared the kernel environment snapshot, require
    # an independent live binding of this very PID to the clean profile.
    bound = False
    for directory in USERDATA:
        lock = directory/'SingletonLock'
        if not lock.is_symlink():
            continue
        if not (directory.resolve() == directory and directory.stat().st_uid == os.getuid()
                and lock.lstat().st_uid == os.getuid() and os.readlink(lock) == f'{os.uname().nodename}-{pid}'):
            mark('tea_lock_mismatch')
            raise RuntimeError('unexpected profile owner')
        bound = True
        mark('tea_lock')
    check(bound and 'tea_argv_rejected' not in REPORT['events'])
    launch.verify(pid)
    mark('watch_actor_verified')
    mark('tea_identity')


def ming_tea(launch):
    def owned_window():
        for wid in windows('Ming Tea'):
            mark('tea_candidate')
            pid = pid_of(wid)
            tea_identity(pid, launch)
            return foreground(wid, pid)
    pair = wait(owned_window, 55)
    mark('tea_window')
    phase('tea')
    wait(lambda: 'Ming Tea' in x('getwindowname',pair[0]), 5)
    time.sleep(.7)
    snapshot(pair, 'tea')
    mark('tea_screenshot')
    mark('tea_wait_ocr')
    wait(lambda: ocr(pair, 'CEDAR') or ocr(pair, 'ALPINE'), 18)
    mark('tea_ocr')
    check(not audit() and not DEST.exists())
    REPORT.update(no_early_document=True, tea_preview=True)
    snapshot(pair, 'tea')
    phase('choose')
    tea_identity(pair[1], launch)
    mark('tea_action_rechecked')
    try:
        save = wait(lambda: button(pair[1], ('选择位置并另存',)), 6)
    except TimeoutError:
        # The packaged dialog initially focuses Close, followed by the
        # scroll region, action selector, query, preview and local save.
        key(pair, *(['Tab']*5))
        mark('save_keyboard')
        REPORT['interaction'] = 'keyboard'
        key(pair, 'Return')
    else:
        mark('save_found')
        REPORT['interaction'] = press(pair, save, 'save')
    mark('save_pressed')
    return pair


def choose(tea):
    def dialog():
        for wid in windows('用 Papyrus 保存为新文档'):
            mark('chooser_candidate')
            pid = pid_of(wid)
            exe = Path('/proc',str(pid),'exe').resolve()
            if pid == tea[1] and exe == ELECTRON:
                mark('chooser_native')
                return foreground(wid,pid)
            if exe == Path('/usr/libexec/xdg-desktop-portal-gtk'):
                mark('chooser_portal')
                return foreground(wid,pid)
    chooser = wait(dialog, 13)
    mark('chooser_found')
    check(not DEST.exists() and not DEST.is_symlink())
    time.sleep(.45)
    key(chooser, 'ctrl+a')
    active(chooser)
    x('type','--clearmodifiers','--delay',25,str(DEST))
    mark('chooser_typed')
    time.sleep(.8)
    key(chooser,'Return')
    mark('chooser_submitted')
    time.sleep(.6)
    mark('chooser_still_open' if chooser[0] in windows('用 Papyrus 保存为新文档') else 'chooser_gone')


def owned_format_popup(connection, path, pair, pointer, origin):
    # Writer can leave keyboard focus on the editor while the pointer
    # enters a *separate* managed transient, not an X child of the editor.
    # Only accept that specific popup after the two-caption pixel proof.
    from Xlib import X, Xatom
    if not {'writer_format_visual_pair','writer_same_window','writer_modal_seen',
            'writer_format_odf','writer_format_exact'}<=set(REPORT['events']):
        return False
    root=connection.screen().root
    tiling=root.get_full_property(connection.intern_atom('_NET_CLIENT_LIST'), Xatom.WINDOW)
    managed=set(tiling.value) if tiling else set()
    hits=[]
    for node in path:
        if node.id not in managed or node.get_attributes().map_state != X.IsViewable:
            continue
        mark('writer_popup_client')
        owner=node.get_full_property(connection.intern_atom('_NET_WM_PID'),Xatom.CARDINAL)
        if not owner or list(owner.value)!=[pair[1]]:
            return False
        mark('writer_popup_pid')
        transient=node.get_full_property(Xatom.WM_TRANSIENT_FOR,Xatom.WINDOW)
        if not transient or list(transient.value)!=[int(pair[0])]:
            return False
        mark('writer_popup_owner')
        coords=root.translate_coords(node,0,0)
        size=node.get_geometry()
        rect=coords.x-origin[0],coords.y-origin[1],size.width,size.height
        if not writer_popup_rect(pointer,rect):
            return False
        mark('writer_popup_shape')
        hits.append(node)
    if len(hits)!=1:
        mark('writer_popup_absent')
        return False
    active(pair)
    mark('writer_popup_verified')
    return True


def focused_frame(pair, expected, pointer=None):
    # Read the final composited client rectangle, never a full desktop or
    # a GTK foreign-window backing store which may still be all black.
    from Xlib import X, display
    from PIL import Image
    active(pair)
    connection = display.Display()
    try:
        screen = connection.screen()
        root = screen.root
        wid = int(pair[0])
        win = connection.create_resource_object('window',wid)
        if win.get_attributes().map_state != X.IsViewable:
            mark(expected+'_unmapped')
            return None
        focus = connection.get_input_focus().focus
        for _ in range(12):
            if getattr(focus,'id',0) in (0,1,root.id,wid):
                break
            focus = focus.query_tree().parent
        if getattr(focus,'id',0) != wid:
            mark(expected+'_focus_wait')
            return None
        mark(expected+'_focused')
        origin = root.translate_coords(win,0,0)
        geometry = win.get_geometry()
        left, top = origin.x, origin.y
        width, height = geometry.width, geometry.height
        ceiling = 1280 if expected in ('writer','writerformat') else 960
        minimum = 180 if expected == 'writerformat' else 200
        if not (300 <= width <= ceiling and minimum <= height <= 800 and 0 <= left <= 1280-width
                and 0 <= top <= 800-height):
            mark(expected+'_geometry_retry')
            return None
        if pointer is not None:
            current = root
            path = []
            for _ in range(12):
                if current.id == wid:
                    break
                child = current.query_pointer().child
                if not getattr(child,'id',0):
                    break
                current = child
                path.append(child)
            loc = win.query_pointer()
            if (loc.win_x,loc.win_y) != pointer:
                if expected=='writerformat':
                    mark('writer_pointer_moved')
                mark(expected+'_obscured')
                return None
            if current.id != wid and not (expected=='writerformat' and
                    owned_format_popup(connection,path,pair,pointer,(left,top))):
                mark(expected+'_obscured')
                return None
            mark(expected+'_hover')
        raw = root.get_image(left,top,width,height,X.ZPixmap,0xffffffff)
        image = Image.frombytes('RGB', (width,height), raw.data, 'raw', 'BGRX')
        active(pair)
        if not painted(image):
            mark(expected+'_black')
            return None
        mark(expected+'_frame')
        return (left,top),image
    finally:
        connection.close()


def approval(expected):
    check(expected in ('create','write'))
    def note(tag):
        mark(expected+'_'+tag)
    def identity(wid):
        pid = pid_of(wid)
        proc = Path('/proc',str(pid))
        mark('sentinel_candidate')
        if (not (proc/'exe').samefile('/usr/bin/python3')
                or SENTINEL.encode() not in (proc/'cmdline').read_bytes().split(b'\0')):
            return None
        mark('sentinel_executable')
        if (bus.get_unix_user(ROLE) == os.getuid()
                and int(bus.get_object('org.freedesktop.DBus','/org/freedesktop/DBus')
                        .GetConnectionUnixProcessID(ROLE,dbus_interface='org.freedesktop.DBus',timeout=4)) == pid):
            mark('sentinel_bus_owner')
            return wid,pid

    def visible():
        matches = windows('^Ming 权限审批$')
        if len(matches) == 1:
            target = identity(matches[0])
            if target:
                return foreground(*target)

    pair = wait(visible,24)
    note('window')
    note('identity')
    time.sleep(.75)

    def current():
        active(pair)
        if windows('^Ming 权限审批$') != [pair[0]] or identity(pair[0]) != pair:
            note('window_replaced')
            raise RuntimeError('approval window changed')
        check(not DEST.exists() and not DEST.is_symlink())

    def prompt():
        current()
        nodes = list(items(pair[1]))
        fields = {name for _,name,_ in nodes}
        needed = {'生成办公文档','铭荼 · 网页整理','Word (.docx)'} if expected == 'create' else {'file.write',str(DEST)}
        if needed <= fields:
            note('operation')
        if '仅本次' in fields:
            note('scope')
        if '拒绝' in fields:
            note('deny')
        if not needed <= fields or '仅本次' not in fields or '拒绝' not in fields:
            return
        details = True
        if expected == 'write':
            prefixes = [f for f in fields if re.fullmatch('[0-9a-f]{16}', f)]
            sizes = [int(f) for f in fields if re.fullmatch('[0-9]{4,6}', f)]
            if len(prefixes) == 1:
                note('prefix')
            if len(sizes) == 1:
                note('size')
            if len(prefixes) != 1 or len(sizes) != 1:
                return
            details = prefixes[0], sizes[0]
        note('verified')
        controls = []
        for label in ('拒绝','允许'):
            matches = [node for node,name,role in nodes if name == label and role == Atspi.Role.PUSH_BUTTON]
            if len(matches) != 1:
                note('buttons_missing')
                return
            state = matches[0].get_state_set()
            if not (state.contains(Atspi.StateType.SENSITIVE) or state.contains(Atspi.StateType.ENABLED)):
                note('hidden')
                return
            controls.append(matches[0])
        note('allow')
        return details,controls

    def frame_target(pointer=None):
        observed = prompt()
        if not observed:
            return
        details,controls = observed
        frame = focused_frame(pair,expected,pointer)
        if not frame:
            return
        origin,image = frame
        # The two GTK4 backends can expose either window coordinates or
        # absolute screen coordinates. Never infer one from a fixed offset.
        points = set()
        for system,offset,tag in ((Atspi.CoordType.WINDOW,(0,0),'window_coords'),
                                  (Atspi.CoordType.SCREEN,origin,'screen_coords')):
            try:
                boxes = []
                for control in controls:
                    rect = control.get_component_iface().get_extents(system)
                    boxes.append((rect.x-offset[0],rect.y-offset[1],rect.width,rect.height))
                point = approval_target(image,*boxes)
                if point:
                    points.add(point)
                    note(tag)
            except GLib.Error:
                continue
        # Preserve only the verified synthetic approval window, with visible
        # content. A frame alone is never sufficient to authorize an action.
        if expected not in REPORT or (pointer is not None and len(points) == 1):
            path = OUT/(expected+'.png')
            image.save(path)
            REPORT[expected] = digest(path.read_bytes())
            phase(REPORT['phase'])
        if len(points) != 1:
            note('geometry_retry')
            return
        note('buttons_visible')
        note('labels_drawn')
        return details,points.pop(),origin

    first = wait(frame_target,14)
    details,point,_ = first
    x('mousemove','--window',pair[0],*point)
    time.sleep(.35)
    if wait(lambda: frame_target(point),7) != first:
        note('content_changed')
        raise RuntimeError('approval changed')
    current()
    # No enter, shortcut or programmatic permission fallback. Confirm that
    # the same owned client and the exact Allow location remain under the mouse.
    check(frame_target(point) == first)
    note('stable')
    active(pair)
    x('click','1')
    note('pointer')
    note('pressed')
    wait(lambda: pair[0] not in windows('^Ming 权限审批$'),8)
    note('closed')
    return details


def save_document():
    phase('create')
    approval('create')
    wait(lambda: [r[:3] for r in audit()] == [('document.create','allow','once')], 8)
    mark('sentinel_create_audited')
    REPORT['create_once'] = True
    phase('write')
    prefix, size = approval('write')
    REPORT['path_selected'] = True
    phase('readback')
    wait(DEST.is_file, 10)
    mark('destination_exists')
    check(DEST.resolve() == DEST and DEST.stat().st_uid == os.getuid() and DEST.stat().st_mode & 0o777 == 0o600
          and DEST.stat().st_nlink == 1 and DEST.stat().st_size == size <= 350000)
    mark('destination_verified')
    rows = audit()
    check([r[:3] for r in rows] == [('document.create','allow','once'),('file.write','allow','once')])
    mark('sentinel_write_audited')
    mark('audit_verified')
    data = DEST.read_bytes()
    args = json.dumps({'bytes':size,'path':str(DEST),'sha256':digest(data)},sort_keys=True,separators=(',',':'))
    check(digest(data).startswith(prefix) and rows[-1][3] == digest(args.encode()))
    mark('digest_verified')
    document(data)
    REPORT.update(write_once=True, digest_matches=True, exclusive_docx=True, local_extract=True,
                  canaries_excluded=True, document=digest(data))


def writer_focused(pair):
    active(pair)
    # As in the installed owner test, require the actual X11 keyboard
    # recipient, including a client child, not just the WM active flag.
    check(int(x('getwindowfocus','getwindowpid')) == pair[1]
          and Path('/proc',str(pair[1]),'exe').resolve() == Path('/usr/lib/libreoffice/program/soffice.bin'))
    mark('writer_focus')


def writer_snapshot(pair, event):
    writer_focused(pair)
    wait(lambda: painted(snapshot(pair)), 8)
    snapshot(pair,'writer')
    mark(event)
    phase('edit')


def selection_is(pair, expected):
    # Read only the dedicated synthetic Writer selection, never log it.
    # GTK3 can expose it through PRIMARY or only on an explicit copy.
    for atom in (Gdk.SELECTION_PRIMARY, Gdk.SELECTION_CLIPBOARD):
        writer_focused(pair)
        if atom == Gdk.SELECTION_CLIPBOARD:
            key(pair,'ctrl+c')
        clipboard = Gtk.Clipboard.get(atom)
        for _ in range(3):
            writer_focused(pair)
            value = clipboard.wait_for_text() or ''
            if value.strip().casefold() == expected.casefold():
                mark('writer_selection')
                return True
            time.sleep(.18)
    return False


def writer_input(pair):
    # Avoid typing during Writer's initial import, welcome surfaces or
    # toolbar focus. Verify the complete first line before any edit.
    time.sleep(.8)
    writer_snapshot(pair,'writer_initial_frame')
    for _ in range(3):
        writer_focused(pair)
        key(pair,'ctrl+Home','shift+End')
        if selection_is(pair,TITLE):
            mark('writer_title')
            break
        time.sleep(.55)
    else:
        mark('writer_title_missing')
        writer_snapshot(pair,'writer_initial_frame')
        raise RuntimeError('missing synthetic title')
    # Deselect explicitly before typing, then independently verify only
    # the new prefix, without replacing or modifying any original text.
    writer_focused(pair)
    key(pair,'ctrl+Home')
    time.sleep(.45)
    writer_focused(pair)
    x('type','--clearmodifiers','--delay',85,EDIT)
    mark('writer_typed')
    time.sleep(.55)
    writer_focused(pair)
    key(pair,'shift+Home')
    writer_snapshot(pair,'writer_edited_frame')
    if not selection_is(pair,EDIT):
        mark('writer_marker_missing')
        raise RuntimeError('marker not entered in Writer')
    mark('writer_marker')
    key(pair,'ctrl+Home')
    time.sleep(.45)
    writer_focused(pair)


def native_save(pair, work, original):
    def target(pointer=None):
        writer_focused(pair)
        title = x('getwindowname',pair[0])
        check(('Cedar' in title and '副本' in title) or TITLE in title)
        check(work.resolve() == work and work.parent.parent == PAPYRUS/'documents'
              and work.name == 'Cedar · 副本.docx' and work.stat().st_nlink == 1
              and work.stat().st_mode & 0o777 == 0o600 and original.stat().st_mode & 0o777 == 0o400
              and len({p.stat().st_ino for p in (work,original,DEST)}) == 3
              and all(digest(p.read_bytes()) == REPORT['document'] for p in (work,original,DEST)))
        frame = focused_frame(pair, 'writer', pointer)
        if not frame:
            return
        point = writer_save_icon(frame[1])
        if not point or point != writer_save_icon(snapshot(pair)):
            mark('writer_save_overlay')
            return
        mark('writer_save_icon')
        mark('writer_save_dirty')
        return frame[0],point

    # Click the disk itself, never the adjacent split-button arrow.
    initial = wait(target, 7)
    _,point = initial
    x('mousemove','--window',pair[0],*point)
    time.sleep(.20)
    check(wait(lambda:target(point), 4) == initial)
    mark('writer_save_hover')
    writer_focused(pair)
    mark('writer_save_verified')
    x('click','1')
    mark('writer_save_pointer')
    mark('writer_save_requested')


def translated_buttons():
    # Read the bundled translation of the affirmative format-preserving
    # command. The negative/default ODF action has a distinct resource ID.
    import gettext
    result = set()
    for base in ('/usr/lib/libreoffice/share/resource','/usr/share/libreoffice/share/resource',
                 '/usr/share/locale'):
        for locale in ('zh-CN','zh_CN','zh-Hans'):
            path = Path(base,locale,'LC_MESSAGES','sfx.mo')
            if not path.is_file() or path.stat().st_uid != 0 or path.stat().st_mode & 0o022 or path.stat().st_size > 4*1024**2:
                continue
            with path.open('rb') as src:
                catalog = gettext.GNUTranslations(src)
            value = catalog.pgettext('STR_QUERY_ALIENFORMAT_YES','Use %FORMATNAME Format')
            if value.count('%FORMATNAME') != 1 or len(value) > 90:
                continue
            if value != 'Use %FORMATNAME Format':
                mark('writer_format_translation')
            for name in ('Word 2007-365','Word 2010-365','Microsoft Word 2007-365',
                         'Microsoft Word 2010-365','Office Open XML Text',
                         'Word 2010–365 文档','Word 2007–365 文档'):
                result.add(value.replace('%FORMATNAME', name))
    return result


def keep_docx(pair, active_window, translated):
    if 'writer_format_accepted' in REPORT['events']:
        return
    if pid_of(active_window) != pair[1]:
        mark('writer_foreign_focus')
        return
    modal = (active_window,pair[1])
    if active_window != pair[0]:
        mark('writer_other_modal')
    # Look also for embedded dialogs, where the top-level XID does not
    # change. Never send a default key or choose a similarly titled button.
    controls = []
    for item,label,role in items(pair[1]):
        if role in (Atspi.Role.ALERT,Atspi.Role.DIALOG) and item.get_state_set().contains(Atspi.StateType.SHOWING):
            mark('writer_modal_seen')
        if role != Atspi.Role.PUSH_BUTTON:
            continue
        if 'ODF' in label:
            mark('writer_format_odf')
        if not word_format_button(label,translated):
            if 'Word' in label and ('格式' in label or 'Format' in label):
                mark('writer_format_unrecognized')
            continue
        mark('writer_format_exact')
        mark('writer_format_zh' if '格式' in label else 'writer_format_en')
        state = item.get_state_set()
        if state.contains(Atspi.StateType.SENSITIVE) or state.contains(Atspi.StateType.ENABLED):
            controls.append(item)
    if len(controls) != 1:
        mark('writer_format_multiple' if controls else 'writer_format_no_text')
        return
    if active_window == pair[0]:
        mark('writer_same_window')
    mark('writer_format_dialog')
    mark('writer_format_control')
    node = controls[0]
    verified_pair = None
    def position(pointer=None):
        nonlocal verified_pair
        active(modal)
        if not word_format_button(node.get_name(), translated):
            return
        frame = focused_frame(modal,'writerformat',pointer)
        if not frame:
            return
        (left,top),image = frame
        candidates = set()
        for system,dx,dy,tag in ((Atspi.CoordType.SCREEN,left,top,'writer_format_screen'),
                                 (Atspi.CoordType.WINDOW,0,0,'writer_format_window')):
            try:
                rect = node.get_component_iface().get_extents(system)
                x0,y0 = rect.x-dx,rect.y-dy
                width,height = rect.width,rect.height
                if (80 <= width <= 460 and 18 <= height <= 85 and x0 >= 0 and y0 >= 0
                        and x0+width <= image.width and y0+height <= image.height
                        and painted(image.crop((x0+5,y0+4,x0+width-5,y0+height-4)))):
                    mark(tag)
                    candidates.add((x0+width//2,y0+height//2))
            except GLib.Error:
                pass
        if verified_pair is not None or len(candidates)>1:
            mark('writer_format_ambiguous')
            if 'writer_format_odf' not in REPORT['events'] or 'writer_modal_seen' not in REPORT['events']:
                return
            target=writer_format_pair(image,candidates,verified_pair)
            if target is None:
                mark('writer_format_no_geometry')
                return
            mark('writer_format_hover_confirmed' if verified_pair is not None else 'writer_format_visual_pair')
            verified_pair=target
            return target[0]
        if not candidates:
            mark('writer_format_no_geometry')
            return
        return candidates.pop()

    point = position()
    if not point:
        return
    x('mousemove','--window',active_window,*point)
    time.sleep(.24)
    check(position(point) == point)
    mark('writer_format_checked')
    active(modal)
    x('click','1')
    mark('writer_format_accepted')


def pending_writer_frame(pair):
    # The old XID may still show the underlying editor while a format
    # alert is composited over it. Save only our focused Writer client.
    window = x('getactivewindow')
    if pid_of(window) != pair[1]:
        return
    frame = focused_frame((window,pair[1]),'writerformat')
    if frame:
        target = OUT/'writer.png'
        frame[1].save(target)
        REPORT['writer'] = digest(target.read_bytes())
        mark('writer_format_modal_frame')
        phase('edit')


def edit(tea):
    phase('open')
    foreground(*tea)
    time.sleep(.7)
    try:
        opener = wait(lambda: button(tea[1], ('用 Papyrus 编辑',)), 6)
    except TimeoutError:
        # After saving, the removed Save action returns focus to the scroll area.
        key(tea, *(['Tab']*4), 'Return')
        mark('editor_keyboard')
    else:
        press(tea, opener, 'editor')
    mark('editor_pressed')
    phase('writer')
    folder = PAPYRUS/'documents'
    def writer():
        for wid in windows('Cedar'):
            pid = pid_of(wid)
            proc = Path('/proc',str(pid))
            mark('writer_candidate')
            if (proc/'exe').resolve() != Path('/usr/lib/libreoffice/program/soffice.bin'):
                continue
            mark('writer_runtime')
            env = session_home((proc/'environ').read_bytes())
            mark('writer_home' if env == 'verified' else 'writer_home_rejected')
            check(env == 'verified')
            profile = PAPYRUS/'office-profile'
            check(profile.is_dir() and profile.resolve() == profile and profile.stat().st_uid == os.getuid())
            mark('writer_profile')
            check(folder.resolve() == folder and folder.stat().st_uid == os.getuid())
            mark('writer_identity')
            return foreground(wid,pid)
    pair = wait(writer, 42)
    born = start_tick(Path('/proc',str(pair[1])))
    mark('writer_window')
    time.sleep(1.7)
    work, = folder.glob('*/Cedar · 副本.docx')
    mark('writer_copy')
    original = work.parent/'original.docx'
    check(work.resolve() == work and original.resolve() == original and work.stat().st_ino != original.stat().st_ino
          and digest(work.read_bytes()) == digest(original.read_bytes()) == REPORT['document'])
    mark('copy_verified')
    REPORT['writer_open'] = True
    phase('edit')
    check(work.stat().st_uid == os.getuid() and work.stat().st_mode & 0o777 == 0o600
          and original.stat().st_mode & 0o777 == 0o400 and work.stat().st_nlink == 1)
    mark('writer_ready')
    writer_input(pair)
    translated = translated_buttons()
    native_save(pair,work,original)
    time.sleep(.8)
    checked_at = 0
    def changed():
        nonlocal checked_at
        current = x('getactivewindow')
        try:
            check(work.resolve() == work and work.stat().st_uid == os.getuid()
                  and 0 < work.stat().st_size <= 350000)
            raw = work.read_bytes()
            if digest(raw) != REPORT['document']:
                mark('writer_new_bytes')
                document(raw,edited=True)
                mark('writer_content_valid')
                return raw
            mark('writer_unmodified')
        except zipfile.BadZipFile:
            mark('writer_partial_zip')
        except RuntimeError:
            mark('writer_xml_incomplete')
        # Inspect only our Writer UI while the working copy remains unsaved.
        if time.monotonic() > checked_at+1:
            checked_at = time.monotonic()
            if current == pair[0]:
                visible = focused_frame(pair,'writer')
                if visible:
                    mark('writer_save_pending' if writer_save_icon(visible[1]) else 'writer_save_clean')
            keep_docx(pair,current,translated)
        return None
    try:
        raw = wait(changed, 24)
    except TimeoutError:
        pending_writer_frame(pair)
        raise
    mark('writer_saved_copy')
    time.sleep(.55)
    check(work.resolve() == work and work.stat().st_nlink == 1 and work.read_bytes() == raw)
    mark('writer_saved_stable')
    reopen_work(work.read_bytes(),mark)
    check(digest(DEST.read_bytes()) == digest(original.read_bytes()) == REPORT['document'])
    mark('writer_original_verified')
    with (OUT/'Edited.docx').open('xb') as stream:
        stream.write(raw)
    check(digest((OUT/'Edited.docx').read_bytes()) == digest(raw))
    mark('writer_checked_disk')
    REPORT.update(protected_copy_changed=True, original_unchanged=True, edited=digest(raw))
    mark('writer_saved')
    # The WM can return to the previous app when the transient closes.
    # Re-select only the very same ordinary-user Writer and the same
    # visible Cedar window. Do not send input while a modal is showing.
    def original_editor():
        proc = Path('/proc',str(pair[1]))
        check(start_tick(proc)==born and proc.stat().st_uid==os.getuid() and
              (proc/'exe').resolve(strict=True)==Path('/usr/lib/libreoffice/program/soffice.bin'))
        if pair[0] not in windows('Cedar') or pid_of(pair[0])!=pair[1]:
            return None
        for item,label,role in items(pair[1]):
            if role not in (Atspi.Role.ALERT,Atspi.Role.DIALOG,Atspi.Role.PUSH_BUTTON):
                continue
            if role==Atspi.Role.PUSH_BUTTON and not word_format_button(label,translated):
                continue
            state=item.get_state_set()
            if (state.contains(Atspi.StateType.SHOWING) and
                    (role!=Atspi.Role.ALERT or state.contains(Atspi.StateType.MODAL))):
                mark('writer_popup_pending')
                return None
        mark('writer_popup_closed')
        if x('getactivewindow')!=pair[0]:
            mark('writer_focus_restore')
            check(foreground(*pair)==pair)
            time.sleep(.32)
        if not focused_frame(pair,'writer'):
            return None
        writer_focused(pair)
        return True
    wait(original_editor, 12)
    check(digest(work.read_bytes())==REPORT['edited'] and
          digest(DEST.read_bytes())==digest(original.read_bytes())==REPORT['document'])
    mark('writer_stable_window')
    writer_snapshot(pair,'writer_post_save_frame')
    key(pair,'ctrl+w')


def exercise(root):
    fresh_user(root)
    env = {k:os.environ[k] for k in ('DISPLAY','XAUTHORITY','DBUS_SESSION_BUS_ADDRESS',
           'XDG_RUNTIME_DIR','LANG','XDG_CURRENT_DESKTOP') if k in os.environ}
    env.setdefault('XAUTHORITY',str(HOME/'.Xauthority'))
    os.environ.clear()
    os.environ.update(env, HOME=str(HOME), XDG_DATA_HOME=str(HOME/'.local/share'), XDG_CONFIG_HOME=str(HOME/'.config'),
                      XDG_CACHE_HOME=str(HOME/'.cache'), TMPDIR=str(root), PATH='/usr/local/bin:/usr/bin:/bin',
                      GTK_IM_MODULE='gtk-im-context-simple', XMODIFIERS='@im=none', OMP_THREAD_LIMIT='1')
    tea = None
    launch = TeaLaunch()
    with fixture() as server:
        browser = start_browser(root, server.server_address[1])
        try:
            pair = selection(browser, root, server, launch)
            try:
                tea = ming_tea(launch)
            except Exception:
                if REPORT.get('phase') == 'handoff':
                    diagnose_sidebar(pair)
                raise
            launch.verify(tea[1])
            choose(tea)
            save_document()
            tea_identity(tea[1], launch)
            edit(tea)
        finally:
            try:
                base.stop(browser)
                if tea and not select.select([launch.handle], [], [], 0)[0]:
                    launch.verify(tea[1])
                    signal.pidfd_send_signal(launch.handle, signal.SIGTERM)
                    select.select([launch.handle], [], [], 3)
            finally:
                launch.close()


def main():
    global bus, Gdk, GdkX11, Gtk, Atspi, GLib
    os.umask(0o077)
    workspace_guest.identity(sys.argv[1])
    check(workspace_guest.session_ready())
    REPORT.clear()
    REPORT.update(schema=1,passed=False)
    base.guard(sys.argv[1])
    phase('installed')
    try:
        import gi
        import dbus
        for key, version in [('Atspi','2.0'), ('Gtk','3.0'), ('Gdk','3.0'), ('GdkX11','3.0')]:
            gi.require_version(key, version)
        from gi.repository import Atspi, GLib, Gdk, GdkX11, Gtk
        Atspi.init()
        bus = dbus.SessionBus()
        for path in (base.XPI, base.HOST, ELECTRON, Path(SENTINEL), Path('/usr/bin/ming-tea'), Path('/usr/bin/papyrus-workbench')):
            check(path.is_file() and path.resolve() == path and path.stat().st_uid == 0 and not path.stat().st_mode & 0o022)
        for index, (name, sha) in enumerate(PINNED.items(), 1):
            file = Path(name)
            if not (file.is_file() and file.resolve() == file and file.stat().st_uid == 0
                    and not file.stat().st_mode & 0o022 and digest(file.read_bytes()) == sha):
                mark(f'pin_mismatch_{index:02d}')
                raise RuntimeError('installed source differs')
        mark('installed_pins')
        REPORT.update(extension=digest(base.XPI.read_bytes()), sentinel=digest(Path(SENTINEL).read_bytes()))
        with base.private_profile() as tmp:
            exercise(Path(tmp))
            phase('cleanup')
        REPORT.update(profile_removed=not Path(tmp).exists(), ordinary_offline_after=base.offline(), passed=True)
        phase('passed')
    except Exception as exc:
        frames = [frame.lineno for frame in traceback.extract_tb(exc.__traceback__) if frame.filename == __file__]
        name = type(exc).__name__
        REPORT.update(line=frames[-1] if frames else 0, failure=name if name in FAILURES else 'other', passed=False)
        phase(REPORT['phase'])
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
