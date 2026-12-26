"""Installed Ming 27 visual acceptance. No ISO changes, guest command channel or GUI terminal."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time

from PIL import Image

import coordinates
from interaction_gui import difference
import performance_beta2 as perf
import run
from update_fixture import appliance, require
import visual_display_guest as guest
import visual_display_pixels as pixels


PROGRAM = '/usr/lib/ming-os/visual-display.py'
ENTRY = '/etc/xdg/autostart/ming-qa-visual.desktop'
HERE = Path(__file__).resolve().parent


def prepare(vm):
    with appliance(vm, False) as (g, build):
        source = (HERE/'visual_display_guest.py').read_bytes()
        require(source.count(b'@SOURCE_COMMIT@') == 1, 'guest source guard')
        files = {
            guest.GUARD: (HERE/'performance_agent.py').read_bytes(),
            PROGRAM: source.replace(b'@SOURCE_COMMIT@', build['source_commit'].encode('ascii')),
            ENTRY: ('[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\n'
                    'Name=Ming offline visual QA\nExec=/usr/bin/python3 -IB ' + PROGRAM + '\n').encode()}
        require(g.realpath(str(guest.CACHE)) == str(guest.CACHE)
                and g.realpath(str(guest.CONFIG)) == str(guest.CONFIG)
                and g.is_file(guest.SETTINGS) and g.is_file(str(guest.CONFIG))
                and all(not g.exists(p) and not g.is_symlink(p) for p in (*files, str(guest.REPORT))),
                'unexpected visual QA fixture')
        for path, content in files.items():
            g.write(path, content)
            g.chmod(0o644, path)
            require(g.read_file(path) == content, 'visual program readback')
    return hashlib.sha256(files[PROGRAM]).hexdigest()


def collect(vm, summary):
    with appliance(vm, True) as (g, _):
        path = str(guest.REPORT)
        require(g.is_file(path) and g.realpath(path) == path and 0 < g.filesize(path) <= 2048,
                'missing guest observation')
        require(hashlib.sha256(g.read_file(PROGRAM)).hexdigest() == summary['observer_sha256'],
                'guest program changed')
        report = json.loads(g.read_file(path))
    require(type(report) is dict and set(report) == {'samples', 'mode_1024', 'restored', 'stage', 'error', 'line','portal'}
            and report['portal'] in (None,dict(responded=True, active=True, override=True, stop_usec=5000000))
            and report['stage'] in guest.STAGES and report['error'] in guest.ERRORS
            and type(report['line']) is int and 0 <= report['line'] <= 512
            and type(report['mode_1024']) is bool and type(report['restored']) is bool,
            'invalid guest readback')
    samples = report['samples']
    require(type(samples) is list and len(samples) <= 6 and all(
        type(row) is list and len(row) == 7 and
        all(type(n) is int and 0 <= n <= 180000 for n in row) for row in samples),
        'invalid guest samples')
    summary['guest'] = dict(columns=['elapsed_ms', 'width', 'height', 'text_percent',
                                     'dark', 'compact', 'compositor_owner'], **report)
    require(report['stage'] == 'complete' and report['error'] == 'none' and report['line'] == 0,
            'guest visual check: %s (%s, line %d)' % (report['stage'], report['error'], report['line']))
    require(report['portal'] is not None, 'document portal and effective stop deadline missing')
    light = [*guest.BASE, 100, 0, 0, 1]
    large = [*guest.BASE, 200, 1, 1, 1]
    small = [*guest.SMALL, 200, 1, 1, 1]
    expected = [light, large, large] + ([small, small] if report['mode_1024'] else []) + [light]
    require(report['restored'] and [s[1:] for s in samples] == expected
            and all(a[0] < b[0] for a, b in zip(samples, samples[1:]))
            and all(samples[i+1][0] - samples[i][0] >= 1000*guest.HOLD-500
                    for i in range(1, len(samples)-1, 2)), 'guest round trip or compositor not verified')
    summary['1024x768'] = 'advertised' if report['mode_1024'] else 'unsupported by this virtual output'
    screens = {'1280x800'} | ({'1024x768'} if report['mode_1024'] else set())
    require(set(summary['screens']) == screens
            and all(summary['screens'][k].get('complete') is True for k in screens),
            'incomplete coverage for advertised display modes')
    if report['mode_1024']:
        summary['1024x768'] = 'verified'


def frame(vm):
    vm.alive()
    path = vm.work/'visual.ppm'
    vm.call('screendump', filename=str(path))
    with Image.open(path) as image:
        return image.convert('RGB')


def wait(vm, match, timeout=9):
    deadline = time.monotonic()+timeout
    previous = None
    while time.monotonic() < deadline:
        time.sleep(.35)
        current = frame(vm)
        if match(current):
            if previous is not None and previous.size == current.size:
                return current
            previous = current
        else:
            previous = None
    raise RuntimeError('expected settled visual state absent')


def park(vm):
    # A neutral point in the top margin of both layouts, away from hover targets.
    vm.call('input-send-event', events=[
        dict(type='abs', data=dict(axis='x', value=16384)),
        dict(type='abs', data=dict(axis='y', value=360))])


def click(vm, plan, point):
    require(frame(vm).size == plan.monitor[2:], 'display changed before action')
    previous = vm.size
    try:
        vm.size = plan.monitor[2:]
        vm.click(*point)
    finally:
        vm.size = previous
    park(vm)


def same_desktop(im, reference):
    if im.size != reference.size:
        return False
    w, h = im.size
    # Exclude both live clocks, but cover the entire work area below the top clock.
    return (difference(im, reference, (4, 6, w-345, h-90)) < 1.3
            and difference(im, reference, (w-345, 225, w-12, h-90)) < 1.3
            and difference(im, reference, (0, h-74, w-295, h)) < 1.6)


class Visual:
    def __init__(self, vm, summary):
        self.vm = vm
        self.summary = summary
        coordinates.layout(vm)  # Validate the normal geometry and import the pure layout module.
        from ming_shell.layout27 import layout
        self.plans = {size: layout((0, 0, *size), 10, {'size_mode': 'compact'}, 2.0)
                      for size in (guest.BASE, guest.SMALL)}
        for plan in self.plans.values():
            require(plan.icon == 32 and plan.reserve == 64 and plan.panel_width == 780
                    and plan.center_width == 634 and plan.left[2:] == (148, 52)
                    and plan.middle[2:] == (454, 52) and plan.right[2:] == (264, 52),
                    'unexpected compact geometry')

    def stage(self, label):
        self.summary['stage'] = label
        print('Visual QA', label, flush=True)

    def keep(self, image, name):
        # Call only after identifying the state. No crops, annotations, logs or raw QMP dumps.
        dest = self.vm.out/('visual-verified-'+name+'.png')
        image.save(dest)
        self.summary['screenshots'][dest.name] = hashlib.sha256(dest.read_bytes()).hexdigest()

    def verify(self, desktop):
        vm = self.vm
        plan = self.plans[desktop.size]
        name = '%dx%d' % desktop.size
        data = self.summary['screens'][name] = {}
        self.stage(name+' desktop')
        data['desktop'] = pixels.desktop(desktop, plan)
        self.keep(desktop, name+'-desktop')

        def dismissed():
            vm.key('esc')
            restored = wait(vm, lambda image: pixels.dark_desktop(image, plan)
                            and same_desktop(image, desktop))
            pixels.dock(restored, plan)
            return restored

        self.stage(name+' start')
        click(vm, plan, plan.start)
        menu = wait(vm, lambda image: pixels.match_menu(image, plan))
        proof = data['start'] = pixels.menu(menu, plan, desktop)
        self.keep(menu, name+'-start')

        self.stage(name+' search')
        for char in pixels.QUERY:
            vm.key(char)
        entered = wait(vm, lambda image: pixels.match_menu(image, plan)
                       and pixels.query_change(image, menu, proof['search']))
        data['input'] = pixels.verify_query(entered, menu, plan, proof)
        self.keep(entered, name+'-query')
        vm.key('ctrl+a')
        vm.key('backspace')
        x, y, r, b = proof['search']
        cleared = wait(vm, lambda image: pixels.match_menu(image, plan)
                       and difference(image, menu, (x, y, r, b+310)) < 1.5)
        require(pixels.search(cleared, proof['panel']) == proof['search'], 'search shifted on clear')
        data['input']['clear_restores_results'] = True
        self.stage(name+' dismiss start')
        dismissed()

        # Repeat the complete open/dismiss path. A surviving previous surface must fail.
        for attempt in (1, 2):
            self.stage(name+' control '+str(attempt))
            click(vm, plan, plan.control)
            center = wait(vm, lambda image: pixels.match_center(image, plan))
            data['control_'+str(attempt)] = pixels.center(center, plan, desktop)
            self.keep(center, name+'-control-'+str(attempt))
            self.stage(name+' dismiss control '+str(attempt))
            closed = dismissed()
        require(data['control_1']['panel'] == data['control_2']['panel'],
                'unstable control center geometry')
        self.keep(closed, name+'-closed')
        data['complete'] = True

    def observe(self, baseline):
        vm = self.vm
        self.stage('waiting for 200 percent')
        first = wait(vm, lambda im: im.size == guest.BASE
                     and pixels.dark_desktop(im, self.plans[guest.BASE]), 54)
        self.verify(first)
        self.stage('waiting for next advertised resolution or restore')
        second = wait(vm, lambda im: (im.size == guest.SMALL
                      and pixels.dark_desktop(im, self.plans[guest.SMALL]))
                      or (pixels.base_desktop(im) and same_desktop(im, baseline)), guest.HOLD+24)
        if second.size == guest.SMALL:
            self.verify(second)


def exercise(vm, secret):
    build = perf.check_vm(vm, 'installed')
    installed = perf.frame(vm)
    run_id, commit, digest = (HERE/'visual-candidate').read_text().splitlines()[0].split()
    wizard = json.loads((vm.out/'wizard.json').read_bytes())
    require(run_id.isdigit() and build['source_commit'] == commit and build['iso_sha256'] == digest
            and wizard.get('default') == 'empty' and wizard.get('blank_disk_only') is True
            and vm.performance_check == 'short' and pixels.base_desktop(installed)
            and re.fullmatch('[abcdefghjkmnpqrstuvwx23456789]{20}', secret),
            'expected the verified disposable visual VM')
    summary = dict(schema=1, passed=False, source_commit=commit, iso_sha256=digest, build_id=build['build_id'],
                   iso_run=run_id, screens={}, screenshots={}, stage='first shutdown',
                   environment='Fresh offline BIOS installation, KVM 4 vCPU 2048 MiB std VGA',
                   method='Ming Settings and GSettings readback, X11 compositor ownership and QMP RGB. '
                          'Bounds measure painted interiors, excluding shadows. Text scale is not physical DPI.',
                   limitation='200% text on small screens can ellipsize desktop icon labels. '
                              'Full labels remain available via hover.')
    try:
        summary['first_shutdown'] = perf.shutdown(vm)
        summary['stage'] = 'prepare'
        summary['observer_sha256'] = prepare(vm)
        vm.boot('performance')
        perf.check_vm(vm, 'performance')
        visual = Visual(vm, summary)
        visual.stage('second installed boot')
        summary['login_ms'] = perf.login(vm, secret)
        park(vm)
        baseline = wait(vm, lambda image: pixels.base_desktop(image) and same_desktop(image, installed))
        visual.keep(baseline, 'before')
        failure = None
        try:
            visual.observe(baseline)
        except Exception as exc:
            # Wait for the fixture's independent restore even if a visual assertion failed.
            failure = exc
            summary['failed_stage'] = summary['stage']
            current = frame(vm)
            if current.size in visual.plans:
                summary['failure_pixels'] = pixels.counts(current)
                if not same_desktop(current, baseline):
                    vm.key('esc')
            park(vm)
        visual.stage('restore original settings')
        restored = wait(vm, lambda image: pixels.base_desktop(image)
                        and same_desktop(image, baseline), guest.HOLD*2+32)
        time.sleep(3)
        require(same_desktop(perf.frame(vm), baseline), 'original desktop did not remain visible')
        visual.keep(restored, 'restored')
        perf.check_vm(vm, 'performance')
        visual.stage('ordinary shutdown')
        run.normal_power(vm, 'shutdown')
        summary['guest_shutdown'] = True
        visual.stage('verify guest measurements')
        try:
            collect(vm, summary)
        finally:
            if failure is not None:
                raise failure
        visual.stage('complete')
        summary['passed'] = True
    finally:
        (vm.out/'visual-summary.json').write_text(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == '__main__':
    require(os.environ.get('GITHUB_ACTIONS') == os.environ.get('CI') == 'true'
            and len(sys.argv) == 3, 'offline CI only')
    # Reuse the reviewed installer and its disk-only second-boot hardware checks.
    sys.argv.extend(['bios', '--memory', '2048', '--performance-check', 'short'])
    perf.exercise = exercise
    run.main()
