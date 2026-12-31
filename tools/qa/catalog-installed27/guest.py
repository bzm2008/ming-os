"""Ordinary installed Ming Store user, in a disconnected disposable KVM only."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import socket
import struct
import subprocess
import sys
import time

ROOT = Path('/usr/local/lib/ming-qa-catalog-installed')
PROBE = ROOT / 'guest.py'
STORE = '/usr/local/bin/ming-store'
CONTROL = '/usr/local/sbin/ming-store-control'
HOME = Path('/home/mingtester')
WIRE = '/run/ming-qa-catalog-installed/events'
CATALOG = Path('/usr/share/ming-os/store/catalog/debian-apt.json')
JOURNAL = HOME / '.local/state/ming-os/store/transactions.jsonl'
MARKER = HOME / 'catalog-qa-fixture.txt'
CONTENT = b'Ming installed catalog synthetic document\n'
PHASES = ('install', 'remove')
ORDERS = {'install': ('session', 'detail', 'authorization', 'transaction', 'first-window', 'reopened', 'done'),
          'remove': ('session', 'detail', 'cold-reopened', 'authorization', 'transaction', 'done')}
ERRORS = ('identity', 'fixture', 'catalog', 'candidate', 'cache', 'apt-plan', 'dependency-dialog', 'session-invalid', 'detail-timeout',
          'request', 'agent', 'message', 'focus-lost', 'authorization-timeout', 'transaction-timeout', 'transaction-failed',
          'readback', 'package-state', 'entry', 'window', 'normal-exit', 'capture', 'apt-origin', 'no-candidate',
          'blender-focus', 'blender-setup', 'blender-view-initial', 'blender-view-return', 'blender-binary', 'blender-console',
          'blender-model', 'blender-reopen', 'unexpected')

sys.path.insert(0, str(Path(__file__).resolve().parent))
from selection import (APPS, catalog_entry, dynamic_candidate_matches, exact_cached_preview,
                       exact_package_status, matching_transaction, require, steam_preflight)


def result(phase):
    return HOME / '.cache' / ('ming-catalog-installed-' + phase + '.json')


def guarded(build, package):
    uid = os.getuid()
    dmi = Path('/sys/class/dmi/id')
    require(__debug__ and sys.flags.isolated and sys.platform == 'linux' and Path(__file__).resolve() == PROBE
            and uid == os.geteuid() and 1000 <= uid < 60000 and pwd.getpwuid(uid).pw_name == 'mingtester'
            and Path(pwd.getpwuid(uid).pw_dir) == HOME and not Path('/run/live').exists()
            and (dmi / 'sys_vendor').read_text().strip() == 'QEMU'
            and (dmi / 'product_name').read_text().strip() == 'MingQACatalogInstalled'
            and set(os.listdir('/sys/class/net')) == {'lo'}, 'identity')
    phase = (dmi / 'product_version').read_text().strip()
    receipt = json.loads(Path('/etc/ming-os-build.json').read_bytes())
    manifest = ROOT / 'plan.json'
    require(manifest.resolve() == manifest and manifest.stat().st_uid == 0 and not manifest.stat().st_mode & 0o022,
            'fixture')
    plan = json.loads(manifest.read_bytes())
    model_mode = (receipt['version'] == '27.0.1' and build == '2701-release-5669ed59e2f3-20261231T110035Z'
                  and receipt['source_commit'] == '5669ed59e2f33d0004cc076e3dfb1892e824be9c'
                  and package == 'blender' and plan['version'] == '4.3.2+dfsg-2'
                  and plan.get('blender_use_demo') is True)
    require(phase in PHASES and package in APPS and plan['app'] == package and build == receipt['build_id']
            and (model_mode or (receipt['version'] == '27.0.0' and 'blender_use_demo' not in plan))
            and receipt['profile'] == 'release-candidate'
            and receipt['architecture'] == 'amd64' and receipt['release_eligible'] is True
            and receipt['xiahai_included'] is False and not os.path.lexists(result(phase)), 'identity')
    return phase, plan


def relay(build, package):
    expected = [b'/usr/bin/python3', b'-IB', bytes(PROBE), build.encode(), package.encode(), b'']
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        channel.bind(WIRE)
        channel.settimeout(450)
        sender = None
        order = ORDERS[phase]
        for index in range(len(order)):
            payload, meta, flags, _ = channel.recvmsg(64, socket.CMSG_SPACE(12))
            require(not flags and len(meta) == 1, 'fixture')
            level, kind, raw = meta[0]
            require(level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS, 'fixture')
            pid, uid, _gid = struct.unpack('iII', raw)
            require(uid == os.getuid() and sender in (None, pid) and pid > 1
                    and Path('/proc/%d/cmdline' % pid).read_bytes().split(b'\0') == expected, 'fixture')
            sender = pid
            value = payload.decode('ascii')
            require(value == order[index] or value in ERRORS, 'fixture')
            print('MING_CATALOG_INSTALLED:' + value + ';', flush=True)
            if value == 'done' or value in ERRORS:
                return


def mark(value):
    require(value in ORDERS[phase] + ERRORS, 'fixture')
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.sendto(value.encode('ascii'), WIRE)


def marker():
    return (MARKER.resolve() == MARKER and MARKER.is_file() and MARKER.stat().st_uid == os.getuid()
            and MARKER.stat().st_mode & 0o777 == 0o600 and MARKER.read_bytes() == CONTENT)


def state():
    if not plan.get('blender_use_demo'):
        return check['package_state'](plan['app'])
    # dpkg can retain an explicit "unknown ok not-installed" row without
    # version/arch after removing an app with no conffiles. Do not apply
    # the older installed-only parser or strip away the empty fields.
    app = plan['app']
    result = subprocess.run(['/usr/bin/dpkg-query', '-W',
                             '-f=${Package}\t${Status}\t${Version}\t${Architecture}\n', app],
                            timeout=8, env=dict(os.environ, LC_ALL='C'), stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, universal_newlines=True, check=False)
    return exact_package_status(app, result.returncode, result.stdout)


def desired(installed):
    return {'installed': False} if not installed else dict(installed=True, architecture=plan['architecture'], version=plan['version'])


def preflight():
    require(CATALOG.resolve() == CATALOG and CATALOG.stat().st_uid == 0 and not CATALOG.stat().st_mode & 0o022, 'catalog')
    observed = catalog_entry(json.loads(CATALOG.read_bytes()), plan['app'])
    require(all(plan[key] == value for key, value in observed.items()), 'catalog')
    if plan.get('dynamic_appstream'):
        core_path = Path('/usr/local/lib/ming-os/ming-store-core.py')
        require(core_path.is_file() and core_path.resolve() == core_path and core_path.stat().st_uid == 0
                and not core_path.stat().st_mode & 0o022, 'catalog')
        # This is the installed product's real provider. Its actual .resolve
        # checks trusted Debian-main source and the candidate version; never
        # inject a synthetic AppStream row or modify sources.
        core = runpy.run_path(str(core_path))
        provider = core['DebianAptProvider'](CATALOG.parent)
        item = provider.get(plan['app'])
        resolved = provider.resolve(plan['app'])
        require(dynamic_candidate_matches(plan, item, resolved), 'apt-origin')
        data['dynamic_appstream_verified'] = True
        if phase == 'install':
            def foreign():
                value = subprocess.run(['/usr/bin/dpkg', '--print-foreign-architectures'],
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                       timeout=10, check=True, universal_newlines=True)
                return tuple(value.stdout.splitlines())
            data['steam_preflight'] = steam_preflight(provider, foreign, core['ProviderUnavailable'])
    require(state() == desired(phase == 'remove') and not check['vendor_processes'](plan['app']), 'candidate')
    require(not check['run']('dpkg', '--audit'), 'readback')
    if phase == 'install':
        cache_flags = {}
        helpers['cache_preflight'](cache_flags, plan['archives'])
        data['cache_verified'] = cache_flags['cache_verified']
        data['cache_count'] = cache_flags['cache_count']
        args = ['--no-remove', '--no-install-recommends', 'install', plan['app'] + '=' + plan['version']]
    else:
        args = ['--no-auto-remove', 'remove', plan['app']]
    sim = subprocess.run(['/usr/bin/apt-get', '-s', '--no-download', *args], timeout=30,
                         env=dict(os.environ, LC_ALL='C'), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         universal_newlines=True)
    require(sim.returncode == 0, 'apt-plan')
    if phase == 'install':
        expected = {row['package']: row['version'] for row in plan['archives']}
        require(helpers['cache_plan'](sim.stdout, expected), 'apt-plan')
    else:
        require(helpers['apt_plan'](sim.stdout, plan['app'], plan['version'], True), 'apt-plan')
    data['plan_exact'] = True


def matching_request():
    uid = os.getuid()
    runtime = Path('/run/user') / str(uid)
    require(os.environ.get('XDG_RUNTIME_DIR') == str(runtime), 'request')
    paths = list((runtime / 'ming-os/store/requests').glob('*.json'))
    if len(paths) != 1:
        return False
    path, = paths
    if (not path.is_file() or path.resolve() != path or path.stat().st_uid != uid or path.stat().st_mode & 0o077
            or not re.fullmatch('[a-f0-9]{32}', path.stem) or not 0 < path.stat().st_size < 16384):
        return False
    obj = json.loads(path.read_bytes())
    return (matching_transaction(obj, plan, phase, uid, path.stem)
            and (phase != 'remove' or state() == desired(True))
            and helpers['owned_pkexec']([CONTROL, phase, path.stem]))


def journal():
    if not JOURNAL.is_file() or JOURNAL.resolve() != JOURNAL or JOURNAL.stat().st_uid != os.getuid():
        return False
    require(JOURNAL.stat().st_size < 1024**2, 'readback')
    rows = [json.loads(line) for line in JOURNAL.read_bytes().splitlines() if line]
    hits = [r for r in rows if r.get('provider') == 'debian-apt' and r.get('app_id') == plan['app'] and r.get('action') == phase]
    if hits and any(r.get('ok') is not True or r.get('state') != 'succeeded' for r in hits):
        raise RuntimeError('transaction-failed')
    return len(hits) == 1


def capture(label):
    require(not owner['focused_agent'](), 'capture')
    target = HOME / '.cache' / ('ming-catalog-installed-' + label + '.png')
    require(not os.path.lexists(target), 'capture')
    check['run']('scrot', str(target))
    require(target.is_file(), 'capture')
    return hashlib.sha256(target.read_bytes()).hexdigest()


class Launch:
    """Allow GTK's real button animation, idle handlers and Gio launch to run."""
    def __init__(self, button, label):
        package = plan['app']
        desktop = Path('/usr/share/applications') / plan['desktop']
        owned = set(check['run']('dpkg-query', '-L', package).splitlines())
        info = Gio.DesktopAppInfo.new_from_filename(str(desktop))
        require(info and info.should_show() and desktop.resolve() == desktop and str(desktop) in owned
                and desktop.stat().st_uid == 0 and not desktop.stat().st_mode & 0o022
                and not owner['focused_agent'](), 'entry')
        self.probe = WindowProbe(owned)
        if plan.get('blender_use_demo') and label == 'cold-reopened':
            from blender_usage import reopen_model
            # A failed viewport witness must not prevent the independent
            # uninstall trial. Read only the same closed, owner-only QA
            # receipt and never infer a model save from path existence.
            first = result('install')
            require(first.is_file() and first.resolve() == first and first.stat().st_uid == os.getuid()
                    and 0 < first.stat().st_size < 16384, 'fixture')
            before = json.loads(first.read_bytes())
            if (before.get('phase'), before.get('app'), before.get('outcome')) == ('install', 'blender', 'done'):
                if 'blender_model_saved' in before:
                    try:
                        model = reopen_model(owned)
                        require(model == before['blender_model_saved'], 'blender-reopen')
                        data['blender_model_reopened'] = model
                    except (RuntimeError, OSError, subprocess.SubprocessError):
                        data['blender_witness_failure'] = 'blender-reopen'
        require(not self.probe.processes(), 'entry')
        self.label, self.started = label, time.monotonic()
        self.stable = None
        self.closing = False
        self.window_record = None
        self.counts = {}
        ui['activate'](button)

    def fail(self, reason):
        data['launch_failure'] = dict(self.counts, label=self.label, reason=reason)
        if not owner['focused_agent']():
            data['launch_failure']['screenshot_sha256'] = capture(self.label + '-failure')
        self.probe.close()
        raise RuntimeError(reason)

    def step(self):
        observed, self.counts = self.probe.sample()
        if owner['focused_agent']():
            self.fail('window')
        now = time.monotonic()
        if self.closing:
            if not self.probe.processes() and not self.counts['owned_mapped_windows']:
                data[self.label] = dict(self.window_record, normal_exit=True)
                self.probe.close()
                mark(self.label)
                return True
            if now - self.closing > 15:
                data[self.label] = dict(self.window_record, normal_exit=False)
                self.fail('normal-exit')
            return False
        if now - self.started > 40:
            self.fail('window')
        if observed != self.stable:
            self.stable = observed
            self.stable_since = now
        if observed is None or now - self.stable_since < 4:
            return False
        pid, wid, size, method = observed
        check['run']('wmctrl', '-ia', hex(wid))
        if check['run']('xdotool', 'getactivewindow') != str(wid):
            return False
        if plan.get('blender_use_demo') and self.label == 'first-window':
            from blender_usage import draw_model

            def active():
                current, _ = self.probe.sample()
                return (not owner['focused_agent']() and current is not None
                        and current[:2] == (pid, wid) and check['run']('xdotool', 'getactivewindow') == str(wid))

            try:
                data['blender_model_saved'] = draw_model(
                    wid, active, on_saved=lambda value: data.update(blender_model_saved=value))
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                if not active():
                    self.fail('window')
                reason = str(exc)
                data['blender_witness_failure'] = reason if reason in ERRORS and reason.startswith('blender-') else 'unexpected'
                data['blender_witness_failure_image'] = capture('blender-witness-failure')
        self.window_record = dict(visible=True, size=list(size), window_ms=int((self.stable_since-self.started)*1000),
                                  attribution=method, screenshot_sha256=capture(self.label))
        check['run']('wmctrl', '-ic', hex(wid))
        self.closing = time.monotonic()
        return False


def finish(code):
    code = code if code in ERRORS + ('done',) else 'unexpected'
    with result(phase).open('x') as stream:
        json.dump(dict(data, outcome=code), stream)
        stream.flush()
        os.fsync(stream.fileno())
    mark(code)
    time.sleep(.6)
    os._exit(0 if code == 'done' else 1)


class Session:
    def __init__(self):
        self.bus = owner['connect']()
        require(owner['session'](self.bus)[1] is False and HOME == Path.home() == HOME.resolve()
                and not owner['focused_agent'](), 'session-invalid')
        if phase == 'install':
            require(not os.path.lexists(MARKER), 'fixture')
            with os.fdopen(os.open(MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stream:
                stream.write(CONTENT)
        require(marker(), 'fixture')
        mark('session')
        preflight()
        self.dependency_summary = self.dependency_lines = None
        if phase == 'install':
            self.check_proposal()
        self.step = 'detail'
        self.started = time.monotonic()
        self.reason = 'detail-timeout'
        self.search = False
        self.detail = False
        self.raised = 0
        self.launcher = None
        self.pending_launch = None

    def check_proposal(self):
        policy = runpy.run_path('/usr/local/lib/ming-os/ming_install_review.py')
        preview = runpy.run_path('/usr/local/lib/ming-os/ming_apt_plan.py')['preview']
        expected = preview(plan['app'] + '=' + plan['version'], plan['app'], plan['version'])
        require(exact_cached_preview(plan, expected), 'apt-plan')
        packet = policy['confirm_packet'](expected)
        self.dependency_summary = policy['summary'](packet)
        self.dependency_lines = policy['detail_lines'](packet)
        data['dependency_count'] = len(packet['dependencies'])
        data['expected_plan_digest'] = expected['digest']

    def confirm_supplement(self):
        dialogs = [w for w in Gtk.Window.list_toplevels()
                   if isinstance(w, Adw.MessageDialog) and w.get_mapped()]
        if not dialogs:
            return False
        require(len(dialogs) == 1 and phase == 'install' and self.dependency_lines, 'dependency-dialog')
        dialog = dialogs[0]
        if not dialog.is_active() or data.get('dependency_accepted'):
            return True
        require(not owner['focused_agent']() and dialog.get_heading() == '补齐依赖并继续安装？'
                and dialog.get_close_response() == 'cancel' and dialog.get_default_response() == 'cancel'
                and dialog.get_body() == self.dependency_summary
                and ui['labels'](dialog.get_extra_child()) == [self.dependency_lines]
                and not matching_request() and state() == desired(False) and marker()
                and owner['session'](self.bus)[1] is False, 'dependency-dialog')
        accept = ui['button'](dialog, '补齐依赖并安装')
        require(accept and ui['button'](dialog,'取消'), 'dependency-dialog')
        data['dependency_sha256'] = capture('install-dependencies')
        data['dependency_accepted'] = True
        ui['activate'](accept)
        return True

    def detail_button(self, main):
        if not self.search:
            boxes = [w for w in ui['mapped'](main) if isinstance(w, Gtk.SearchEntry)]
            if len(boxes) == 1:
                boxes[0].set_text(plan['app'])
                self.search = True
            return None
        labels = ui['labels'](main)
        if not self.detail:
            # Installed shortcut rows expose Open. Remove is intentionally
            # available only after entering the genuine application detail.
            named = [w for w in ui['mapped'](main) if isinstance(w, Gtk.Button)
                     and w.has_css_class('store-shortcut') and any(
                         title == plan['name'] or title.startswith(plan['name'] + '（') and title.endswith('）')
                         for title in ui['labels'](w))]
            cards = [w for w in named if ui['button'](w.get_parent(), '安装' if phase == 'install' else '打开')]
            data['search_named_cards'] = len(named)
            data['search_available_cards'] = len(cards)
            if len(cards) == 1:
                ui['activate'](cards[0])
                self.detail = True
            return None
        text = '\n'.join(labels)
        data['detail_identity_visible'] = all(s in text for s in (plan['name'], plan['app'], 'Debian', plan['version'], 'Linux 原生'))
        if data['detail_identity_visible']:
            return ui['button'](main, '安装' if phase == 'install' else '卸载')
        return None

    def challenge(self, age):
        if self.confirm_supplement():
            return
        self.reason = 'request'
        if not matching_request():
            return
        require(not self.dependency_lines or data.get('dependency_accepted') is True, 'dependency-dialog')
        self.reason = 'agent'
        if not owner['focused_agent']():
            if self.raised < 3 and age > self.raised * 3 + 1:
                ui['focus_verified_agent']()
                self.raised += 1
            return
        message = helpers['prompt_message']('remove')  # shared exact store.manage policy
        self.reason = 'message'
        if owner['inspect_prompt'](message) != 'ready':
            ui['entry_detail']()
            return
        require(owner['session'](self.bus)[1] is False and matching_request() and owner['focused_agent']()
                and owner['inspect_prompt'](message) == 'ready' and not check['vendor_processes'](plan['app']), 'agent')
        self.step, self.started, self.reason = 'transaction', time.monotonic(), 'transaction-timeout'
        mark('authorization')

    def readback(self, main, age):
        # The relay authorizes one fixed input only; do not inspect the entry
        # or capture the screen while the password prompt is active.
        if age < 2.9:
            require(owner['focused_agent'](), 'focus-lost')
            return
        if owner['focused_agent']():
            require(age < 18, 'authorization-timeout')
            return
        if not journal():
            return
        labels = ui['labels'](main)
        completed = '已安装 · ' + plan['version'] if phase == 'install' else '已卸载'
        if completed not in labels:
            return
        require(state() == desired(phase == 'install') and not check['run']('dpkg', '--audit')
                and marker(), 'readback')
        data.update(authenticated=True, store_journal=True, package_readback=True, marker_retained=True)
        mark('transaction')
        if phase == 'install':
            self.schedule_launch('first-window')
        else:
            require(not (Path('/usr/share/applications') / plan['desktop']).exists(), 'readback')
            finish('done')

    def schedule_launch(self, label):
        self.step, self.started, self.reason = 'launch', time.monotonic(), 'window'
        self.pending_launch = label
        self.launcher = None

    def advance_launch(self, main):
        if self.launcher is None:
            if main and not main.is_active() and not owner['focused_agent']():
                main.present()
            if main and main.is_active():
                self.launcher = Launch(ui['button'](main, '打开'), self.pending_launch)
                self.started = time.monotonic()
            return
        if not self.launcher.step():
            return
        label = self.pending_launch
        self.launcher = None
        if label == 'first-window':
            self.schedule_launch('reopened')
        elif label == 'reopened':
            finish('done')
        else:
            self.step, self.started, self.reason = 'remove-ready', time.monotonic(), 'detail-timeout'

    def tick(self):
        try:
            age = time.monotonic() - self.started
            require(age < (255 if self.step == 'transaction' else 65), self.reason)
            main = next((w for w in Gtk.Window.list_toplevels() if w.get_mapped()
                         and isinstance(w, Adw.ApplicationWindow)), None)
            if self.step == 'detail':
                if not main or not main.is_active():
                    return True
                button = self.detail_button(main)
                if button:
                    require(not owner['focused_agent'](), 'agent')
                    data['detail_verified'] = True
                    data['detail_sha256'] = capture(phase + '-detail')
                    mark('detail')
                    if phase == 'remove':
                        self.schedule_launch('cold-reopened')
                    else:
                        self.step, self.started, self.reason = 'prompt', time.monotonic(), 'request'
                        ui['activate'](button)
            elif self.step == 'launch':
                self.advance_launch(main)
            elif self.step == 'remove-ready':
                if main and not main.is_active() and not owner['focused_agent']():
                    main.present()
                if main and main.is_active():
                    button = self.detail_button(main)
                    if button:
                        self.step, self.started, self.reason = 'prompt', time.monotonic(), 'request'
                        ui['activate'](button)
            elif self.step == 'prompt':
                self.challenge(age)
            else:
                self.readback(main, age)
            return True
        except Exception as exc:
            if type(exc) is RuntimeError and str(exc) == 'detail-timeout' and not owner['focused_agent']():
                data['detail_failure_sha256'] = capture(phase + '-detail-failure')
            # Only fixed source locations, not paths/text/arguments or vendor
            # information. Keep unexpected races separate from app failures.
            trace = exc.__traceback__
            while trace is not None:
                location = trace.tb_frame.f_code
                if location.co_filename == str(PROBE):
                    data['probe_failure_line'] = trace.tb_lineno
                    data['probe_failure_class'] = type(exc).__name__
                trace = trace.tb_next
            finish(str(exc) if type(exc) is RuntimeError else 'unexpected')


if __name__ == '__main__':
    build, package = sys.argv[1:3]
    phase, plan = guarded(build, package)
    if sys.argv[3:] == ['relay']:
        relay(build, package)
        raise SystemExit(0)
    require(len(sys.argv) == 3, 'identity')
    data = {'phase': phase, 'app': package, 'offline': True,
            'ordinary_path_has_usr_games': '/usr/games' in os.environ.get('PATH', '').split(os.pathsep)}
    try:
        import gi
        gi.require_version('Gtk', '4.0')
        gi.require_version('Adw', '1')
        gi.require_version('Atspi', '2.0')
        from gi.repository import Gtk, Adw, Gio, GLib, Atspi
        from window_probe import WindowProbe
        owner = runpy.run_path(str(ROOT / 'owner_guest.py'))
        driver = runpy.run_path(str(ROOT / 'fixture_user.py'))
        check = driver['CHECK']
        check['OWNED_EXECUTABLE_PACKAGES'][package] = package
        helpers = runpy.run_path(str(ROOT / 'domestic_guest.py'))
        ui = runpy.run_path(str(ROOT / 'vendor_guest.py'), init_globals={'Gtk': Gtk, 'Atspi': Atspi, 'owner': owner, 'check': check})
        Atspi.init()
        time.sleep(5)
        session = Session()
        GLib.timeout_add(230, session.tick)
        sys.argv = [STORE, '--search=' + package]
        runpy.run_path(STORE, run_name='__main__')
    except Exception as exc:
        finish(str(exc) if type(exc) is RuntimeError else 'unexpected')
