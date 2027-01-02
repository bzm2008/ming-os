"""Bind a second installed login and collect only fixed desktop QA evidence."""
import hashlib
import io
import json
import os
from pathlib import Path
import traceback
import time

from PIL import Image
from interaction_gui import empty_lock, move
import run
from update_fixture import appliance, require

HERE = Path(__file__).resolve().parent
FIXTURE = '/usr/lib/ming-os/qa-2702-session'
AUTOSTART = '/etc/xdg/autostart/ming-qa-2702-session.desktop'
GUEST_OUTPUT = '/home/ming/.cache/ming-qa-2702-session'
READY_POINT = (619, 647)  # matched by the guest's bounded X11 readiness check


def exit_evidence(g):
    """Read only counters, from this powered-down throwaway user's private filesystem."""
    base = "/home/ming/.local/state/ming"
    crash = base + "/crash"
    result = dict(observed=False)
    if not g.is_dir(crash):
        return result
    require(g.realpath(crash) == crash, "unexpected crash state path")
    names = g.ls(crash)
    result.update(observed=True, marker="running.marker" in names,
                  shell_logs=sum(n.startswith("shell-") and n.endswith(".log") for n in names))
    # Export only counts of our six fixed, non-personal shutdown events.
    fields = ('started', 'cleared', 'clear-failed', 'delay-acquired', 'delay-prepare', 'delay-unavailable')
    result['lifecycle'] = {key:0 for key in fields}
    for name in names:
        if not name.startswith("shell-") or not name.endswith(".log"):
            continue
        file = crash + "/" + name
        require(g.realpath(file)==file and g.is_file(file), "not a regular runtime log")
        if g.filesize(file) > 65536:
            continue
        lines = g.read_file(file).splitlines()
        for key in fields:
            result['lifecycle'][key] += lines.count(("ming-shell shutdown: "+key).encode("ascii"))
    path = base + "/notifications.jsonl"
    count = 0
    if g.is_file(path):
        require(g.realpath(path)==path and g.filesize(path)<1024**2, "unexpected history file")
        for line in g.read_file(path).splitlines():
            item = json.loads(line)
            if any("上次 Ming 桌面没有正常关闭" in str(item.get(k,"")) for k in ("summary","body")):
                count += 1
    result["shutdown_warning_count"] = count
    return result


def prepare(vm, summary):
    sha = vm.report['build']['source_commit']
    payload = {
        FIXTURE + '/runner.py': (HERE / 'session_guest.py').read_bytes(),
        FIXTURE + '/dock.py': (HERE.parent / 'dock2702/installed.py').read_bytes(),
        FIXTURE + '/notify.py': (HERE.parent / 'notify2702/installed.py').read_bytes(),
        FIXTURE + '/notify_policy.py': (HERE.parent / 'notify2702/policy_installed.py').read_bytes(),
        AUTOSTART: (f'[Desktop Entry]\nType=Application\nName=Offline desktop QA\n'
                    f'OnlyShowIn=Ming;\nExec=/usr/bin/python3 -IB {FIXTURE}/runner.py {sha}\n').encode(),
    }
    with appliance(vm, False) as (g, build):
        summary["after_menu_poweroff"] = exit_evidence(g)
        require(build == vm.report['build'] and build['version'] in ('27.0.2','27.0.3')
                and not g.exists(FIXTURE) and not g.is_symlink(FIXTURE)
                and not g.exists(GUEST_OUTPUT) and not g.is_symlink(GUEST_OUTPUT),
                'unexpected fixture or build')
        g.mkdir(FIXTURE)
        g.chmod(0o755, FIXTURE)
        for path, data in payload.items():
            require(not g.exists(path) and not g.is_symlink(path), 'unexpected fixture file')
            g.write(path, data)
            g.chmod(0o644, path)


def read(g, path, max_size):
    if not g.exists(path) and not g.is_symlink(path):
        return None
    require(g.is_file(path) and g.realpath(path) == path and 0 < g.filesize(path) <= max_size,
            'unsafe evidence file')
    stat = g.statns(path)
    require(stat['st_uid'] == 1000 and stat['st_nlink'] == 1 and stat['st_mode'] & 0o777 == 0o600,
            'unexpected evidence ownership')
    return g.read_file(path)


def record(g, prefix, name, out, dimensions):
    data = read(g, f'{GUEST_OUTPUT}/{prefix}/{name}', 5 * 1024**2)
    if data is None:
        return None
    with Image.open(io.BytesIO(data)) as image:
        require(image.format == 'PNG' and image.mode == 'RGB' and dimensions(image.size)
                and not image.info, 'unexpected evidence image')
        image.load()
    (out / f'session-{prefix}-{name}').write_bytes(data)
    return hashlib.sha256(data).hexdigest()



def collect_actions(g, vm, prefix):
    raw = read(g, f'{GUEST_OUTPUT}/{prefix}/action-diagnostic.json', 4096)
    if raw is None:
        return
    actions = json.loads(raw)
    require(isinstance(actions, list) and len(actions) <= 12, 'unexpected action diagnostic')
    for action in actions:
        require(set(action) <= {'method', 'count', 'canonical_clicks', 'canonical_activates',
                                'localized_matches', 'rect'} and action['method'] in
                ('unavailable', 'atspi-click', 'atspi-activate', 'atspi-localized', 'x11-bounded-pointer')
                and all(type(action.get(key)) is int and 0 <= action[key] <= 32 for key in
                        ('count', 'canonical_clicks', 'canonical_activates', 'localized_matches')),
                'unexpected action diagnostics')
        if 'rect' in action:
            rect = action['rect']
            require(len(rect) == 4 and all(type(value) is int for value in rect), 'unexpected action bounds')
            x, y, w, h = rect
            require(0 <= x < x + w <= 1280 and 0 <= y < y + h <= 800 and
                    8 <= w <= 550 and 8 <= h <= 160, 'unexpected action bounds')
    (vm.out / f'session-{prefix}-action-diagnostic.json').write_text(json.dumps(actions, indent=2))

def collect(vm, summary):
    with appliance(vm, True) as (g, build):
        require(build == vm.report['build'], 'wrong installed build')
        summary["after_policy_poweroff"] = exit_evidence(g)
        before, after = summary["after_menu_poweroff"], summary["after_policy_poweroff"]
        summary["clean_menu_exit"] = (before.get("observed") and not before["marker"]
            and before["shell_logs"] >= 1 and after.get("observed")
            and after["shutdown_warning_count"] == before["shutdown_warning_count"] == 0)
        raw = read(g, GUEST_OUTPUT + '/session.json', 4096)
        require(raw is not None, 'no one-shot runner result')
        guest = json.loads(raw)
        require(set(guest) <= {'source_commit', 'state', 'passed', 'probes', 'missing', 'error', 'capabilities'}
                and guest['source_commit'] == build['source_commit']
                and guest['state'] in ('complete', 'missing-dependencies', 'runner-error')
                and type(guest['passed']) is bool and set(guest['probes']) <= {'dock', 'notify', 'notify_policy'},
                'unexpected runner report')
        for probe in guest['probes'].values():
            require(set(probe) <= {'status', 'returncode', 'line'}
                    and probe['status'] in ('passed', 'failed', 'timeout')
                    and len(probe['line']) <= 4 and all(type(n) is int and 0 < n < 1000 for n in probe['line'])
                    and ('returncode' not in probe or type(probe['returncode']) is int), 'unexpected probe report')
        if 'missing' in guest:
            require(isinstance(guest['missing'], list) and set(guest['missing']) <=
                    {'PIL', 'Xlib', 'dbus', 'notify-send'}, 'unknown dependency')
        if 'error' in guest:
            require(type(guest['error']) is str and guest['error'].isidentifier() and len(guest['error']) < 60,
                    'unknown error tag')
        if build["version"] == "27.0.3":
            flags = guest.get("capabilities", {})
            require(type(flags) is dict and set(flags) == {"local_seat", "private_layout_unreadable",
                    "public_ab", "status_service", "firewall", "no_site_pin", "no_recovery_listener"}
                    and all(type(v) is bool for v in flags.values()), "missing or unsafe capability record")
            summary["capabilities"] = flags
        summary['guest'] = guest
        # Copy only these fixed names. There is no recursive export, user-data
        # export, guest serial or journal collection from the second login.
        dock_hashes = {}
        for name in ('rest.png', 'hover.png', 'returned.png', 'transition.png'):
            if name == 'transition.png':
                dims = lambda size: size == (50, 60)
            else:
                dims = lambda size: 240 <= size[0] <= 850 and size[1] == 60
            digest = record(g, 'dock', name, vm.out, dims)
            if digest:
                dock_hashes[name] = digest
        notify_digest = record(g, 'notify', 'installed-notification.png', vm.out,
                               lambda size: size == (1280, 800))
        raw = read(g, GUEST_OUTPUT + '/dock/result.json', 65536)
        dock_ok = False
        if raw is not None:
            dock = json.loads(raw)
            require(dock.get('source_commit') == build['source_commit'] and dock.get('files') == dock_hashes,
                    'Dock evidence identity mismatch')
            # All fields originate from the fixed, checksummed guest probe;
            # rejected or partial pixel measurements remain diagnostics.
            require(set(dock) <= {'accepted', 'installed_vm', 'memory_kib', 'source_commit', 'mode',
                                 'clicks', 'settings_changed', 'surface', 'shell_pid', 'screen', 'trials',
                                 'terminal_center', 'rest_px', 'intermediate_ms', 'intermediate_px',
                                 'stationary_surface', 'hover_px', 'returned_px', 'files'}, 'unknown Dock fields')
            (vm.out / 'session-dock-result.json').write_text(json.dumps(dock, indent=2))
            dock_ok = (dock.get('accepted') is True and dock.get('installed_vm') is True
                       and dock.get('mode') == 'split' and dock.get('clicks') is False
                       and dock.get('settings_changed') is False and dock.get('stationary_surface') is True
                       and set(dock_hashes) == {'rest.png', 'hover.png', 'returned.png', 'transition.png'})
        collect_actions(g, vm, 'notify')
        raw = read(g, GUEST_OUTPUT + '/notify/installed-notification.json', 4096)
        notify_ok = False
        if raw is not None:
            notify = json.loads(raw)
            require(type(notify.get('shell_pid')) is int and notify['shell_pid'] > 0, 'unknown shell owner')
            expected = dict(installed_vm=True, verified=True, client='notify-send', callback='verified',
                            history_before_unread=True, history_after_unread=False, close_reason=2,
                            desktop=[1280, 800], shell_pid=notify['shell_pid'],
                            locked_session_tested=False, dnd_tested=False)
            require(notify == expected and notify_digest, 'invalid notification evidence')
            (vm.out / 'session-notify-result.json').write_text(json.dumps(notify, indent=2))
            notify_ok = True
        summary.update(dock_accepted=dock_ok, notification_accepted=notify_ok)
        policy_ok = collect_policy(g, vm, summary)
        require(all(summary.get("capabilities", {}).values()), "active seat or default boot policy failed")
        require(guest['passed'] is True and guest['state'] == 'complete'
                and set(guest['probes']) == {'dock', 'notify', 'notify_policy'}
                and all(row['status'] == 'passed' and row.get('returncode') == 0
                        for row in guest['probes'].values())
                and dock_ok and notify_ok and policy_ok and summary['clean_menu_exit'], 'desktop acceptance incomplete')


POLICY_FILES = ('dnd-baseline.png', 'dnd-control.png', 'dnd-history.png', 'dnd-restored.png',
                'locked-before.png', 'locked-after.png')
DND_FLAGS = ('normal_popup_seen', 'dnd_enabled_by_ui', 'dnd_history_seen',
             'dnd_history_action_closed', 'app_icon_readback', 'dnd_disabled_by_ui',
             'normal_popup_restored')
LOCK_FLAGS = ('native_lock_observed', 'lock_history_normal', 'lock_history_critical',
              'lock_region_unchanged')


def collect_policy(g, vm, summary):
    summary.update(dnd_accepted=False, locked_session_accepted=False)
    collect_actions(g, vm, 'notify_policy')
    raw = read(g, GUEST_OUTPUT + '/notify_policy/result.json', 4096)
    if raw is None:
        return False
    policy = json.loads(raw)
    require(set(policy) <= {'source_commit', 'dnd_accepted', 'lock_accepted', 'files',
                            'dnd_hidden_samples', 'lock_hidden_samples', 'dnd_unexpected_maps', 'lock_unexpected_maps',
                            *DND_FLAGS, *LOCK_FLAGS}
            and policy['source_commit'] == vm.report['build']['source_commit']
            and all(type(policy[key]) is bool for key in ('dnd_accepted', 'lock_accepted'))
            and all(policy.get(key) in (None, True) for key in (*DND_FLAGS, *LOCK_FLAGS)),
            'unexpected policy report')
    hashes = {}
    for name in POLICY_FILES:
        digest = record(g, 'notify_policy', name, vm.out, lambda size: size == (1280, 800))
        if digest:
            hashes[name] = digest
    require(policy['files'] == hashes, 'notification policy image mismatch')
    (vm.out / 'session-notify_policy-result.json').write_text(json.dumps(policy, indent=2))
    summary['dnd_accepted'] = (policy['dnd_accepted'] and policy.get('dnd_hidden_samples') == 15
                               and policy.get('dnd_unexpected_maps') == 0
                               and all(policy.get(key) is True for key in DND_FLAGS)
                               and set(POLICY_FILES[:4]) <= set(hashes))
    if policy['lock_accepted'] and set(POLICY_FILES[4:]) <= set(hashes):
        with Image.open(vm.out / 'session-notify_policy-locked-before.png') as before, \
                Image.open(vm.out / 'session-notify_policy-locked-after.png') as after:
            independent = (empty_lock(before) and empty_lock(after) and
                           before.crop((920, 0, 1280, 720)).tobytes() ==
                           after.crop((920, 0, 1280, 720)).tobytes())
        summary['locked_session_accepted'] = (independent and policy.get('lock_hidden_samples') == 15
                                               and policy.get('lock_unexpected_maps') == 0
                                               and all(policy.get(key) is True for key in LOCK_FLAGS))
    return summary['dnd_accepted'] and summary['locked_session_accepted']


def fallback_power(vm, secret):
    # The final probe may leave the actual screen locked. Use only the prior
    # tested empty-lock pixel recognizer, twice, before entering the generated
    # disposable account password. Never capture the password entry or use an
    # unrecognized lock state as permission to type. Normal PAM unlock remains
    # required and the final power action still goes through the desktop UI.
    from owner_probe import submit
    with Image.open(vm.capture('policy-power-check')) as first:
        locked = first.size == (1280, 800) and empty_lock(first)
    if locked:
        time.sleep(.5)
        with Image.open(vm.capture('policy-power-confirm')) as second:
            require(second.size == (1280, 800) and empty_lock(second), 'unstable empty lock')
        submit(vm, secret)
    vm.wait('session-shutdown-ready', r'我的存储|应用商店|若蘅浏览器|铭荼', 15, 1)
    run.normal_power(vm, 'shutdown')


def exercise(vm, secret):
    summary = dict(passed=False, firmware=vm.firmware, memory_mib=vm.memory,
                   source_commit=vm.report['build']['source_commit'], stage='prepare',
                   disposable_vm=True, network=False)
    evidence = vm.out
    scratch = vm.work / 'session-observation'
    scratch.mkdir(mode=0o700)
    try:
        require(os.environ.get('TEST_BUILT_2702') == '1' and vm.report['passed'] is True
                and vm.memory == 2048 and vm.fresh_owner and vm.proc.poll() == 0, 'not the new installed QA guest')
        prepare(vm, summary)
        summary['stage'] = 'second-login'
        vm.out = scratch
        vm.boot('session-2702')
        media = json.loads((scratch / 'session-2702-media.json').read_bytes())
        require(media['network'] == 'none' and media['drives'] ==
                [dict(name='disposable.qcow2', type='qcow2', readonly=False)], 'not disk only')
        (evidence / 'session-media.json').write_text(json.dumps(media, indent=2))
        run.signin(vm, secret, False)
        require(vm.size == (1280, 800), 'unexpected desktop geometry')
        summary['second_login'] = True
        summary['stage'] = 'desktop-probes'
        move(vm, *READY_POINT)
        try:
            vm.proc.wait(timeout=300)
        except run.subprocess.TimeoutExpired:
            # The unprivileged guest may be denied non-interactive shutdown.
            # Only a recognized desktop permits a fallback to the real UI.
            fallback_power(vm, secret)
            summary['shutdown'] = 'desktop-power-menu'
        else:
            events = list(vm.terminal_events)
            for line in vm.stream:
                event = json.loads(line)
                if event.get('event') in ('RESET', 'SHUTDOWN'):
                    events.append(event)
            run.finish_power_monitor(vm, 'shutdown', events)
            summary['shutdown'] = 'logind-guest-shutdown'
        vm.out = evidence
        summary['stage'] = 'readback'
        collect(vm, summary)
        summary.update(passed=True, stage='verified')
    except Exception as error:
        summary['error'] = dict(kind=type(error).__name__, trace=[
            [Path(f.filename).name, f.lineno] for f in traceback.extract_tb(error.__traceback__)[-6:]])
        raise
    finally:
        vm.out = evidence
        (evidence / 'session-report.json').write_text(json.dumps(summary, indent=2))
