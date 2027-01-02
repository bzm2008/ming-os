"""Real watcher → Dock → update center → Polkit → offline package readback.

Only for a new, disk-only vm27 CI installation. No guest command channel.
"""
import csv
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from PIL import Image, ImageChops

from run import normal_power, signin
from update_fixture import identity, inspect, prepare, require


def color(im, box, rgb, tolerance=2):
    """Return the bounding box and pixel count of a known GTK paint color."""
    delta = ImageChops.difference(im.crop(box).convert('RGB'), Image.new(
        'RGB', (box[2]-box[0], box[3]-box[1]), rgb))
    r, g, b = delta.split()
    mask = ImageChops.lighter(r, ImageChops.lighter(g, b)).point(
        lambda c: 255 if c <= tolerance else 0)
    bounds = mask.getbbox()
    if not bounds:
        return (0, 0, 0, 0), 0
    return tuple(v+box[i % 2] for i, v in enumerate(bounds)), mask.histogram()[255]


def center(box):
    return (box[0]+box[2])//2, (box[1]+box[3])//2


def ocr(im, box, lang='chi_sim+eng', mode=6, scale=3, tsv=False):
    crop = im.crop(box)
    buf = io.BytesIO()
    crop.resize((crop.width*scale, crop.height*scale)).save(buf, format='PNG')
    args = ['tesseract', 'stdin', 'stdout', '-l', lang, '--psm', str(mode)]
    if tsv:
        args.append('tsv')
    result = subprocess.check_output(args, input=buf.getvalue(), timeout=15, stderr=subprocess.DEVNULL)
    return result.decode() if tsv else re.sub(r'\s+', '', result.decode())


def badge(im):
    require(im.size == (1280, 800), 'unexpected update desktop geometry')
    bounds, n = color(im, (1110, 720, 1230, 755), (0, 125, 101))
    if n < 10:
        return None
    require(55 <= n <= 240 and 10 <= bounds[2]-bounds[0] <= 22
            and 10 <= bounds[3]-bounds[1] <= 19, 'unexpected Dock badge')
    x, y = center(bounds)
    return x-8, y+10


def wait_badge(vm, present):
    # watch() has boot delay 120–139 s plus a bounded 180 s system check.
    deadline = time.monotonic()+(365 if present else 40)
    name = 'update-badge' if present else 'update-cleared'
    motion=time.monotonic()
    while time.monotonic() < deadline:
        time.sleep(4 if present else 1)
        if time.monotonic()-motion>40:
            # The benchmark is a user present at the desktop. Keep a normal
            # session active; do not relax the OS lock timeout.
            vm.key('shift')
            motion=time.monotonic()
        rows=re.findall(r'MING_INBOX:(\d+) ([a-z]+) ([01]{6})',
                        (vm.work/'update-check.serial').read_text(errors='replace'))
        fields=('app_pending','watcher','system_query','connected','locked','candidate')
        report=[dict(point=int(idx),status=state,**dict(zip(fields,[c=='1' for c in flags])))
                for idx,state,flags in rows if state in ('missing','ready','offline','metered','partial','error','current','local','checking')]
        (vm.out/'update-observations.json').write_text(json.dumps(report,indent=2))
        if present and report and report[-1]['point']>=16 and (
                report[-1]['status'] in ('offline','metered','partial','error','current')
                and not report[-1]['app_pending']):
            vm.capture('update-no-badge')
            raise RuntimeError('no application in inbox after completed automatic check')
        with Image.open(vm.capture(name)) as im:
            pos = badge(im)
            if bool(pos) == present:
                return pos
    raise RuntimeError('timed out at '+name)


def open_center(vm, point):
    vm.click(*point)
    time.sleep(1.2)
    with Image.open(vm.capture('update-popover')) as im:
        bounds, n = color(im, (1030, 500, 1280, 711), (12, 121, 98))
        require(5400 < n < 9100 and 100 <= bounds[2]-bounds[0] <= 140, 'missing Dock open action')
        label = ocr(im, (930, bounds[1]-136, 1279, bounds[3]+5), mode=11)
        require(re.search('文件校验|应用可更新|打开更新中心|稍后提醒', label), 'unexpected Dock popover')
    # The other button hides this badge for four hours. Preserve it so the
    # disappearance below can be attributed to the upgrade, never a snooze.
    vm.click(*center(bounds))
    vm.wait('update-center', '更新记录|应用索引|系统详情|文件校验|尚无完整检查', 30, 1)
    time.sleep(1)
    with Image.open(vm.capture('update-center')) as im:
        primary, n = color(im, (580, 55, 1080, 235), (8, 112, 85))
        require(1700 <= n <= 3500 and 75 <= primary[2]-primary[0] <= 100,
                'missing update center header action')
        x, y = center(primary)
        # The two enrollment rows precede Applications in RC2. Search the
        # isolated application row; never choose a similar pairing/website
        # button in the system group. Still verify both label and version.
        row, n = color(im, (x-48, y+345, x+58, y+424), (232, 236, 235), tolerance=0)
        require(1200 <= n <= 2300 and 49 <= row[2]-row[0] <= 63
                and 33 <= row[3]-row[1] <= 45, 'missing single update action')
        _, cy = center(row)
        crop = (x-655, cy-29, x-344, cy+30)
        details = ocr(im, crop)
        versions = ocr(im, (x-651, cy+1, x-370, cy+27), 'eng', 7, 4)
        # Two independent checks for the label and the candidate. The short
        # mixed-script string is hard for OCR. Reference digests cover the
        # actual displayed app name and transition, not the button/blank area.
        def reference(bounds, checksum):
            return hashlib.sha256(im.crop(bounds).convert('RGB').tobytes()).hexdigest()==checksum
        label_bounds=(x-647,cy-23,x-585,cy)
        version_bounds=(x-646,cy+2,x-540,cy+22)
        app_ok = reference(label_bounds,'4b8f6e787e6b764270f6d9c95cd4bd1f1f807a478713a291d386b1daa068f218')
        app_ok = app_ok or '文件校验' in details+ocr(im,label_bounds,'chi_sim',7,6)
        version_ok = reference(version_bounds,'1c55f2a5ab6fd20440a93fda36aa33f96dd1db550d91e16c88937f9c11d184ec')
        if not version_ok:
            value = details+versions+ocr(im,version_bounds,'eng',7,6)
            version_ok = re.search(r'0[.,]1[.,]0',value) and re.search(r'[lIi1]ab[1lIi]',value,re.I)
        require(app_ok and version_ok,'missing checksum app or lab candidate in the row')
    vm.click(*center(row))
    return x-715, y-103


def confirmation(vm, origin):
    # Adw.MessageDialog can be placed over the transitory parent or centered
    # on the monitor. Locate the actual response label, not the default cancel.
    vm.wait('update-confirm', '授权并更新|仅下载|选中的应用|保存工作|下载量约', 25, 1)
    time.sleep(.6)
    with Image.open(vm.capture('update-confirm')) as im:
        # The compact dialog uses stacked actions. Its absolute position
        # depends on how the window manager places transient windows.
        box, n = color(im, (0, 0, *vm.size), (53,132,228))
        if 8000<n<12500 and 235<=box[2]-box[0]<=275 and 39<=box[3]-box[1]<=48:
            dx,dy=center(box)
            title_box=(dx-110,dy-170,dx+110,dy-98)
            text=ocr(im,title_box,'chi_sim+eng',6,4)
            reference=hashlib.sha256(im.crop(title_box).convert('RGB').tobytes()).hexdigest()
            button=ocr(im,(dx-43,dy-16,dx+43,dy+17),'chi_sim',7,4)
            if ((re.search('选中的应用|文件校验',text) and re.search('授权并更新|权并更新',button))
                    or reference=='d68a05c54fb061321fd8b21a83e7741231c60f23fc3b34c2479486d21734ee6c'):
                vm.click(dx,dy)
                return
        for cx, cy in ((origin[0]+400, origin[1]+341), (640, 400)):
            rect = (max(0, cx-280), max(0, cy-195), min(1280, cx+280), cy+205)
            for mode in (11, 6):
                raw = ocr(im, rect, 'chi_sim', mode, 2, True)
                lines = {}
                for r in csv.DictReader(io.StringIO(raw), delimiter='\t', quoting=csv.QUOTE_NONE):
                    if r.get('text'):
                        lines.setdefault((r['block_num'], r['par_num'], r['line_num']), []).append(r)
                for line in lines.values():
                    chars = [(char, r) for r in line for char in r['text'] if not char.isspace()]
                    title = ''.join(c for c, _ in chars)
                    match = re.search('授权并更新|授权并更|权并更新', title)
                    if match:
                        words = [r for _, r in chars[match.start():match.end()]]
                        left = min(int(w['left']) for w in words)
                        right = max(int(w['left'])+int(w['width']) for w in words)
                        x = rect[0]+(left+right)//4
                        y = rect[1]+(int(words[0]['top'])+int(words[0]['height'])//2)//2
                        if 14 <= right-left <= 380 and y > cy-15:
                            vm.click(x, y)
                            return
    raise RuntimeError('could not locate authorization response')


def auth_bar(im, *, focused=False, narrow=False):
    # Keep command, user and empty entry checks independent of WM chrome.
    # The old 27px bar had one color. The jade 28px bar additionally
    # distinguishes focused and backdrop. Confirm both edges and the area,
    # not just one matching pixel or a title string.
    if im.size!=(1280,800):
        return None
    old=(46,52,64)
    jade=(232,246,241)
    # The active frame has a separate two-row highlight above the title.
    # A backdrop or a simple rectangle of a similar colour is not an input target.
    tones=(jade,) if focused else (old,jade,(240,244,243))
    found=[]
    for tone in tones:
        scan=232 if tone==old else 228
        edge,n=color(im,(120,scan,1160,scan+1),tone,0)
        left,_,right,_=edge
        bounds=(left,232,right,233)
        if abs(center(bounds)[0]-640)>4:
            continue
        if (narrow and not 232<=right-left<=262) or (not narrow and n<=400):
            continue
        if tone!=old:
            stripe=(136,192,208) if tone==jade else tone
            if any(color(im,(left,y,right,y+1),stripe,0)[1] < .97*(right-left) for y in (226,227)):
                continue
            if n < .94*(right-left):
                continue
            if any(color(im,(left,y,right,y+1),tone,0)[1] < .9*(right-left) for y in (228,252)):
                continue
            if color(im,(left+80,232,right-104,233),tone,0)[1] != right-left-184:
                continue
            if any(im.getpixel((left+150,y))[:3]==tone for y in (225,254)):
                continue
        found.append(bounds)
    return found[0] if len(found)==1 else None


def wait_for_prompt(vm, seconds, *, narrow=False):
    """Only identify candidate geometry. Each caller must verify the action before any keys."""
    from performance_beta2 import frame
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        image=frame(vm)
        bar=auth_bar(image,narrow=narrow)
        if bar:
            return image,bar
        time.sleep(.4)
    raise RuntimeError('expected authorization frame did not appear')


def active_empty_entry(image, bar):
    # Match the focused entry outline separately. Its two-pixel top edge
    # at y=355 is blue, not part of the white input area. Never accept
    # glyphs as empty; only the single-column insertion caret may blink.
    if not bar or auth_bar(image,focused=True)!=bar:
        return False
    left,_,right,_=bar
    a,b=left+65,right-20
    bounds,count=color(image,(a-1,353,b+1,392),(53,132,228),0)
    if bounds!=(a,355,b,389) or count<4*(b-a)+48:
        return False
    for x1,x2 in ((a+5,a+15),(a+16,b-5)):
        if color(image,(x1,357,x2,387),(255,255,255),0)[1]!=(x2-x1)*30:
            return False
    caret=image.crop((a+15,357,a+16,387)).convert('RGB')
    return all(caret.getpixel((0,y)) in ((255,255,255),(46,52,54)) for y in range(caret.height))


def authenticate(vm, secret):
    # Do not type until the empty, centered lxpolkit dialog has the expected
    # guest identity and pkexec command. This helper uses the generic policy.
    wait_for_prompt(vm,40)
    # The cursor may land on the entry after the confirmation dialog goes
    # away. Park it on the desktop without clicking or changing focus, then
    # require both the expected action and a genuinely empty input field.
    vm.call('input-send-event',events=[
        {'type':'abs','data':{'axis':axis,'value':512}} for axis in ('x','y')])
    time.sleep(.8)
    with Image.open(vm.capture('update-auth')) as im:
        bar = auth_bar(im)
        require(im.size == (1280, 800) and bar, 'missing lxpolkit title bar')
        left, _, right, _ = bar
        im_challenge=im.crop((left+4,274,right-4,345)).convert('RGB')
        user = ocr(im, (left+65, 310, left+235, 343), 'eng', 7, 4)
        command = ocr(im, (left+10, 277, right-10, 307), 'eng', 7, 3)
        if 'mingtester' not in user.lower() or 'ming-app-update' not in command.lower():
            context = ocr(im, (left+4, 274, right-4, 345))
            user += context
            command += context
        require('mingtester' in user.lower() and 'ming-app-update' in command.lower()
                and 'ming-checksum' in command.lower() and 'upgrade' in command.lower(),
                'unexpected account or authorization request')
        require(active_empty_entry(im,bar), 'unverified active empty password field')
    from performance_beta2 import frame
    time.sleep(.45)
    # Both captures must show the same challenge and a clear active field.
    # No keyboard or mouse input may be sent to a second prompt.
    active=frame(vm)
    require(active_empty_entry(active,bar)
            and not ImageChops.difference(im_challenge,active.crop((left+4,274,right-4,345)).convert('RGB')).getbbox(),
            'unconfirmed active update authorization')
    for char in secret:
        vm.key(char)
    vm.click(right-51, 441)


def completed(vm, origin):
    # While the prompt could be filled, do not export any full-screen frames.
    # Inspect title bar pixels and read only the result banner at the top.
    ox, oy = origin
    deadline = time.monotonic()+105
    frame = vm.work/'update-result.ppm'
    while time.monotonic() < deadline:
        time.sleep(1.25)
        vm.call('screendump', filename=str(frame))
        with Image.open(frame) as im:
            if auth_bar(im):
                continue
            rect = (ox+4, oy+45, ox+795, oy+87)
            text = ocr(im, rect, 'chi_sim', 7, 2)
            im.crop(rect).save(vm.out/'update-banner.png')
            if re.search('已核对|个应用版本', text):
                im.save(vm.out/'update-result.png')
                return
            if re.search('未完成|未能|无法核实|未授权|版本已变化', text):
                raise RuntimeError('update center reported a failed transaction')
    raise RuntimeError('no verified version readback banner')


def exercise(vm, secret):
    identity(vm)
    require(vm.size == (1280, 800) and vm.update_check and not vm.online_check
            and vm.proc.args[vm.proc.args.index('-nic')+1] == 'none', 'unexpected initial guest')
    stages = []
    started = time.monotonic()
    def stage(name):
        print('Update GUI', name, flush=True)
        stages.append(dict(stage=name, seconds=round(time.monotonic()-started, 2)))
        (vm.out/'update-stages.json').write_text(json.dumps(stages, indent=2))

    stage('first-shutdown')
    out = vm.out
    vm.out = out/'before-update'
    vm.out.mkdir()
    try:
        normal_power(vm, 'shutdown')
    finally:
        vm.out = out
    stage('local-signed-fixture')
    before = prepare(vm)
    (out/'update-fixture.json').write_text(json.dumps(before, indent=2))
    stage('isolated-boot')
    vm.boot('update-check')
    args = vm.proc.args
    require(args[args.index('-nic')+1] == 'user,restrict=yes,model=virtio-net-pci,ipv6=off'
            and args[args.index('-smbios')+1] == 'type=1,manufacturer=QEMU,product=MingQAUpdate'
            and '-cdrom' not in args, 'unexpected update VM configuration')
    stage('index')
    deadline = time.monotonic()+105
    while time.monotonic() < deadline:
        vm.alive()
        marker = re.search(rb'MING_QA_UPDATE:(ready|identity|index|candidate)',
                           (vm.work/'update-check.serial').read_bytes())
        if marker:
            stage('index-'+marker[1].decode())
            require(marker[1] == b'ready', 'signed local APT source unavailable')
            break
        time.sleep(1)
    else:
        vm.capture('update-boot-timeout')
        raise RuntimeError('missing QA service completion marker')
    stage('second-login')
    with tempfile.TemporaryDirectory(dir=vm.work) as temp:
        vm.out = Path(temp)
        try:
            signin(vm, secret, False)
        finally:
            vm.out = out
        for name in ('greeter-again.png', 'desktop-again.png'):
            shutil.copyfile(Path(temp)/name, out/name)
    stage('watcher')
    with Image.open(out/'desktop-again.png') as im:
        require(not badge(im), 'badge predates the automatic check')
    point = wait_badge(vm, True)
    elapsed = round(time.monotonic()-started-stages[-1]['seconds'], 2)
    if getattr(vm, 'snooze_check',False):
        from snooze_gui import defer
        defer(vm,secret,before,point,stage)
        return
    stage('dock-and-center')
    origin = open_center(vm, point)
    stage('confirmation')
    confirmation(vm, origin)
    stage('polkit')
    authenticate(vm, secret)
    stage('version-readback')
    completed(vm, origin)
    stage('history')
    vm.click(origin[0]+50, origin[1]+23)
    vm.wait('update-history', '应用已更新|核对版本|本机最近|各保留|检查与操作', 20, 1)
    vm.key('esc')
    time.sleep(1)
    vm.key('alt+f4')
    time.sleep(1.5)
    stage('badge-cleared')
    vm.wait('update-desktop', '我的存储|应用商店|若蘅浏览器|铭荼', 20, 1)
    wait_badge(vm, False)
    stage('final-shutdown')
    normal_power(vm, 'shutdown')
    stage('offline-readback')
    after = inspect(vm, before)
    proof = dict(before=before, after=after, watcher_seconds=elapsed, badge_cleared=True,
                 authorization='lxpolkit', source='signed-local-file', snooze_exercised=False)
    (out/'update-proof.json').write_text(json.dumps(proof, indent=2))
    stage('passed')
    (out/'passed.txt').write_text('watcher, Dock, center, Polkit, upgrade, badge cleared, offline readback\n')
