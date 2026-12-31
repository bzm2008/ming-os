"""Fresh installed Ming candidate, signed prefetch and actual Store lifecycle."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
from unittest.mock import patch

from PIL import Image

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO / 'tools/vm27'))
import owner_probe
import run
from update_fixture import appliance, identity
from workspace_probe import verify_oobe
from initial_owner import bind_fixture, fixture_paths
from domestic_probe import verify_indexes
from selection import APPS, selected_request, catalog_entry, admission_allowed, require, steam_preflight_valid
import guest
import blender_usage

DMI = 'type=1,manufacturer=QEMU,product=MingQACatalogInstalled,version='
UNIT = '/etc/systemd/system/ming-qa-catalog-installed.service'
LINK = '/etc/systemd/system/multi-user.target.wants/ming-qa-catalog-installed.service'
ENTRY = '/etc/xdg/autostart/ming-qa-catalog-installed.desktop'
FILES = {'/usr/local/bin/ming-store': 'ming-store.py', '/usr/local/sbin/ming-store-control': 'ming-store-control.py',
         '/usr/local/lib/ming-os/ming-store-core.py': 'ming-store-core.py', str(guest.CATALOG): 'ming-store-catalog/debian-apt.json'}
FILES.update({'/usr/local/lib/ming-os/' + name: name for name in
              ('ming_market27.py','ming_install_review.py','ming_apt_plan.py')})
IMMUTABLE = ('/etc/hosts', '/etc/apt/sources.list.d/ming-debian.list', '/etc/apt/ming27/auto-main.list',
             '/etc/apt/ming27/auto-security.list', '/usr/local/bin/ming-authorized-action',
             '/usr/share/polkit-1/actions/org.mingos.store.manage.policy')


def dependency_module(package):
    spec = importlib.util.spec_from_file_location('verified_dependencies', HERE.parent / 'domestic27/dependencies.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    require(package in APPS,'unexpected signed-cache target')
    module.TARGETS = {package:(package,)}
    return module


def save(vm, stage):
    vm.report['stage'] = stage
    temporary = vm.report_path.with_suffix('.tmp')
    with temporary.open('x') as stream:
        json.dump(vm.report, stream, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
    temporary.replace(vm.report_path)
    print('Installed catalog', vm.package, stage, flush=True)


def verified_payload(vm, g):
    for path, source in FILES.items():
        expected=(vm.source/'assets'/source).read_bytes()
        review=vm.source/'tools/iso27/tested-apps.json'
        if path == str(guest.CATALOG) and review.is_file():
            require(not review.is_symlink() and g.read_file(
                '/usr/share/doc/ming-os/software-validation.json')==review.read_bytes(), 'mismatched admission set')
            scope=json.loads(review.read_bytes())
            all_rows=json.loads(expected)
            require(admission_allowed(scope, vm.package), 'untested or held entry')
            # Existing dynamic AppStream identity must not appear as a manually
            # promoted static item; catalog_entry below enforces that on both
            # the exact original and the installed catalog.
            catalog_entry(all_rows, vm.package)
            all_rows["applications"]=[entry for entry in all_rows["applications"]
                if entry.get("catalog_round")!="27-release" or entry["package_name"] in scope["channels"]]
            expected=(json.dumps(all_rows,ensure_ascii=False,indent=2)+"\n").encode()
        require(g.is_file(path) and g.realpath(path) == path and g.statns(path)['st_uid'] == 0
                and g.read_file(path) == expected, 'product payload differs')
    require(g.is_file('/usr/bin/lxpolkit') and not g.exists('/etc/polkit-1/rules.d/47-ming-live.rules'), 'authorization policy')
    verify_oobe(g, vm)
    return {path: g.checksum('sha256', path) for path in IMMUTABLE}


def prepare(vm):
    dep = dependency_module(vm.package)
    proof_path = vm.cache / 'verified.json'
    require(proof_path.is_file() and proof_path.resolve() == proof_path and proof_path.stat().st_size < 65536, 'signed cache')
    proof = json.loads(proof_path.read_bytes())
    with appliance(vm, False) as (g, build):
        vm.immutable = verified_payload(vm, g)
        vm.baseline = dep.inventory(g.read_file('/var/lib/dpkg/status'))
        require(proof['iso_sha256'] == vm.report['iso_sha256'] and proof['baseline_sha256'] == dep.fingerprint(vm.baseline)
                and proof['package_count'] == len(vm.baseline) and dep.SHA.fullmatch(proof['keyring_sha256']), 'baseline')
        verify_indexes(g, proof)
        require(proof['app']==vm.package and proof['requested']==[vm.package], 'cache target changed')
        dep.validate_archives(proof['archives'], vm.baseline, vm.package)
        plan = catalog_entry(json.loads(g.read_file(str(guest.CATALOG))), vm.package)
        row, = [item for item in proof['archives'] if item['package'] == vm.package]
        plan.update(version=row['version'], architecture=row['architecture'], archives=proof['archives'])
        if build['version'] == '27.0.1':
            require(vm.package == 'blender' and row['version'] == '4.3.2+dfsg-2', 'Blender witness version')
            plan['blender_use_demo'] = True
        vm.plan = plan
        vm.report.update(package_version=row['version'], package_architecture=row['architecture'],
                         signed_cache=dict(proof, mode='prefetched-only', installed_before_authorization=False))
        save(vm, 'candidate_and_signed_indexes')
        for directory in ('/var/cache/apt', dep.CACHE):
            if not g.exists(directory):
                require(not g.is_symlink(directory) and g.realpath(str(Path(directory).parent)) == str(Path(directory).parent),
                        'cache parent')
                g.mkdir(directory)
                g.chmod(0o755, directory)
            require(g.is_dir(directory) and g.realpath(directory) == directory and g.statns(directory)['st_uid'] == 0
                    and not g.statns(directory)['st_mode'] & 0o022, 'cache directory')
        require(not any(item.endswith('.deb') for item in g.ls(dep.CACHE)), 'preexisting cache')
        for item in proof['archives']:
            source = vm.cache / item['file']
            target = dep.CACHE + '/' + item['file']
            require(source.is_file() and source.resolve() == source and source.stat().st_nlink == 1
                    and source.stat().st_size == item['size'] and dep.sha(source) == item['sha256']
                    and not g.exists(target) and not g.is_symlink(target), 'archive')
            g.upload(str(source), target)
            g.chmod(0o644, target)
            require(g.statns(target)['st_uid'] == 0 and g.checksum('sha256', target) == item['sha256'], 'archive readback')
        for path in (str(guest.ROOT), ENTRY, UNIT, LINK, str(guest.result('install')), str(guest.result('remove')), str(guest.MARKER)):
            require(not g.exists(path) and not g.is_symlink(path), 'existing fixture')
        g.mkdir(str(guest.ROOT))
        g.chmod(0o755, str(guest.ROOT))
        sources = [HERE / 'guest.py', HERE / 'selection.py', HERE / 'window_probe.py', HERE / 'blender_usage.py',
                   HERE.parent / 'catalog-release27/process_identity.py'] + [REPO / 'tools/vm27' / filename for filename in
                   ('owner_guest.py', 'domestic_guest.py', 'vendor_guest.py')] + [REPO / 'tools/qa/vendor27' / filename for filename in
                   ('fixture_user.py', 'check_session.py')]
        for source in sources:
            path = str(guest.ROOT / source.name)
            g.write(path, bind_fixture(vm, source.read_bytes()))
            g.chmod(0o644, path)
        path = str(guest.ROOT / 'plan.json')
        g.write(path, json.dumps(plan).encode())
        g.chmod(0o644, path)
        command = '/usr/bin/python3 -IB %s %s %s' % (guest.PROBE, build['build_id'], vm.package)
        g.write(ENTRY, ('[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\nName=Catalog test session\nExec=' + command + '\n').encode())
        g.write(UNIT, bind_fixture(vm, ('''[Unit]
Description=Disposable catalog progress relay
ConditionVirtualization=vm
After=local-fs.target
Before=display-manager.service
[Service]
Type=simple
User=mingtester
RuntimeDirectory=ming-qa-catalog-installed
RuntimeDirectoryMode=0700
ExecStart=''' + command + ''' relay
RuntimeMaxSec=850
NoNewPrivileges=yes
StandardInput=null
StandardOutput=file:/dev/ttyS0
StandardError=null
''').encode()))
        for path in (ENTRY, UNIT):
            g.chmod(0o644, path)
        g.ln_s('../' + Path(UNIT).name, LINK)
    save(vm, 'cache_prepared_without_installation')


def boot(vm, phase):
    require(owner_probe.ci_only() and phase in guest.PHASES, 'isolated hosted CI only')
    identity(vm)
    vm.flags = ['-smbios', DMI + phase]
    vm.boot(phase)
    args = vm.proc.args
    require(vm.call('query-kvm')['enabled'] is True and args.count('-drive') == 1
            and args[args.index('-drive') + 1] == 'file=%s,if=virtio,format=qcow2' % vm.disk
            and args.count('-nic') == 1 and args[args.index('-nic') + 1] == 'none'
            and args[-4:] == vm.flags + ['-boot', 'order=c']
            and not any(x in args for x in ('-netdev', '-cdrom', '-virtfs', '-fsdev')), 'isolated machine')


def records(vm, phase):
    path = vm.work / (phase + '.serial')
    require(path.stat().st_size < 2 * 1024**2, 'serial limit')
    return [value.decode('ascii') for value in re.findall(rb'MING_CATALOG_INSTALLED:([a-z-]{1,40});', path.read_bytes())]


def observe(vm, phase, secret):
    row = vm.report[phase]
    for event in guest.ORDERS[phase]:
        deadline = time.monotonic() + (285 if event == 'transaction' else 110)
        previous = time.monotonic()
        while True:
            vm.alive()
            require(time.monotonic() < deadline, 'guest timeout')
            values = records(vm, phase)
            count = len(row['events'])
            require(values[:count] == row['events'], 'unexpected event prefix')
            if len(values) > count:
                current = values[count]
                if current != event:
                    row['failure'] = current if current in guest.ERRORS else 'unrecognized'
                    save(vm, phase + '-failed')
                    return False
                row['events'].append(current)
                if event == 'authorization':
                    require(len(values) == count + 1 and time.monotonic() - previous < 1
                            and not row.get('submitted') and re.fullmatch('[abcdefghjkmnpqrstuvwx23456789]{20}', secret), 'challenge')
                    row['submitted'] = True
                    for key in [*secret, 'ret']:
                        require(records(vm, phase) == row['events'], 'authorization changed')
                        vm.key(key)
                save(vm, phase + '-' + event)
                break
            previous = time.monotonic()
            time.sleep(.09)
    return True


def read_screenshot(vm, g, label, digest):
    path = str(guest.HOME / '.cache' / ('ming-catalog-installed-' + label + '.png'))
    require(g.is_file(path) and g.realpath(path) == path and 0 < g.filesize(path) < 8*1024**2, 'screenshot')
    raw = g.read_file(path)
    require(hashlib.sha256(raw).hexdigest() == digest, 'screenshot digest')
    with Image.open(io.BytesIO(raw)) as image:
        require(image.format == 'PNG' and image.size == (1280, 800), 'screensize')
        image.load()
    (vm.report_path.parent / (label + '.png')).write_bytes(raw)


def host_readback(vm, phase, completed):
    dep = dependency_module(vm.package)
    row = vm.report[phase]
    with appliance(vm, True) as (g, _):
        require(verified_payload(vm, g) == vm.immutable, 'payload/source/policy changed')
        verify_indexes(g, vm.report['signed_cache'])
        observed = dep.inventory(g.read_file('/var/lib/dpkg/status'))
        expected = dict(vm.baseline)
        expected.update({item['package']: [item['version'], item['architecture']] for item in vm.plan['archives']})
        if phase == 'remove':
            expected.pop(vm.package)
        row['exact_installed_set'] = observed == expected
        row['existing_versions_retained'] = all(observed.get(name) == version for name, version in vm.baseline.items())
        row['installed_set_sha256'] = dep.fingerprint(observed)
        row['target_installed'] = vm.package in observed
        row['desktop_entry_present'] = g.is_file('/usr/share/applications/' + vm.plan['desktop'])
        marker = str(guest.MARKER)
        row['synthetic_document_retained'] = (g.is_file(marker) and g.realpath(marker) == marker
                and g.read_file(marker) == guest.CONTENT and g.statns(marker)['st_mode'] & 0o777 == 0o600
                and g.statns(marker)['st_uid'] == g.statns(str(guest.HOME))['st_uid'])
        log = '/var/log/ming-store-transactions.jsonl'
        if g.is_file(log) and g.realpath(log) == log and g.statns(log)['st_uid'] == 0 and g.filesize(log) < 1024**2:
            rows = [json.loads(line) for line in g.read_file(log).splitlines() if line]
            selected = [item for item in rows if item.get('provider') == 'debian-apt' and item.get('app_id') == vm.package
                        and item.get('action') == phase]
            allowed = ('resolving', 'awaiting_authorization', 'installing', 'readback', 'refreshing', 'succeeded')
            row['root_phases'] = [item['state'] for item in selected if item.get('state') in allowed + ('refresh_warning',)]
            row['root_journal_confirmed'] = (tuple(item.get('state') for item in selected) == allowed
                    and len({item.get('request_id') for item in selected}) == 1
                    and all(item.get('uid') == g.statns(str(guest.HOME))['st_uid'] for item in selected))
        report_path = str(guest.result(phase))
        if g.is_file(report_path) and g.realpath(report_path) == report_path and 0 < g.filesize(report_path) < 16384:
            data = json.loads(g.read_file(report_path))
            require(data['phase'] == phase and data['app'] == vm.package and data['offline'] is True
                    and data['outcome'] in guest.ERRORS + ('done',), 'guest report')
            flags = ('cache_verified', 'plan_exact', 'detail_verified', 'authenticated', 'store_journal',
                     'package_readback', 'marker_retained', 'ordinary_path_has_usr_games',
                     'dynamic_appstream_verified')
            row['guest'] = {key: data[key] for key in flags if type(data.get(key)) is bool}
            row['guest']['outcome'] = data['outcome']
            failure_line = data.get('probe_failure_line')
            if type(failure_line) is int and 1 <= failure_line <= 1024:
                row['guest']['probe_failure_line'] = failure_line
                once = data.get('probe_failure_class')
                row['guest']['probe_failure_class'] = once if once in (
                    'RuntimeError', 'OSError', 'AttributeError', 'TypeError', 'ValueError',
                    'JSONDecodeError', 'CalledProcessError', 'TimeoutExpired', 'Error', 'KeyError') else 'other'
            if vm.plan.get('blender_use_demo'):
                if 'blender_witness_failure' in data:
                    what = data['blender_witness_failure']
                    require(what in guest.ERRORS and (what.startswith('blender-') or what == 'unexpected'),
                            'Blender witness failure code')
                    row['guest']['blender_witness_failure'] = what
                    if phase == 'install':
                        require(type(data.get('blender_witness_failure_image')) is str
                                and dep.SHA.fullmatch(data['blender_witness_failure_image']), 'Blender failure frame')
                        read_screenshot(vm, g, 'blender-witness-failure', data['blender_witness_failure_image'])
                key = 'blender_model_saved' if phase == 'install' else 'blender_model_reopened'
                if key in data:
                    result = data[key]
                    model = str(blender_usage.MODEL)
                    info = g.statns(model)
                    require(g.is_file(model) and g.realpath(model) == model
                            and info['st_nlink'] == 1 and info['st_mode'] & 0o777 == 0o600
                            and info['st_uid'] == g.statns(str(guest.HOME))['st_uid']
                            and 16384 <= info['st_size'] <= 16*1024**2
                            and blender_usage.HEADER.fullmatch(g.pread(model, 12, 0))
                            and set(result) == {'bytes','sha256'} and info['st_size'] == result['bytes']
                            and g.checksum('sha256', model) == result['sha256'], 'synthetic model evidence')
                    if phase == 'remove':
                        require(result == vm.report['install'].get('blender_model_saved'),
                                'model changed before/after uninstall')
                        row['blender_model_retained_after_remove'] = not row['target_installed']
                    row[key] = result
            if 'steam_preflight' in data:
                require(phase == 'install' and vm.plan.get('dynamic_appstream')
                        and steam_preflight_valid(data['steam_preflight']), 'steam-read-only-proof')
                row['guest']['steam_preflight'] = data['steam_preflight']
            if type(data.get('cache_count')) is int and 0 <= data['cache_count'] <= 64:
                row['guest']['cache_count'] = data['cache_count']
            for count in ('search_named_cards', 'search_available_cards'):
                if type(data.get(count)) is int and 0 <= data[count] <= 1000:
                    row['guest'][count] = data[count]
            if type(data.get('detail_identity_visible')) is bool:
                row['guest']['detail_identity_visible'] = data['detail_identity_visible']
            if data.get('outcome') == 'detail-timeout' and 'detail_failure_sha256' in data:
                read_screenshot(vm, g, phase + '-detail-failure', data['detail_failure_sha256'])
                row['guest']['detail_failure_sha256'] = data['detail_failure_sha256']
            if phase == 'install' and data.get('dependency_count') is not None:
                count = data['dependency_count']
                digest = data['expected_plan_digest']
                require(type(count) is int and count == len(vm.plan['archives']) - 1
                        and type(digest) is str and dep.SHA.fullmatch(digest), 'review scope')
                row['guest'].update(dependency_count=count, expected_plan_digest=digest)
                if data.get('dependency_accepted') is True:
                    require(count > 0, 'unexpected supplemental approval')
                    read_screenshot(vm, g, 'install-dependencies', data['dependency_sha256'])
                    row['guest'].update(dependency_accepted=True, dependency_sha256=data['dependency_sha256'])
            if data.get('detail_verified') is True:
                read_screenshot(vm, g, phase + '-detail', data['detail_sha256'])
                row['guest']['detail_sha256'] = data['detail_sha256']
            labels = ('first-window', 'reopened') if phase == 'install' else ('cold-reopened',)
            if 'launch_failure' in data:
                failure = data['launch_failure']
                require(failure.get('label') in labels and failure.get('reason') in ('window', 'normal-exit'), 'launch diagnostic')
                counts = ('owned_processes', 'new_mapped_windows', 'owned_mapped_windows',
                          'owned_primary_windows', 'xresource_owned_windows')
                require(all(type(failure.get(name)) is int and 0 <= failure[name] < 1000 for name in counts), 'launch counts')
                row['guest']['launch_failure'] = {key: failure[key] for key in (*counts, 'label', 'reason')}
                if 'screenshot_sha256' in failure:
                    read_screenshot(vm, g, failure['label'] + '-failure', failure['screenshot_sha256'])
                    row['guest']['launch_failure']['screenshot_sha256'] = failure['screenshot_sha256']
            for label in labels:
                if label not in data:
                    continue
                value = data[label]
                require(value['visible'] is True and type(value['normal_exit']) is bool and type(value['window_ms']) is int
                        and 0 < value['window_ms'] < 65000 and value['attribution'] in ('x-resource-client', 'window-pid')
                        and len(value['size']) == 2
                        and all(type(x) is int and 100 <= x <= 4096 for x in value['size']), 'window record')
                read_screenshot(vm, g, label, value['screenshot_sha256'])
                row['guest'][label] = value
        if phase == 'install':
            vm.report['installed_by_actual_store_ui'] = (row['exact_installed_set'] and row.get('root_journal_confirmed') is True
                    and row['target_installed'] and row.get('guest', {}).get('authenticated') is True
                    and row['guest'].get('store_journal') is True and row['guest'].get('package_readback') is True)
        if completed:
            flags = ('plan_exact', 'detail_verified', 'authenticated', 'store_journal', 'package_readback', 'marker_retained')
            labels = ('first-window', 'reopened') if phase == 'install' else ('cold-reopened',)
            require(row['exact_installed_set'] and row['existing_versions_retained'] and row['synthetic_document_retained']
                    and row['root_journal_confirmed'] and row['target_installed'] == (phase == 'install')
                    and row['desktop_entry_present'] == (phase == 'install') and row['guest']['outcome'] == 'done'
                    and all(row['guest'].get(flag) is True for flag in flags)
                    and (not vm.plan.get('dynamic_appstream')
                         or (row['guest'].get('dynamic_appstream_verified') is True
                             and (phase != 'install' or steam_preflight_valid(row['guest'].get('steam_preflight')))))
                    and all(row['guest'].get(label, {}).get('normal_exit') is True for label in labels)
                    and (phase != 'install' or (row['guest'].get('cache_verified') is True
                         and row['guest'].get('cache_count') == len(vm.plan['archives'])
                         and row['guest'].get('dependency_count') == len(vm.plan['archives']) - 1
                         and (len(vm.plan['archives']) == 1 or row['guest'].get('dependency_accepted') is True))), 'incomplete installed Store acceptance')
            row['transaction_and_window_cycle_verified'] = True
            row['passed'] = (not vm.plan.get('blender_use_demo')
                             or (phase == 'install' and 'blender_model_saved' in row
                                 and 'blender_witness_failure' not in row['guest'])
                             or (phase == 'remove' and row.get('blender_model_retained_after_remove') is True))


def exercise(vm, secret):
    require(bool(vm.fresh_owner) == (vm.report['version'] == '27.0.1'), 'isolated initial account profile')
    with fixture_paths(vm, (guest, ('HOME', 'JOURNAL', 'MARKER')), (blender_usage, ('MODEL',))):
        exercise_bound(vm, secret)


def exercise_bound(vm, secret):
    owner_probe.bound(vm, 'installed')
    run.normal_power(vm, 'shutdown')
    prepare(vm)
    for phase in guest.PHASES:
        vm.report[phase] = {'events': [], 'passed': False}
        save(vm, phase + '-boot')
        boot(vm, phase)
        owner_probe.login(vm, secret)
        try:
            completed = observe(vm, phase, secret)
        except (RuntimeError, TimeoutError) as failure:
            vm.report[phase]['observation_failure'] = type(failure).__name__
            completed = False
        time.sleep(1)
        vm.call('system_powerdown')
        require(vm.proc.wait(timeout=145) == 0, 'shutdown')
        vm.stream.close()
        vm.sock.close()
        host_readback(vm, phase, completed)
        save(vm, phase + '-readback')
        if not completed:
            return
    vm.report['passed'] = all(vm.report[phase]['passed'] is True for phase in guest.PHASES)
    vm.report['uninstalled_by_actual_store_ui'] = vm.report['remove'].get('transaction_and_window_cycle_verified') is True
    save(vm, 'verified' if vm.report['passed'] else 'incomplete')


def main(folder, package):
    from update_gui import ocr
    require(owner_probe.ci_only() and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted', 'hosted CI only')
    request = selected_request()
    require(package in request['apps'], 'selection')
    media = folder / 'media'
    build = json.loads((media / 'build.json').read_bytes())
    number, commit, digest, size = request['image'].split()
    report = owner_probe.candidate(' '.join((number, commit, digest)), build, os.environ['CANDIDATE_SHA'])
    require(build['iso_size'] == int(size) and build.get('xiahai_included') is False, 'image')
    iso = run.verified_iso(media)
    report.update(app=package, attempt=request['attempt'], online_store_tested=False,
                  installed_by_actual_store_ui=False, cached_archive_installation=True, real_accounts=False,
                  profile=build['profile'], fixture='new installed offline KVM, one application, two boots, signed prefetch')

    class PrivateVM(run.VM):
        def wait(self, name, pattern, timeout=100, interval=3):
            if name not in ('greeter', 'welcome'):
                return super().wait(name, pattern, timeout, interval)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                time.sleep(.9)
                image = owner_probe.frame(self)
                if name == 'greeter':
                    if owner_probe.empty_login(image):
                        return 'mingtester'
                elif re.search(pattern, ocr(image, (0, 0, *image.size), mode=11, scale=1)):
                    return '欢迎使用MingOS'
            raise TimeoutError()

    with tempfile.TemporaryDirectory(prefix='ming27-', dir='/tmp') as directory:
        work = Path(directory)
        out = work / 'private'
        out.mkdir(mode=0o700)
        shutil.copyfile(media / 'build.json', out / 'build.json')
        vm = PrivateVM(work, out, 'bios', 4096)
        vm.owner_check = True
        vm.interaction_check = vm.metrics = vm.extended = vm.observe_display = False
        vm.cache, vm.package, vm.report = folder / 'deps', package, report
        vm.source = REPO / 'pinned-catalog-source'
        vm.report_path = folder / 'installed-catalog/report.json'
        try:
            save(vm, 'clean-install')
            with patch.object(owner_probe, 'exercise_owner', exercise):
                run.exercise(vm, iso, 1)
            require(vm.report['passed'], 'incomplete lifecycle')
        finally:
            vm.stop()
            save(vm, vm.report['stage'])


if __name__ == '__main__':
    try:
        main(Path(sys.argv[1]).resolve(), sys.argv[2])
    except Exception as exc:
        print('Installed catalog stopped:', type(exc).__name__, str(exc) if type(exc) is RuntimeError else 'unverified', flush=True)
        raise SystemExit(1) from None
