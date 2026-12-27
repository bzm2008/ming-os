#!/usr/bin/python3
"""Real XTEST input to isolated fixtures using installed desktop, engine and clipboard."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import signal
import subprocess
import sys
import tempfile
import time
from urllib.parse import unquote

HOME = Path('/home/mingtester')
ROOT = Path('/usr/local/lib/ming-qa-typing')
OUT = HOME / '.cache/ming-typing-vm'
ELECTRON = Path('/usr/lib/ming-tea/app-editor/node_modules/electron/dist/electron')
CLIP_TITLE = 'Ming 剪贴板历史'
SHELLS = (Path('/usr/local/bin/ming-shell'),Path('/usr/bin/ming-shell'))
QUIET = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
REPORT = dict(schema=1, passed=False)
PROCESS = []
EDITORS = []
ELECTRON_STAGES = ('script_entered','source_bound','runtime_loaded','waiting_ready','app_ready',
                   'window_created','page_loading','page_loaded','page_script_ready','window_shown','state_ready')
ELECTRON_FAILURES = ('none','source_argument','source_mismatch','runtime_setup','unexpected_exception',
                     'unexpected_rejection','session_setup','window_creation','page_load',
                     'renderer_gone','page_script','page_state','ready_rejected')

# Remote state 0 can mean a running service without a focused input context.
# No daemon address, process id, command output or actual text is exported.
IME_STATE = {'0':'no_context','1':'closed','2':'active'}
IME_METHOD = {'pinyin':'pinyin','wbx':'wbx','keyboard-us':'keyboard_us','':'none'}


def check(ok):
    if not ok:
        raise RuntimeError('typing check stopped')


def phase(name):
    REPORT['phase'] = name
    temp = OUT / 'report.tmp'
    temp.write_text(json.dumps(REPORT, ensure_ascii=True) + '\n')
    temp.replace(OUT / 'report.json')


def wait(fn, seconds=12):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            value = fn()
            if value:
                return value
        except (FileNotFoundError, subprocess.CalledProcessError, json.JSONDecodeError):
            pass
        time.sleep(.2)
    raise TimeoutError()


def output(*args):
    return subprocess.check_output(args, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   universal_newlines=True, timeout=5).strip()


def xdo(*args):
    subprocess.run(['xdotool', *args], check=True, timeout=8, **QUIET)


def memory():
    values = dict(line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines() if ':' in line)
    total, available = (int(values[name].split()[0]) for name in ('MemTotal', 'MemAvailable'))
    REPORT['memory_kib'] = total
    REPORT['minimum_available_kib'] = min(available, REPORT.get('minimum_available_kib', available))


def launch(*args, stderr=subprocess.DEVNULL):
    child = subprocess.Popen(args,start_new_session=True,stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL,stderr=stderr)
    PROCESS.append(child)
    return child


def stop(child):
    if child.poll() is None:
        check(os.getpgid(child.pid) == child.pid)
        os.killpg(child.pid, signal.SIGTERM)
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait(timeout=5)


def owned(pid):
    return pid > 1 and Path('/proc', str(pid)).stat().st_uid == os.getuid()


def focused(xid):
    from Xlib import error
    try:
        raw = X.get_input_focus().focus
        while hasattr(raw, 'id') and raw.id != X.screen().root.id:
            if raw.id == int(xid):
                return True
            raw = raw.query_tree().parent
    except error.BadWindow:
        pass
    return False


def keys(target, *args):
    target.assert_focus()
    xdo('key', '--clearmodifiers', *args)
    time.sleep(.18)


def type_text(target, ascii_value):
    check(all(ord(c) < 128 for c in ascii_value))
    target.assert_focus()
    xdo('type', '--clearmodifiers', '--delay', '70', ascii_value)
    time.sleep(.2)


def remote_observation(*args):
    try:
        result = subprocess.run(['fcitx5-remote', *args], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                universal_newlines=True, timeout=5)
        return result.returncode, result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None, ''


def remote_value(*args):
    # The established writing regression reads the status output independently
    # of the CLI return code. Only known exact tokens are accepted by callers.
    return remote_observation(*args)[1]


def service_observation():
    try:
        import dbus
        running = dbus.SessionBus().name_has_owner('org.fcitx.Fcitx5')
    except Exception:
        running = False
    check_status, _ = remote_observation('--check', '-n')
    REPORT['engine_bus_owner'] = bool(running)
    REPORT['engine_remote_check'] = check_status == 0
    mode_status, mode = remote_observation()
    REPORT['engine_state'] = IME_STATE.get(mode, 'other') if mode_status is not None else 'unavailable'
    REPORT['engine_status_exit'] = ('unavailable' if mode_status is None else 'zero' if mode_status == 0 else 'nonzero')
    method_status, method = remote_observation('-n')
    REPORT['engine_method'] = IME_METHOD.get(method, 'other') if method_status is not None else 'unavailable'
    return REPORT['engine_bus_owner'] and REPORT['engine_remote_check']


def ensure_ime(name):
    if name == 'english':
        subprocess.run(['fcitx5-remote', '-c'], check=True, timeout=5, **QUIET)
        wait(lambda: remote_value() == '1')
    else:
        subprocess.run(['fcitx5-remote', '-o'], check=True, timeout=5, **QUIET)
        subprocess.run(['fcitx5-remote', '-s', name], check=True, timeout=5, **QUIET)
        wait(lambda: remote_value('-n') == name and remote_value() == '2')


def visible_ids(pattern):
    try:
        return output('xdotool', 'search', '--onlyvisible', '--name', pattern).splitlines()
    except subprocess.CalledProcessError:
        return []


def provided(path, executable=False):
    if not path.is_file():
        return 'missing'
    if path.resolve() != path or path.stat().st_uid != 0 or path.stat().st_mode & 0o022:
        return 'untrusted'
    if not os.access(str(path), os.X_OK if executable else os.R_OK):
        return 'unreadable'
    return 'ready'


def electron_preflight():
    REPORT['electron_runtime_check'] = provided(ELECTRON, True)
    REPORT['electron_script_check'] = provided(ROOT / 'electron.cjs')
    REPORT['electron_default_app_check'] = provided(ELECTRON.parent / 'resources/default_app.asar')
    check(REPORT['electron_runtime_check'] == REPORT['electron_script_check'] == 'ready')


class Editor:
    def __init__(self, kind, sha):
        self.kind = kind
        self.root = OUT / kind
        self.root.mkdir(mode=0o700)
        self.proc = None
        self.stderr = None
        EDITORS.append(self)
        if kind == 'gtk':
            args = ['/usr/bin/python3', '-IB', str(ROOT / 'gtk.py'), sha, str(self.root)]
        elif kind == 'electron':
            phase('electron_preflight')
            electron_preflight()
            self.stderr = tempfile.TemporaryFile(dir=str(self.root))
            # The installed Tinglan/UI probe uses this same direct Electron
            # script entry and ordinary X11 environment with sandbox enabled.
            args = [str(ELECTRON), str(ROOT / 'electron.cjs'), sha]
        else:
            profile = self.root / 'profile'
            profile.mkdir(mode=0o700)
            (profile / 'user.js').write_text(
                'user_pref("browser.shell.checkDefaultBrowser", false);\n'
                'user_pref("browser.aboutwelcome.enabled", false);\n'
                'user_pref("browser.startup.homepage_override.mstone", "ignore");\n'
                'user_pref("datareporting.policy.dataSubmissionPolicyBypassNotification", true);\n'
                'user_pref("browser.newtabpage.enabled", false);\n')
            args = ['/usr/bin/firefox-esr', '--no-remote', '--new-instance', '--profile',
                    str(profile), (ROOT / 'browser.html').as_uri()]
        phase(self.kind+'_launch')
        self.proc = launch(*args, stderr=self.stderr if self.stderr is not None else subprocess.DEVNULL)
        REPORT[self.kind+'_child_state'] = 'running'
        pattern = '^MingTyping-' + {'gtk':'GTK$', 'electron':'Electron$', 'browser':'Firefox-'}[kind]
        phase(self.kind+'_window')
        self.wid = wait(lambda: self.window(pattern), 45)
        phase(self.kind+'_focus')
        self.activate()
        if self.kind == 'electron':
            self.electron_diagnostic()
            check(REPORT.get('electron_page_stage') == 'state_ready'
                  and REPORT.get('electron_page_failure') == 'none')

    def electron_diagnostic(self):
        if self.kind != 'electron':
            return
        path = self.root / 'diagnostic.json'
        REPORT['electron_page_stage'] = 'not_observed'
        REPORT['electron_page_failure'] = 'not_observed'
        if path.exists():
            try:
                check(path.is_file() and not path.is_symlink() and path.stat().st_uid == os.getuid()
                      and 0 < path.stat().st_size <= 1024)
                info = json.loads(path.read_bytes())
                check(type(info) is dict and set(info) == {'stage','failure'}
                      and info['stage'] in ELECTRON_STAGES and info['failure'] in ELECTRON_FAILURES)
                REPORT['electron_page_stage'],REPORT['electron_page_failure'] = info['stage'],info['failure']
            except Exception:
                REPORT['electron_page_stage'] = REPORT['electron_page_failure'] = 'invalid'
        if self.proc is not None and self.proc.poll() is not None:
            code = self.proc.returncode
            REPORT[self.kind+'_child_state'] = 'signalled' if code < 0 else 'exit_zero' if code == 0 else 'exit_nonzero'
        if self.stderr is not None:
            # Keep stderr on the guest and reduce it to a fixed category.
            # Use pread so the child's inherited write offset is untouched.
            # Raw paths, application state and command output never leave it.
            fd = self.stderr.fileno()
            size = os.fstat(fd).st_size
            tail = os.pread(fd,min(size,65536),max(0,size-65536)).lower()
            categories = (
                ('sandbox', (b'no usable sandbox',b'suid sandbox',b'zygote_host_impl_linux',b'sandbox_linux')),
                ('shared_library',(b'error while loading shared libraries',)),
                ('app_entry',(b'unable to find electron app',b'cannot find module',b'no such file or directory')),
                ('display',(b'missing x server',b'failed to initialize the platform',b'cannot open display')),
                ('argument',(b'bad option',b'unknown option',b'invalid command line')),
                ('gpu',(b'gpu process isn',b'gpu process launch failed')),
            )
            REPORT['electron_runtime_error'] = next((category for category,needles in categories
                                                        if any(token in tail for token in needles)),
                                                       'other' if tail else 'none')

    def window(self, pattern):
        code = self.proc.poll()
        if code is not None:
            REPORT[self.kind+'_child_state'] = 'signalled' if code < 0 else 'exit_zero' if code == 0 else 'exit_nonzero'
            self.electron_diagnostic()
            raise ChildProcessError()
        windows = visible_ids(pattern)
        if len(windows) == 1:
            return windows[0]

    def check_owner(self):
        check(self.proc.poll() is None and owned(self.proc.pid)
              and output('xdotool', 'getwindowpid', self.wid) == str(self.proc.pid))
        if self.kind == 'electron':
            check(Path('/proc', str(self.proc.pid), 'exe').resolve() == ELECTRON)

    def assert_focus(self):
        check(guard['session_ready']())
        self.check_owner()
        check(focused(self.wid) and output('xdotool', 'getactivewindow') == self.wid)

    def activate(self):
        self.check_owner()
        xdo('windowactivate', '--sync', self.wid)
        wait(lambda: focused(self.wid))
        self.assert_focus()
        if self.kind == 'browser':
            # The offline document requests autofocus. A click is needed only
            # if Firefox transferred focus to the browser chrome.
            try:
                wait(lambda: self.state().get('focused'), 6)
            except TimeoutError:
                self.assert_focus()
                xdo('mousemove', '--window', self.wid, '150', '235', 'click', '1')
        wait(lambda: self.state().get('focused') and self.state().get('text') is not None, 20)

    def state(self):
        self.check_owner()
        if self.kind == 'browser':
            title = output('xdotool', 'getwindowname', self.wid)
            match = re.search(r'^MingTyping-Firefox-active-(.*?)-end(?:\s|$)', title)
            return {'text':unquote(match.group(1)), 'focused':True} if match else {}
        path = self.root / 'state.json'
        check(not path.is_symlink())
        return json.loads(path.read_text())

    def expect(self, text):
        self.assert_focus()
        wait(lambda: self.state().get('focused') and self.state().get('text') == text and not self.state().get('composing'))

    def clear(self):
        ensure_ime('english')
        keys(self, 'ctrl+a', 'Delete')
        self.expect('')

    def set_text(self, text):
        self.clear()
        type_text(self, text)
        self.expect(text)

    def copy(self, text):
        self.set_text(text)
        keys(self, 'ctrl+a', 'ctrl+c')
        time.sleep(1.6)


def electron_sandbox(editor):
    import psutil
    def renderer():
        checked = []
        for child in psutil.Process(editor.proc.pid).children(recursive=True):
            try:
                cmd = child.cmdline()
                if not any('--type=renderer' in part.split() for part in cmd):
                    continue
                forbidden = ('--no-sandbox','--disable-setuid-sandbox','--disable-seccomp-filter-sandbox')
                if any(flag in part.split() for flag in forbidden for part in cmd):
                    return False
                state = Path('/proc',str(child.pid),'status').read_text()
                if re.search(r'^NoNewPrivs:\s*1$', state, re.M) and re.search(r'^Seccomp:\s*2$', state, re.M):
                    checked.append(True)
                else:
                    return False
            except (OSError, psutil.Error):
                continue
        return bool(checked)
    return bool(wait(renderer, 15))


def image(target):
    import gi
    gi.require_version('Gdk', '3.0')
    gi.require_version('GdkX11', '3.0')
    from gi.repository import Gdk, GdkX11
    from PIL import Image
    target.assert_focus()
    display = Gdk.Display.get_default() or Gdk.Display.open(os.environ['DISPLAY'])
    handle = GdkX11.X11Window.foreign_new_for_display(display, int(target.wid))
    check(handle and 340 <= handle.get_width() <= 1280 and 180 <= handle.get_height() <= 800)
    data = Gdk.pixbuf_get_from_window(handle, 0, 0, handle.get_width(), handle.get_height())
    check(data)
    path = OUT / 'frame.png'
    try:
        check(data.savev(str(path),'png',[],[]))
        target.assert_focus()
        with Image.open(path) as im:
            return im.convert('RGB')
    finally:
        if path.exists():
            path.unlink()


def proof(target, name):
    im = image(target)
    if isinstance(target, Overlay):
        w, h = im.size
        im = im.crop((w//2-270, 0, w//2+270, h))
    file = OUT / (name + '.png')
    im.save(file, format='PNG')
    REPORT[name + '_sha256'] = hashlib.sha256(file.read_bytes()).hexdigest()


def ime(editor):
    phase(editor.kind + '_pinyin_activate')
    editor.expect('')
    ensure_ime('pinyin')
    phase(editor.kind + '_pinyin')
    type_text(editor, 'wangluo')
    keys(editor, 'space')
    phase(editor.kind + '_pinyin_commit')
    editor.expect('网络')
    REPORT[editor.kind + '_pinyin'] = True
    phase(editor.kind + '_english_activate')
    keys(editor, 'ctrl+space')
    wait(lambda: remote_value() == '1')
    phase(editor.kind + '_english')
    type_text(editor, 'ming')
    editor.expect('网络ming')
    REPORT[editor.kind + '_english'] = True
    phase(editor.kind + '_wubi_activate')
    editor.clear()
    ensure_ime('wbx')
    phase(editor.kind + '_wubi')
    type_text(editor, 'wqvb')
    # The Wubi table may auto-commit a unique full code.
    if editor.state().get('text') != '你好' or editor.state().get('composing'):
        keys(editor, 'space')
    phase(editor.kind + '_wubi_commit')
    editor.expect('你好')
    REPORT[editor.kind + '_wubi'] = True
    phase(editor.kind + '_proof')
    ensure_ime('english')
    type_text(editor, ' ALPINE')
    editor.expect('你好 ALPINE')
    proof(editor, editor.kind)
    memory()


def normalized(text):
    return ''.join(text.split())


def ascii_norm(text):
    return re.sub('[^A-Z]', '', text.upper())


class Overlay:
    def __init__(self, editor):
        self.editor = editor
        editor.assert_focus()
        ensure_ime('english')
        check(not visible_ids('^' + CLIP_TITLE + '$'))
        keys(editor, 'Super_L+v')
        self.wid = wait(self.window)

    def window(self):
        ids = visible_ids('^' + CLIP_TITLE + '$')
        if len(ids) == 1 and focused(ids[0]):
            return ids[0]

    def assert_focus(self):
        check(guard['session_ready']() and focused(self.wid))
        pid = int(output('xdotool', 'getwindowpid', self.wid))
        check(owned(pid))
        argv = Path('/proc', str(pid), 'cmdline').read_bytes().split(b'\0')
        shells = {path.resolve() for path in SHELLS if path.is_file() and path.stat().st_uid == 0}
        check(any(Path(os.fsdecode(arg)).resolve() in shells for arg in argv if arg.startswith(b'/')))

    def rows(self, language='chi_sim+eng'):
        im = image(self)
        w, h = im.size
        left = w//2-270
        path = OUT / 'ocr.png'
        im.crop((left, 0, left+540, h)).save(path, format='PNG')
        raw = subprocess.check_output(['tesseract',str(path),'stdout','-l',language,'--psm','11','tsv'],
                                      stdin=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                      universal_newlines=True,timeout=15)
        path.unlink()
        groups = {}
        for line in raw.splitlines()[1:]:
            cells = line.split('\t',11)
            if len(cells) != 12 or not cells[-1].strip():
                continue
            x,y,width,height = (int(cells[i]) for i in range(6,10))
            key = tuple(cells[1:5])
            groups.setdefault(key,[]).append((cells[-1],x+left,y,x+left+width,y+height))
        return [(' '.join(word[0] for word in words),
                 min(word[1] for word in words), min(word[2] for word in words),
                 max(word[3] for word in words), max(word[4] for word in words))
                for words in groups.values()]

    def read(self):
        return normalized(' '.join(row[0] for row in self.rows()))

    def contains(self, value):
        return value in self.read()

    def marker_row(self, marker):
        found = [row for row in self.rows('eng') if ascii_norm(marker) in ascii_norm(row[0])]
        return found[0] if len(found) == 1 else None

    def button(self, label):
        def find():
            found = [row for row in self.rows() if label in normalized(row[0])]
            return found[0] if len(found) == 1 else None
        text,x,y,right,bottom = wait(find, 10)
        self.assert_focus()
        check(420 < (x+right)//2 < 860 and 0 < (y+bottom)//2 < 800)
        xdo('mousemove', str((x+right)//2), str((y+bottom)//2), 'click','1')
        time.sleep(.7)

    def close(self):
        keys(self, 'Escape')
        wait(lambda: not visible_ids('^' + CLIP_TITLE + '$'))
        self.editor.assert_focus()

    def search(self, query):
        # Reopening the installed overlay puts keyboard focus on its search entry.
        # The originating editor had already deactivated its input method.
        # A private search field need not create a new Fcitx input context.
        keys(self, 'ctrl+a', 'Delete')
        type_text(self, query)

    def require_closed(self):
        wait(lambda: not visible_ids('^' + CLIP_TITLE + '$'))
        self.editor.assert_focus()


def clip(gtk, electron):
    phase('clipboard_consent')
    gtk.activate()
    gtk.copy('BEFORE ALPHA')
    panel = Overlay(gtk)
    check(wait(lambda: panel.contains('开启历史')) and panel.marker_row('BEFORE ALPHA') is None)
    REPORT['clipboard_default_off'] = True
    phase('clipboard_enable')
    panel.button('开启历史')
    check(wait(lambda: panel.contains('清空历史')) and panel.marker_row('BEFORE ALPHA') is None)
    REPORT['clipboard_consent'] = True
    panel.close()
    phase('clipboard_capture')
    gtk.copy('CEDAR PATH')
    gtk.copy('FROST LAKE')
    panel = Overlay(gtk)
    wait(lambda: panel.marker_row('CEDAR PATH') and panel.marker_row('FROST LAKE'))
    REPORT['clipboard_text_captured'] = True
    phase('clipboard_search')
    panel.search('CEDAR')
    wait(lambda: panel.marker_row('CEDAR PATH') and not panel.marker_row('FROST LAKE'))
    REPORT['clipboard_search'] = True
    phase('clipboard_pin')
    # First Tab selects the matching row, second Tab its pin icon.
    keys(panel, 'Tab', 'Tab', 'space')
    panel.assert_focus()
    panel.close()
    gtk.copy('MAPLE HILL')
    panel = Overlay(gtk)
    def pinned():
        cedar, maple = panel.marker_row('CEDAR PATH'), panel.marker_row('MAPLE HILL')
        return cedar and maple and cedar[2] < maple[2]
    wait(pinned)
    REPORT['clipboard_pin'] = True
    proof(panel, 'clipboard')
    panel.close()
    phase('clipboard_password_transfer')
    gtk.copy('password synthetic alpha')
    # Confirm the synthetic password-shaped text really entered the clipboard,
    # using a second controlled fixture, before claiming history rejected it.
    electron.activate()
    electron.clear()
    keys(electron,'ctrl+v')
    electron.expect('password synthetic alpha')
    electron.clear()
    gtk.activate()
    phase('clipboard_password_filter')
    panel = Overlay(gtk)
    wait(lambda: panel.marker_row('CEDAR PATH') and not panel.marker_row('PASSWORD'))
    REPORT['clipboard_password_filtered'] = True
    panel.close()
    phase('clipboard_mime_transfer')
    # Act on the dedicated GTK fixture button, not the clipboard service.
    gtk.clear()
    keys(gtk, 'Tab', 'space')
    wait(lambda: gtk.state().get('mime_published') is True)
    time.sleep(2)
    keys(gtk, 'shift+Tab')
    gtk.expect('')
    phase('clipboard_mime_filter')
    panel = Overlay(gtk)
    wait(lambda: panel.marker_row('CEDAR PATH') and not panel.marker_row('VIOLET'))
    REPORT['clipboard_sensitive_mime_filtered'] = True
    panel.close()
    phase('clipboard_paste')
    electron.activate()
    electron.clear()
    panel = Overlay(electron)
    panel.search('CEDAR')
    wait(lambda: panel.marker_row('CEDAR PATH'))
    keys(panel, 'Return')
    panel.require_closed()
    keys(electron, 'ctrl+v')
    electron.expect('CEDAR PATH')
    REPORT['clipboard_cross_app_paste'] = True
    proof(electron, 'paste')
    phase('clipboard_clear')
    panel = Overlay(electron)
    panel.button('清空历史')
    wait(lambda: panel.contains('暂无记录') and not panel.marker_row('CEDAR PATH'))
    REPORT['clipboard_clear'] = True
    phase('clipboard_disable')
    panel.button('停用并清空')
    wait(lambda: panel.contains('开启历史'))
    panel.close()
    gtk.activate()
    gtk.copy('AFTER BIRCH')
    panel = Overlay(gtk)
    wait(lambda: panel.contains('开启历史'))
    panel.button('开启历史')
    wait(lambda: panel.contains('暂无记录') and not panel.marker_row('AFTER BIRCH'))
    panel.button('停用并清空')
    wait(lambda: panel.contains('开启历史'))
    panel.close()
    REPORT['clipboard_disabled_no_capture'] = True
    memory()


def main():
    global guard, X
    guard = runpy.run_path(str(ROOT / 'typing_guest.py'))
    sha = sys.argv[1]
    guard['identity'](sha)
    check(guard['session_ready']())
    os.umask(0o077)
    OUT.mkdir(mode=0o700)
    REPORT.update(source_commit=sha, product=guard['DMI'], offline=True, ordinary_before=True)
    from Xlib import display
    X = display.Display()
    check(output('xdotool', 'getdisplaygeometry') == '1280 800')
    phase('services')
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(TimeoutError()))
    try:
        memory()
        REPORT['gtk_im_environment'] = os.environ.get('GTK_IM_MODULE') == 'fcitx'
        REPORT['x11_im_environment'] = os.environ.get('XMODIFIERS') == '@im=fcitx'
        phase('engine_service')
        # Retain a diagnostic before opening a client. The installed daemon
        # may have no context yet, or become available when GTK takes focus.
        service_observation()
        REPORT['engine_before_context'] = REPORT['engine_state']
        REPORT['engine_before_context_exit'] = REPORT['engine_status_exit']
        REPORT['engine_before_context_bus'] = REPORT['engine_bus_owner']
        REPORT['engine_before_context_check'] = REPORT['engine_remote_check']
        phase('gtk_start')
        gtk = Editor('gtk',sha)
        phase('gtk_context')
        # Only require the real system service after the text widget is
        # focused. No direct daemon launch or environment repair is allowed.
        wait(service_observation, 30)
        REPORT['installed_engine'] = True
        ime(gtk)
        phase('electron_start')
        electron = Editor('electron',sha)
        phase('electron_sandbox')
        REPORT['electron_sandbox'] = electron_sandbox(electron)
        ime(electron)
        clip(gtk,electron)
        stop(electron.proc)
        stop(gtk.proc)
        phase('browser_start')
        browser = Editor('browser',sha)
        ime(browser)
        stop(browser.proc)
        REPORT['ordinary_after'] = bool(guard['session_ready']())
        check(REPORT['ordinary_after'])
        REPORT['passed'] = True
        phase('passed')
    except Exception as error:
        REPORT['exception_type'] = type(error).__name__
        for editor in EDITORS:
            editor.electron_diagnostic()
        service_observation()
        phase(REPORT['phase'])
    finally:
        # A failed test may leave the shell overlay open. Only dismiss the
        # positively identified, focused shell window; never type into a different app.
        try:
            ids = visible_ids('^' + CLIP_TITLE + '$')
            if len(ids) == 1 and focused(ids[0]):
                overlay = object.__new__(Overlay)
                overlay.wid = ids[0]
                keys(overlay,'Escape')
        except Exception:
            pass
        for child in reversed(PROCESS):
            stop(child)
        for editor in EDITORS:
            if editor.stderr is not None:
                editor.stderr.close()
        X.close()
    return 0 if REPORT['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
