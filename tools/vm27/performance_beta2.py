"""Offline, disposable RC3 desktop endurance run, driven only through QMP."""
import json
import hashlib
import math
import os
from pathlib import Path
import re
import tempfile
import time

from PIL import Image

from coordinates import layout, settings_origin
from interaction_gui import visible
from paint import change
from run import normal_power
from update_fixture import appliance, identity, require
from update_gui import color, ocr


PROGRAM = '/usr/lib/ming-os/performance-qa.py'
ENTRY = '/etc/xdg/autostart/ming-qa-performance.desktop'
LOG = '/home/mingtester/.cache/ming-qa-performance.jsonl'
DMI = 'type=1,manufacturer=QEMU,product=MingQAPerformance'
SIZE = (1280, 800)
# Approximate a low-throughput disk with a QEMU bandwidth and IOPS ceiling.
# This does not emulate a physical drive's rotational or seek latencies.
THROTTLE = ',throttling.bps-total=41943040,throttling.iops-total=300'
TARGETS_MS = dict(search=350, candidate=50, files=700, settings=700)
LABELS = dict(menu='常用应用|最近使用|全部应用|电源',
              search='智能搜索|本机检索|询问AI|查应用|总结文档',
              files='最近使用|新建文件夹|管理空间|所有文件',
              settings='网络与蓝牙|显示与亮度|硬件与诊断|系统还原|声音与音频|高级设置')


def check_vm(vm, phase, *, candidate_latency=False):
    build = identity(vm)
    require(build['profile'] == 'beta-candidate' and build['release_eligible'] is True
            and build['version'] == '27.0.0-rc.3' and build['architecture'] == 'amd64'
            and re.fullmatch('[0-9a-f]{40}', build['source_commit'])
            and re.fullmatch('2700-rc3-'+build['source_commit'][:12]+r'-[0-9]{8}T[0-9]{6}Z',
                             build['build_id']), 'incorrect performance candidate')
    memory = 2048
    if candidate_latency:
        require(os.getenv('MING_QA_CANDIDATE_MIB') in ('2048', '4096')
                and vm.performance_check == 'short' and build['version'] == '27.0.0-rc.3'
                and build['iso_sha256'] == os.environ.get('CANDIDATE_DIGEST'),
                'expected isolated candidate latency test')
        memory = int(os.environ['MING_QA_CANDIDATE_MIB'])
    require(os.environ.get('CI') == 'true' and vm.performance_check in ('short', 'hour', 'limited', 'pilot')
            and phase in ('installed', 'performance') and vm.size == SIZE
            and vm.memory == memory and vm.firmware == 'bios' and not vm.flags
            and not vm.metrics and not vm.extended and not vm.observe_display
            and not any(value for key, value in vars(vm).items()
                        if key.endswith('_check') and key != 'performance_check'), 'not the performance VM')
    args = ['qemu-system-x86_64', '-machine', 'q35,accel=kvm', '-cpu', 'host', '-m', str(memory),
            '-smp', '4', '-vga', 'std', '-display', 'none', '-nic', 'none', '-no-reboot',
            '-device', 'qemu-xhci', '-device', 'usb-tablet',
            '-qmp', f'unix:{vm.work}/qmp,server=on,wait=off',
            '-drive', f'file={vm.disk},if=virtio,format=qcow2', '-serial', f'file:{vm.work}/{phase}.serial']
    if phase == 'performance':
        if vm.performance_check == 'limited':
            args[args.index('-drive')+1] += THROTTLE
        args += ['-smbios', DMI]
    media = json.loads((vm.out / f'{phase}-media.json').read_bytes())
    require(vm.proc.args == args + ['-boot', 'order=c']
            and media == dict(phase=phase, firmware='bios', memory_mib=memory, network='none',
                              drives=[dict(name='disposable.qcow2', type='qcow2', readonly=False)])
            and json.loads((vm.out / 'live-media.json').read_bytes())['network'] == 'none',
            'unexpected performance hardware or media')
    vm.alive()
    return build


def prepare(vm):
    with appliance(vm, False) as (g, _):
        require(not any(g.exists(path) for path in (PROGRAM, ENTRY, LOG))
                and g.realpath('/home/mingtester/.cache') == '/home/mingtester/.cache',
                'unexpected guest fixture')
        g.write(PROGRAM, Path(__file__).with_name('performance_agent.py').read_bytes())
        g.write(ENTRY, ('[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\n'
                        'Name=Ming QA counters\nExec=/usr/bin/python3 -IB ' + PROGRAM + '\n').encode())
        for path in (PROGRAM, ENTRY):
            g.chmod(0o644, path)


def percentile(values, fraction):
    return sorted(values)[max(0, math.ceil(len(values) * fraction) - 1)]


def resources(raw, duration):
    # Input is a fixed-length numeric tuple. Never forward guest log text.
    rows = [json.loads(line) for line in raw.splitlines()]
    require(duration in (180, 432, 3600) and 2 <= len(rows) <= 1501
            and all(isinstance(r, list) and len(r) == 11 and all(
                type(n) is int and 0 <= n < 2**48 for n in r) for r in rows), 'invalid samples')
    require(rows[0][0] < 5000 and rows[-1][0] >= (duration - 6) * 1000
            and all(0 < b[0] - a[0] <= 15000 and b[4] > a[4] and 0 <= b[5]-a[5] <= b[4]-a[4]
                    for a, b in zip(rows, rows[1:])), 'incomplete or stalled sampler')
    require(all(1536 * 1024 <= r[1] <= 2048 * 1024 and 0 < r[2] <= r[1]
                and 1 <= r[6] < 4096 and r[7] and r[8] and r[9] <= r[6] and r[10] <= 1
                for r in rows), 'impossible resource counters')
    # Omit login warmup and shutdown. Use the lower quintile of each window
    # to compare like-for-like low-water marks between application bursts.
    observed = [r for r in rows if 30000 <= r[0] <= rows[-1][0] - 12000]
    span = 45000 if duration <= 432 else 300000
    a, b = observed[0], observed[-1]
    first = [r for r in observed if r[0] < a[0] + span]
    last = [r for r in observed if r[0] > b[0] - span]
    require(len(first) >= 10 and len(last) >= 10 and a[0] + span < b[0] - span,
            'too few comparable observations')
    result = dict(samples=len(rows), duration_ms=rows[-1][0], interval_ms=3000, comparison_ms=span,
                  cpu_busy_pct=round(100 * (b[5]-a[5]) / (b[4]-a[4]), 3),
                  skipped_fd_processes_max=max(r[9] for r in observed),
                  session_continuous=all(r[10] == 1 for r in observed), growth_alerts=[])
    fields = {'used_mib': lambda r: (r[1]-r[2])/1024, 'swap_mib': lambda r: r[3]/1024,
              'user_processes': lambda r: r[6], 'user_rss_sum_mib': lambda r: r[7]/1024,
              'user_fds': lambda r: r[8]}
    for key, get in fields.items():
        base, end = (percentile([get(row) for row in portion], .2) for portion in (first, last))
        result[key] = dict(first_p20=round(base, 2), last_p20=round(end, 2),
                           delta=round(end - base, 2), peak=round(max(map(get, observed)), 2))
    # Display the trend, not just two endpoints. Fixed minute buckets start
    # after login warmup, with incomplete final minutes excluded.
    result['minute_p20'] = {}
    for offset in range(30000, b[0] - 59000, 60000):
        bucket = [r for r in observed if offset <= r[0] < offset + 60000]
        if len(bucket) >= 18:
            result['minute_p20'][str(offset // 1000)] = {
                key: round(percentile([get(r) for r in bucket], .2), 2) for key, get in fields.items()}
    # These are gross regression alarms, not proof that no allocation leaked.
    limits = dict(user_processes=8, user_fds=96, user_rss_sum_mib=192, used_mib=192, swap_mib=128)
    result['growth_limits'] = limits
    result['growth_alerts'] = [key for key, limit in limits.items() if result[key]['delta'] > limit]
    return result


def shutdown(vm):
    # Keep the existing actuator's confirmation and guest-shutdown QMP checks.
    out = vm.out
    with tempfile.TemporaryDirectory(dir=vm.work) as scratch:
        vm.out = Path(scratch)
        try:
            normal_power(vm, 'shutdown')
            timing = json.loads((vm.out / 'shutdown-timing.json').read_bytes())
            return dict(guest_shutdown=True, seconds=timing['seconds'], within_10s=not timing['slow'])
        finally:
            vm.out = out


def frame(vm):
    vm.alive()
    path = vm.work / 'performance.ppm'
    vm.call('screendump', filename=str(path))
    with Image.open(path) as source:
        require(source.size == SIZE, 'unexpected guest display')
        return source.convert('RGB')


def login(vm, secret):
    # First wait for the known empty account card. No retry, alternate
    # credentials, or exported intermediate login screenshots.
    deadline = time.monotonic() + 105
    while time.monotonic() < deadline:
        time.sleep(1)
        vm.alive()
        path = vm.work / 'performance-greeter.ppm'
        vm.call('screendump', filename=str(path))
        with Image.open(path) as image:
            if image.size != SIZE:
                continue
            if (color(image, (580, 228, 700, 343), (15, 95, 85), 12)[1] > 850
                    and color(image, (747, 455, 804, 504), (8, 115, 88), 7)[1] > 900
                    and color(image, (525, 468, 628, 495), (132, 148, 146), 20)[1] > 120
                    and color(image, (640, 468, 720, 495), (255, 255, 255), 3)[1] > 2080):
                break
    else:
        raise RuntimeError('empty login card missing')
    try:
        for char in secret:
            vm.key(char)
        start = time.monotonic()
        vm.key('ret')
    except Exception:
        raise RuntimeError('disposable login input interrupted') from None
    deadline = start + 80
    while time.monotonic() < deadline:
        time.sleep(.5)
        im = frame(vm)
        if visible(im) and re.search('我的存储|应用商店|若蘅浏览器|铭荼', ocr(im, (0, 0, 250, 680), mode=11, scale=2)):
            return round((time.monotonic()-start)*1000)
    raise RuntimeError('normal desktop did not return')


def thumbnail(image):
    # Exclude the clock, taskbar, hover tips and desktop icons.
    return image.crop((150, 142, 900, 504)).resize((220, 104))


def mark(image, kind):
    return bool(re.search(LABELS[kind], ocr(image, (0, 0, 1280, 724), mode=11, scale=1)))


def key_start(vm, chord):
    keys = [dict(type='qcode', data=key) for key in chord.split('+')]
    start = time.monotonic()
    vm.call('send-key', keys=keys, **{'hold-time': 55})
    return start


def distribution(pairs, target=None):
    # The previous unmatched frame and the first of two matching frames
    # bracket the observed change. Include the QMP capture cost, not OCR.
    values = [right for _, right in pairs]
    result = dict(n=len(pairs), p50_ms=percentile(values, .50), p95_ms=percentile(values, .95),
                  max_ms=max(values), frame_intervals_ms=pairs)
    if target:
        result.update(target_ms=target, seen_by_target=sum(v <= target for v in values),
                      unresolved_at_target=sum(a <= target < b for a, b in pairs))
    return result


class Trial:
    def __init__(self, vm):
        self.vm = vm
        self.refs = {}
        self.measures = {}
        self.last_input = time.monotonic()
        self.largest_gap = 0
        self.rounds = 100 if vm.performance_check == 'hour' else (12 if vm.performance_check == 'pilot' else 5)
        self.transitions = []

    def acted(self, start):
        self.largest_gap = max(self.largest_gap, start - self.last_input)
        require(self.largest_gap <= 40, 'excessive gap between GUI actions')
        self.last_input = start

    def key(self, chord):
        self.acted(time.monotonic())
        self.vm.key(chord)

    def click(self, point):
        self.acted(time.monotonic())
        self.vm.click(*point)

    def ensure(self, name, expected, tolerance=4, timeout=12):
        deadline = time.monotonic() + timeout
        previous = False
        while time.monotonic() < deadline:
            image = frame(self.vm)
            matched = change(thumbnail(image), expected) < tolerance
            if matched and previous:
                return image
            previous = matched
            time.sleep(.09)
        image.save(self.vm.out / 'performance-return-failure.png')
        raise RuntimeError('missing return to ' + name)

    def open(self, kind, point=None, chord=None, confirm=False):
        vm = self.vm
        baseline = thumbnail(frame(vm))
        if point:
            self.click(point)
            start = vm.released
        else:
            start = key_start(vm, chord)
            self.acted(start)
        points = [(0, baseline)]
        starts = [0]
        reference = self.refs.get(kind)
        # Learn the reference from an OCR-identified, settled real window.
        # Reconfirm with OCR at the end and if the reference changes.
        checked = False
        last_ocr = 0
        while time.monotonic() - start < 21:
            starts.append(math.floor((time.monotonic()-start)*1000))
            image = frame(vm)
            stamp = math.ceil((time.monotonic()-start)*1000)
            current = thumbnail(image)
            points.append((stamp, current))
            stable = change(current, points[-2][1]) < 1.8
            if (stable and stamp >= 600 and stamp - last_ocr >= 600
                    and (reference is None or confirm or change(current, reference) > 4)):
                last_ocr = stamp
                if mark(image, kind):
                    reference = current
                    checked = True
            if reference is not None and (not confirm or checked):
                contrast = change(baseline, reference)
                limit = min(4, contrast * .35)
                if (contrast > 5 and stable and stamp >= 180
                        and all(change(item, reference) <= limit for _, item in points[-2:])):
                    break
            if kind == 'search' and 250 <= stamp <= 430:
                # A 35ms pause here left the 350ms target inside every
                # capture interval during the pilot. Bound the extra work.
                time.sleep(.004)
            else:
                time.sleep(.035 if stamp < 1800 else .12)
        else:
            image.save(vm.out / ('performance-unconfirmed-'+kind+'.png'))
            print('Foreground check',kind,len(points),last_ocr,checked,flush=True)
            raise RuntimeError('unconfirmed foreground: ' + kind)
        first = next(i for i in range(1, len(points)-1)
                     if all(change(item, reference) <= limit for _, item in points[i:i+2]))
        # QMP samples at some point *during* screendump. Use the start of
        # the previous capture, not when its PPM finished decoding.
        pair = [starts[first-1], points[first][0]]
        self.measures.setdefault(kind, []).append(pair)
        if kind not in self.refs:
            image.save(vm.out / f'performance-{kind}.png')
        self.refs[kind] = reference
        return image

    def candidate(self):
        vm = self.vm
        # The classic Fcitx Pinyin highlight at the entry caret, below the
        # preedit. Include both the phonetic row and the candidates in the
        # Commit preview layout. Require the highlight to be absent at rest.
        boxes = [(x+42, y+94, x+268, y+188) for x, y in ((0, 0), (292, 99), (292, 137))]

        def highlighted(im):
            return any(color(im, box, (0, 119, 97), 2)[1] > 780 for box in boxes)

        self.key('ctrl+spc')
        time.sleep(1.2)
        require(not highlighted(frame(vm)), 'ambiguous candidate baseline')
        for index in range(31 if self.rounds == 100 else 4):
            start = key_start(vm, 'w')
            self.acted(start)
            previous = 0
            first = None
            while time.monotonic()-start < 5:
                begin = math.floor((time.monotonic()-start)*1000)
                im = frame(vm)
                stamp = math.ceil((time.monotonic()-start)*1000)
                if highlighted(im):
                    if first is not None:
                        break
                    first = stamp
                else:
                    previous, first = begin, None
                time.sleep(.003)
            else:
                raise RuntimeError('unconfirmed Pinyin candidate')
            self.measures.setdefault('candidate', []).append([previous, first])
            time.sleep(.08)
            if index == 0:
                im.save(vm.out / 'performance-candidate.png')
            self.key('backspace')
            deadline = time.monotonic()+3
            while highlighted(frame(vm)):
                require(time.monotonic() < deadline, 'candidate did not dismiss')
                time.sleep(.05)
        for char in 'wangluo':
            self.key(char)
        time.sleep(.5)
        require(highlighted(frame(vm)), 'missing complete Pinyin candidate')
        self.key('spc')
        time.sleep(.85)
        im = frame(vm)
        # Same controlled text and two origins as input_gui, never submit an
        # AI request, launch any result, or accept a placeholder as input.
        def committed(x, y):
            box = (x+65, y+62, x+101, y+96)
            digest = hashlib.sha256(im.crop(box).tobytes()).hexdigest()
            return (digest == 'c8b6a9e1d405c2f58711318ff44407fbbc6b061b4828ca6b5abd64e2d15eadf5'
                    or '网络' in ocr(im, box, 'chi_sim', 7, 5))
        require(any(committed(x, y) for x, y in ((0, 0), (292, 99), (292, 137))),
                'Pinyin did not commit the expected text')
        self.key('ctrl+spc')
        time.sleep(.6)

    def settings_button(self):
        # A newly closed search window may briefly remain in the dynamic
        # section of the centered Dock. Check the real gear icon against
        # this same VM's clean initial frame before sending a single click.
        start = time.monotonic()
        stable, since = None, start
        while time.monotonic()-start < 6:
            image = frame(self.vm)
            choices=[]
            for count in range(10,15):
                x,y=layout(self.vm,count).center(8)
                patch=image.crop((x-15,y-15,x+15,y+15))
                choices.append((change(patch,self.gear),count,x,y))
            diff, count,x,y = min(choices)
            now = time.monotonic()
            if (x, y)!=stable or diff>=9:
                stable, since = ((x,y) if diff < 9 else None), now
            elif stable and now-since>=.32:
                self.transitions.append(dict(x=x,y=y,visible_count=count,settle_ms=round(1000*(now-start))))
                return (x,y)
            time.sleep(.08)
        image.save(self.vm.out/'performance-dock-failure.png')
        raise RuntimeError('could not identify the visible Settings button')

    def pair(self, confirm):
        self.open('files', (74, 65), confirm=confirm)
        point=self.settings_button()
        settings = self.open('settings', point, confirm=confirm)
        x, y = settings_origin(settings)
        # A new application need not take focus. Click a neutral titlebar
        # area once, then verify real Alt+Tab raises the other client.
        self.click((x+480, y+20))
        self.key('alt+tab')
        files = self.ensure('raised Files', self.refs['files'])
        require(mark(files, 'files'), 'Alt+Tab did not raise Files')
        self.key('alt+tab')
        self.ensure('raised Settings', self.refs['settings'])
        self.key('alt+f4')
        self.ensure('Files after Settings closed', self.refs['files'])
        self.key('alt+f4')
        self.ensure('desktop after Files', self.desktop)

    def run(self, summary, save):
        vm = self.vm
        im = frame(vm)
        require(visible(im), 'missing desktop surfaces')
        self.desktop = thumbnail(im)
        gx,gy=layout(self.vm).center(8)
        self.gear=im.crop((gx-15,gy-15,gx+15,gy+15))
        summary['settings_dock_positions']=self.transitions
        start = time.monotonic()

        def wait_until(end):
            while time.monotonic() < end:
                vm.alive()
                require(time.monotonic()-self.last_input < 40, 'missed action deadline')
                time.sleep(min(1, max(0, end-time.monotonic())))

        for index in range(self.rounds):
            last = index == self.rounds - 1
            self.open('menu', layout(vm).start, confirm=last)
            self.key('esc')
            self.ensure('desktop after menu', self.desktop)
            wait_until(start + index*36 + 10)
            self.open('search', chord='meta_l+spc', confirm=last)
            if index == 0:
                self.candidate()
            self.key('esc')
            self.ensure('desktop after search', self.desktop)
            if index % 3 == 1 or last:
                self.pair(last)
            # A responsive desktop is required both before and after each
            # pause. No idle-policy changes and no synthetic keepalive tools.
            summary.update(completed_rounds=index+1, largest_input_gap_s=round(self.largest_gap, 2))
            summary['latency'] = {name: dict(first_ms=pairs[0][1], **distribution(
                pairs[1:] or pairs, TARGETS_MS.get(name))) for name, pairs in self.measures.items()}
            save()
            if index % 5 == 0 or last:
                print('Desktop performance round', index+1, '/', self.rounds, flush=True)
            end = start + (index+1)*36
            wait_until(end)
        final = self.ensure('end of trial', self.desktop)
        require(visible(final), 'desktop exited')
        final.save(vm.out / 'performance-final.png')
        summary.update(elapsed_s=round(time.monotonic()-start, 2),
                       largest_input_gap_s=round(self.largest_gap, 2), switches=2*len(self.measures['files']))
        require(summary['elapsed_s'] >= self.rounds * 36, 'shortened performance session')


def disk_sample(vm):
    devices=[r for r in vm.call('query-block') if r.get('inserted',{}).get('drv')=='qcow2']
    require(len(devices)==1,'unexpected virtual storage')
    item=devices[0]
    stats,=[r['stats'] for r in vm.call('query-blockstats') if r['device']==item['device']]
    values={k:stats[k] for k in ('rd_bytes','wr_bytes','rd_operations','wr_operations')}
    require(all(type(n) is int and n>=0 for n in values.values()),'non-numeric disk counters')
    if vm.performance_check=='limited':
        require(item['inserted']['bps']==41943040 and item['inserted']['iops']==300,
                'storage throttle is not active')
    return values


def exercise(vm, secret):
    build = check_vm(vm, 'installed')
    require(isinstance(secret, str) and re.fullmatch('[abcdefghjkmnpqrstuvwx23456789]{20}', secret),
            'expected the disposable account')
    summary = dict(schema=1, mode=vm.performance_check, build_id=build['build_id'],
                   source_commit=build['source_commit'], iso_sha256=build['iso_sha256'],
                   guest='QEMU KVM BIOS, 2048 MiB, 4 vCPUs, std VGA, 1280x800, offline',
                   observer='ordinary XDG process on the installed disposable disk only',
                   latency_method='Host monotonic ms from QMP key request or button release to first '
                                  'of two matching frames. First invocation reported separately. '
                                  'Timing includes capture, not a hardware classification.',
                   completed_rounds=0, passed=False)
    path = vm.out / 'performance-summary.json'

    def save():
        temp = vm.out / 'performance-summary.tmp'
        temp.write_text(json.dumps(summary, sort_keys=True, indent=2))
        temp.replace(path)

    try:
        require(visible(frame(vm)), 'first normal desktop missing')
        summary['first_shutdown'] = shutdown(vm)
        save()
        prepare(vm)
        vm.boot('performance')
        check_vm(vm, 'performance')
        if vm.performance_check=='limited':
            summary['disk_limit']={'bytes_per_second':41943040,'operations_per_second':300}
        summary['relogin_observed_ms'] = login(vm, secret)
        time.sleep(3)
        baseline = disk_sample(vm)
        trial = Trial(vm)
        trial.run(summary, save)
        check_vm(vm, 'performance')
        after = disk_sample(vm)
        summary['disk_activity'] = {key:after[key]-value for key,value in baseline.items()}
        require(all(n>=0 for n in summary['disk_activity'].values()),'disk counter regressed')
        summary['final_shutdown'] = shutdown(vm)
        with appliance(vm, True) as (g, _):
            require(g.is_file(LOG) and g.realpath(LOG) == LOG and 0 < g.filesize(LOG) <= 262144,
                    'no bounded user counters')
            summary['resources'] = resources(g.read_file(LOG), trial.rounds * 36)
        require(summary['resources']['session_continuous'], 'session, WM or shell interrupted')
        require(not summary['resources']['growth_alerts'], 'sustained resource growth above configured limit')
        require(all(summary[key]['within_10s'] for key in ('first_shutdown', 'final_shutdown')),
                'shutdown above ten seconds')
        summary['passed'] = True
        (vm.out / 'passed.txt').write_text(
            f'Offline installed Beta 2, {trial.rounds} search and menu rounds, '
            'Pinyin, app switching, relogin, shutdown and resource checks\n')
    finally:
        save()
