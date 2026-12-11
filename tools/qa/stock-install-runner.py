#!/usr/bin/env python3
"""Stock UI install and native cold-boot evidence for a disposable offline 4 GiB VM.

The install action is blocked unless the UI recognizes one isolated 36 GiB disposable disk and the
stock A/B layout. No commands modify Calamares or the guest filesystem.
"""
from contextlib import contextmanager
from PIL import Image, ImageOps
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


HERE = Path(__file__).resolve().parent
G = load('stock_gates', HERE/'stock-install-gates.py')
H = load('live_qmp', HERE/'ming-fast-test-live.py')
P = load('stock_shutdown_visual', HERE/'stock-shutdown-visual.py')


class TrackedQMP(H.QMP):
    def __init__(self, process):
        super().__init__(process)
        self.shutdown = P.Events()

    def read(self, deadline):
        packet = super().read(deadline)
        self.shutdown.observe(packet)
        return packet


def ppm_dimensions(ppm):
    with ppm.open('rb') as frame:
        if frame.readline().strip() != b'P6':
            raise RuntimeError('Unexpected screenshot encoding')
        fields = []
        while len(fields) < 2:
            line = frame.readline()
            if not line:
                raise RuntimeError('Incomplete screenshot header')
            fields.extend(line.split(b'#',1)[0].split())
        w,h=map(int,fields[:2])
        if min(w,h)<200 or max(w,h)>4096:
            raise RuntimeError(f'Unexpected screen dimensions {w}x{h}')
        return w,h


class ScreenTimeout(RuntimeError):
    pass


class ScreenChanged(RuntimeError):
    """Refresh did not confirm the original screen; no input was sent."""


STOCK_READ_ONLY_SAMPLES = {
    'stock-browser-first-launch', 'stock-browser-before-new-tab',
    'stock-browser-new-tab', 'stock-browser-before-home', 'stock-browser-home',
    'stock-gui-settings', 'stock-gui-files',
}


STOCK_BRAND_ROI = {
    'stock-browser-first-launch', 'stock-browser-new-tab', 'stock-browser-home',
    'stock-browser-before-new-tab-from-brand', 'stock-browser-before-home-from-brand',
    'stock-browser-before-return-to-desktop',
} | {
    base+suffix
    for base in ('stock-browser-first-launch','stock-browser-new-tab','stock-browser-home')
    for suffix in ('-lower','-restored','-address','-after-address')
}


def stock_brand_ocr(screen, workdir, initial, accepts):
    """Read the same frame; isolate the two small start-page headings."""
    pieces = [initial]
    with Image.open(screen) as image:
        w, h = image.size
        # Calibrated from the actual start-page layout: brand in the top-left
        # content header; favorites under the sites, aligned left in main.
        # Use overlapping height bands so native browser chrome height does
        # not cut either label off. Never treat this geometry itself as proof.
        regions = (
            ((0, 0, w, h//5), 11, 2),
            ((w//28, h//11, w//4, h//4), 11, 3),
            ((w//7, h//2, w//2, h*9//10), 11, 3),
            ((0, h//20, w, 4*h//5), 11, 2),
        )
        for (left, top, right, bottom), mode, zoom in regions:
            crop = image.crop((left, top, right, bottom)).convert('L')
            scale = min(zoom, 2560/crop.width, 1600/crop.height)
            crop = ImageOps.autocontrast(crop.resize(
                (round(crop.width*scale), round(crop.height*scale)),
                Image.Resampling.LANCZOS))
            filename = workdir/'stock-browser-ocr-region.ppm'
            crop.convert('RGB').save(filename)
            text = H.scan_frame(filename, mode, budget=5) or ''
            if G.reject_during_error(text):
                # Preserve the error evidence; never let another crop or
                # scroll/control action mask it.
                return ' | '.join((*pieces, text))
            pieces.append(text)
            same_frame = ' | '.join(pieces)
            if accepts(same_frame):
                return same_frame
    return ' | '.join(pieces)


def stock_surface_diagnostic(image_path, baseline_path, raw):
    """Bounded allowlisted visual hints; never return OCR or image bytes."""
    from PIL import Image, ImageChops, ImageStat
    normalized = G.norm(raw)
    checks = {
        'browser_brand': ('若蘅浏览器', '若荷浏览器', 'ruohengbrowser'),
        'browser_default': ('welcometofirefox', '欢迎使用firefox', 'firefoxesr', 'mozilla'),
        'browser_control': ('about:mozilla', 'about:blank', 'about:newtab'),
        'browser_heading_search': ('搜索网页',),
        'browser_heading_sites': ('常用网站',),
        'browser_heading_favorites': ('个人收藏',),
        'browser_dialog': ('设置默认浏览器', '导入浏览器数据', '恢复会话', '服务器未找到', '无法连接'),
        'desktop_labels': ('ming设置', 'ming文件', 'ming应用', 'ming工具'),
        'settings_labels': ('账户', '显示与无障碍', '外观与指针'),
        'files_labels': ('回收站', '文件系统', '设备与网络位置'),
    }
    with Image.open(image_path) as image:
        w, h = image.size
        center = (w//5, h//6, 4*w//5, 5*h//6)
        now = image.crop(center).convert('L').resize((160, 100))
        hist = now.histogram()
    delta = None
    if baseline_path.is_file():
        with Image.open(baseline_path) as previous:
            if previous.size == (w,h):
                before = previous.crop(center).convert('L').resize((160, 100))
                delta = round(ImageStat.Stat(ImageChops.difference(before, now)).mean[0], 1)
    return {
        'resolution': [w,h], 'center_luma_stddev': round(ImageStat.Stat(now).stddev[0],1),
        'center_dark_fraction': round(sum(hist[:16])/sum(hist),3),
        'center_light_fraction': round(sum(hist[240:])/sum(hist),3),
        'center_delta_from_desktop': delta, 'ocr_present': bool(normalized),
        'markers': [label for label, words in checks.items() if any(G.norm(word) in normalized for word in words)],
    }


class Guest:
    def __init__(self,qmp,out,proc):
        self.qmp,self.out,self.proc=qmp,out,proc
        self.shot=out/'current.ppm'
        self.seen=''
        self.predicates={}

    def wait_for(self,phase,predicate,seconds,*,prefer=None):
        deadline=time.monotonic()+seconds
        previous=None
        scans=0
        next_trace=time.monotonic()+45
        next_surface_sample=time.monotonic()
        next_brand_ocr=time.monotonic()
        while time.monotonic()<deadline:
            self.qmp.query('screendump',filename=str(self.shot))
            with self.shot.open('rb') as frame:
                digest=hashlib.file_digest(frame,'sha256').hexdigest()
            if digest!=previous:
                previous=digest
                scans=0
            if prefer is not None or scans<2:
                scans+=1
                if prefer is None:
                    text=H.scan_frame(self.shot,11 if scans==1 else 6)
                else:
                    # A second OCR mode on the same capture is a fallback,
                    # not independent corroboration. Assess the gate once.
                    primary=H.scan_frame(self.shot,11)
                    text=primary or ''
                    if not prefer(text) and not G.reject_during_error(text):
                        fallback=H.scan_frame(self.shot,6)
                        if fallback and (prefer(fallback) or G.reject_during_error(fallback)):
                            text=fallback
                if (phase in STOCK_BRAND_ROI and not predicate(text or '')
                        and not G.reject_during_error(text or '')
                        and time.monotonic() >= next_brand_ocr):
                    text = stock_brand_ocr(self.shot, self.out, text or '', predicate)
                    next_brand_ocr = time.monotonic() + 10
                if phase in STOCK_READ_ONLY_SAMPLES and time.monotonic() >= next_surface_sample:
                    summary = stock_surface_diagnostic(
                        self.shot, self.out/'stock-browser-before-first-launch.ppm', text or '')
                    print('MING_QA_STOCK_SURFACE_SAMPLE '+json.dumps({
                        'phase':phase, 'frame_sha256':digest, **summary,
                    },sort_keys=True),flush=True)
                    next_surface_sample=time.monotonic()+12
                if text is not None:
                    self.seen=text
                    if G.reject_during_error(text) and 'gnugrub' not in G.norm(text):
                        raise RuntimeError(f'{phase}: unexpected error UI' if phase.startswith('stock-')
                                           else f'{phase}: unexpected error UI {text[:350]}')
                    if predicate(text):
                        self.predicates[phase]=predicate
                        shutil.copyfile(self.shot,self.out/f'{phase}.ppm')
                        (self.out/f'{phase}.txt').write_text(text+'\n')
                        verified_text = '' if phase.startswith(('oobe-', 'stock-')) else f': {text[:700]}'
                        print(f'MING_QA_INSTALL_PHASE {phase} frame={digest}{verified_text}',flush=True)
                        return text
            if phase in ('post-intent','complete','native-installed-ui','workload-complete','a11y-complete','recorder-complete','capture-ab-complete') and time.monotonic()>=next_trace:
                blocks=self.qmp.query('query-blockstats')
                stats=[{key:entry['stats'].get(key,0) for key in ('rd_bytes','wr_bytes','wr_operations')}
                       for entry in blocks]
                print('MING_QA_STOCK_SAMPLE '+json.dumps({
                    'phase':phase,'frame_sha256':digest,'io':stats,'ocr':self.seen[:300],
                },ensure_ascii=False),flush=True)
                next_trace=time.monotonic()+45
            time.sleep(4)
        if phase.startswith('stock-'):
            raise ScreenTimeout(f'{phase}: no confirmed screen match')
        raise ScreenTimeout(f'{phase}: no confirmed screen match; last OCR: {self.seen[:1600]}')

    def click_label(self,phase,labels,bottom_gate=0,double=False,*,press_seconds=0):
        confirmed_dwell_events = {
            ('oobe-name-prompt', ('确定', 'OK')): 'MING_QA_OOBE_INTRO_ACTION',
            ('oobe-local-completed', ('开始使用',)): 'MING_QA_OOBE_COMPLETION_ACTION',
            ('stock-gui-welcome-done', ('开始使用 Ming OS',)): 'MING_QA_STOCK_WELCOME_FINAL_MOUSE',
        }
        dwell_event = confirmed_dwell_events.get((phase, tuple(labels)))
        if press_seconds != 0 and not (
            dwell_event and double is False and press_seconds == 0.18
        ):
            raise ValueError('Pointer dwell restricted to exact observed confirmation or launcher controls')
        frame=self.out/f'{phase}.ppm'
        w,h=ppm_dimensions(frame)
        env={**os.environ,'OMP_THREAD_LIMIT':'1','OMP_NUM_THREADS':'1'}
        def read_controls(source, mode):
            ocr=subprocess.run(['tesseract',str(source),'stdout','-l','chi_sim+eng','--psm',str(mode),
                                '-c','tessedit_create_tsv=1'],
                               text=True,capture_output=True,timeout=30,check=True,env=env)
            return ocr.stdout
        def point(tsv, anchor, transform=None):
            lines=G.tsv_lines(tsv)
            if phase.startswith('workload-focus-'):
                # OCR may include the cursor bar in a line. Treat only an
                # isolated exact idle prompt as a click target, not an
                # output line containing the same words or another user.
                lines=G.idle_prompt_rows(lines,labels)
            try:
                return G.unique_control(lines,labels,w,h,anchor,transform)
            except G.AmbiguousControl:
                raise
            except ValueError:
                if phase!='target-summary':
                    raise
                candidates=G.summary_button_tokens(lines,G.tsv_lines(tsv,words=True))
                return G.unique_control(candidates,labels,w,h,anchor,transform)
        def locate(screen):
            anchor=int(h*bottom_gate)
            misses=[]
            mnemonic=False
            try:
                return point(read_controls(screen,11),anchor)
            except G.AmbiguousControl:
                raise
            except (ValueError,subprocess.TimeoutExpired) as exc:
                misses.append(str(exc))
            # Qt renders some localized buttons too small for full-frame OCR.
            # Process only the allowed band; translate back to the current
            # QMP frame. No fixed click coordinates or unrecognized labels.
            cropped=self.out/'controls.png'
            with Image.open(screen) as image:
                band=ImageOps.autocontrast(image.crop((0,anchor,w,h)).convert('L'))
                band.resize((w*2,(h-anchor)*2),Image.Resampling.LANCZOS).save(cropped)
            to_screen=lambda b: (b[0]//2,b[1]//2+anchor,(b[2]+1)//2,(b[3]+1)//2+anchor)
            for mode in (11,6,12):
                try:
                    tsv=read_controls(cropped,mode)
                    return point(tsv,anchor,to_screen)
                except G.AmbiguousControl:
                    raise
                except (ValueError,subprocess.TimeoutExpired) as exc:
                    misses.append(str(exc))
                    if isinstance(exc,ValueError):
                        rows=G.tsv_lines(tsv)
                        if phase=='target-summary' and G.summary_mnemonic_row(rows,w,h,to_screen,G.tsv_lines(tsv,words=True)):
                            mnemonic=True
                        print(f'{phase}: OCR mode {mode} controls: '+repr([line.text for line in rows][-26:]),flush=True)
            if mnemonic:
                return None
            raise ValueError(f'no unique control across full frame and crop: {misses}')
        try:
            original=locate(frame)
        except (ValueError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f'{phase}: cannot locate {labels}: {exc}; OCR: {self.seen[:900]}') from exc
        # Do not send a stale-coordinate click if the UI transitioned on its own.
        self.qmp.query('screendump',filename=str(self.shot))
        if ppm_dimensions(self.shot)!=(w,h):
            raise RuntimeError('Screen dimensions changed before the click')
        current=H.scan_frame(self.shot,11)
        if current is None or not self.predicates[phase](current):
            current=H.scan_frame(self.shot,6)
        if current is None or not self.predicates[phase](current):
            raise ScreenChanged(f'{phase}: screen changed before click; no input sent; OCR: {(current or "")[:350]}')
        fresh=locate(self.shot)
        if original is None and fresh is None and phase=='target-summary' and not double:
            # Only advances to the separate irreversible-confirmation dialog.
            self.qmp.query('send-key',keys=[{'type':'qcode','data':'alt'},
                                           {'type':'qcode','data':'i'}],**{'hold-time':100})
            print('target-summary: invoked the independently revalidated Calamares Install mnemonic',flush=True)
            return
        if original is None or fresh is None:
            raise RuntimeError('Control recognition changed before input')
        x,y=original
        nx,ny=fresh
        if abs(x-nx)>350 or abs(y-ny)>350:
            raise RuntimeError('Control moved before the click; no input was sent')
        x,y=nx,ny
        for _ in range(2 if double else 1):
            self.qmp.query('input-send-event',events=[
                {'type':'abs','data':{'axis':'x','value':x}},
                {'type':'abs','data':{'axis':'y','value':y}},
                {'type':'btn','data':{'button':'left','down':True}},
            ])
            try:
                if press_seconds:
                    time.sleep(press_seconds)
            finally:
                self.qmp.query('input-send-event',events=[
                    {'type':'btn','data':{'button':'left','down':False}},
                ])
            if press_seconds:
                print(dwell_event+' '+json.dumps({
                    'method':'revalidated_mouse_dwell','press_ms':180,'qmp_release_ack':True,
                }),flush=True)
            if double:
                time.sleep(0.09)

    def open_partition_summary(self):
        phase='target-partition'
        self.wait_for(phase,G.target_partition_page,180)
        self.qmp.query('screendump',filename=str(self.shot))
        fresh=H.scan_frame(self.shot,11)
        if fresh is None or not G.target_partition_page(fresh):
            fresh=H.scan_frame(self.shot,6)
        if fresh is None or not G.target_partition_page(fresh):
            raise RuntimeError('Verified blank-disk partition page changed before Next; no input sent')
        self.qmp.query('send-key',keys=[{'type':'qcode','data':'alt'},
                                       {'type':'qcode','data':'n'}],**{'hold-time':100})
        print('MING_QA_STOCK_ACTION Alt+N on freshly verified sole blank-disk partition page',flush=True)
        try:
            return self.wait_for('target-summary',G.target_summary,60)
        except ScreenTimeout:
            # Only retry this nondestructive navigation if the same target
            # partition page is still present. Never press Next from summary.
            self.wait_for(phase,G.target_partition_page,25)
            self.click_label(phase,('下一步','Next'),0.45)
            return self.wait_for('target-summary',G.target_summary,120)

    def start_stock_install(self,disk):
        # Stock Calamares 3.3.14 supports the localized Install action Alt+I.
        # Verify exact live disk+plan independently of the tiny label's OCR.
        allowed=G.stock_erase_summary
        recorded=(self.out/'target-summary.txt').read_text()
        if not allowed(recorded):
            raise RuntimeError('No recorded exact whole-disk Ming OS summary; no input sent')
        self.qmp.query('screendump',filename=str(self.shot))
        fresh=H.scan_frame(self.shot,11)
        if fresh is None or not allowed(fresh):
            fresh=H.scan_frame(self.shot,6)
        if fresh is None or not allowed(fresh):
            raise RuntimeError('Whole-disk summary changed; no input sent')
        inserted=[entry['inserted'] for entry in self.qmp.query('query-block')
                  if entry.get('inserted') and entry['inserted'].get('drv')=='qcow2']
        if len(inserted)!=1 or inserted[0].get('ro') is not False:
            raise RuntimeError('No unambiguous writable QCOW2 QA target; no input sent')
        file=inserted[0].get('file') or inserted[0].get('image',{}).get('filename')
        if not file or Path(file).resolve()!=disk:
            raise RuntimeError('Unexpected attached QCOW2 QA target; no input sent')
        self.qmp.query('send-key',keys=[{'type':'qcode','data':'alt'},
                                       {'type':'qcode','data':'i'}],**{'hold-time':100})
        print('MING_QA_STOCK_ACTION Alt+I on fresh validated whole-disk summary, sole QA disk',flush=True)

    def poweroff(self):
        if self.proc.poll() is None:
            self.qmp.query('system_powerdown')
        if self.proc.wait(timeout=100)!=0:
            raise RuntimeError('Guest did not exit normally after shutdown')


    def finish_install_guest(self):
        """End the stock Live VM without modifying its completed QA disk."""
        complete=(self.out/'complete.txt').read_text()
        if not G.installation_finished(complete):
            raise RuntimeError('Stock completion proof is missing; will not stop the installer')
        try:
            self.poweroff()
            return 'guest-acpi'
        except subprocess.TimeoutExpired:
            print('MING_QA_LIVE_ACPI_TIMEOUT after verified installer completion',flush=True)
        # Calamares has already returned from umount when it shows Finished.
        # Check all guest block writes before/after a pause. Never kill QEMU
        # or repair the target; quit through QMP so QEMU closes its disks.
        def writes():
            return [(row['stats']['wr_operations'],row['stats']['wr_bytes'],
                     row['stats'].get('failed_wr_operations',0))
                    for row in self.qmp.query('query-blockstats')]
        before=writes()
        time.sleep(10)
        self.qmp.query('stop')
        after=writes()
        if not before or before!=after or any(row[2] for row in after):
            raise RuntimeError('Finished guest still has disk writes or block errors')
        try:
            self.qmp.query('quit')
        except RuntimeError as exc:
            # The QMP manual permits EOF before the quit response.
            if not str(exc).startswith('QEMU stopped unexpectedly'):
                raise
        if self.proc.wait(timeout=30)!=0:
            raise RuntimeError('QEMU quit did not exit normally')
        return 'host-qmp-quit-after-stock-umount'


def build_command(ova,iso,disk,code,variables,use_kvm=False):
    return [
        'qemu-system-x86_64','-machine','q35,accel=kvm' if use_kvm else 'q35,accel=tcg',
        '-cpu','host' if use_kvm else 'max','-m','4096','-smp','4',
        '-nic','none','-nodefaults','-no-reboot','-display','none','-device','virtio-vga',
        '-device','qemu-xhci,id=qa_usb','-device','usb-tablet','-qmp','stdio',
        '-serial',f'file:{ova/"serial.log"}',
        '-drive',f'if=pflash,unit=0,format=raw,readonly=on,file={code}',
        '-drive',f'if=pflash,unit=1,format=raw,file={variables}',
        '-drive',f'file={disk},format=qcow2,if=virtio',
        '-boot', 'order=d' if iso else 'order=c',
    ] + (['-cdrom',str(iso)] if iso else [])


@contextmanager
def guest_session(out,iso,disk,code,variables):
    out.mkdir(exist_ok=False)
    use_kvm=os.environ.get('MING_QA_USE_KVM')=='1' and os.access('/dev/kvm',os.R_OK|os.W_OK)
    command=build_command(out,iso,disk,code,variables,use_kvm)
    with (out/'qemu.log').open('w') as log:
        proc=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=log)
        qmp=TrackedQMP(proc)
        try:
            qmp.read(time.monotonic()+30)
            qmp.query('qmp_capabilities')
            memory=qmp.query('query-memory-size-summary')
            kvm=qmp.query('query-kvm')
            if bool(kvm['enabled'])!=use_kvm:
                raise RuntimeError('unexpected accelerator status')
            if memory['base-memory']!=4096*1024**2 or memory.get('plugged-memory'):
                raise RuntimeError(f'invalid memory topology {memory}')
            print(f"MING_QA_STOCK_VM ram_mib=4096 accelerator={'kvm' if use_kvm else 'tcg'} media={bool(iso)}",
                  flush=True)
            (out/'hardware.json').write_text(json.dumps({
                'ram_mib':4096,'firmware':'UEFI','network':'none','iso':bool(iso),
                'disk':'single 36 GiB disposable qcow2','qmp_memory':memory,'kvm':kvm,
            })+'\n')
            yield Guest(qmp,out,proc)
        except BaseException:
            print(f'{out.name} UEFI serial: '+H.tail(out/'serial.log'),file=sys.stderr)
            print(f'{out.name} QEMU diagnostics: '+H.tail(out/'qemu.log'),file=sys.stderr)
            raise
        finally:
            qmp.close()
            if proc.poll() is None:
                H.stop(proc)


def contains(raw,*markers):
    text=G.norm(raw)
    return any(G.norm(x) in text for x in markers)


def desktop_icon(raw):
    return contains(raw,'安装 Ming OS','Install Ming OS') and contains(
        raw,'回收站','文件管理器','File Manager','Trash','主目录',
    )


def start_workload_terminal(guest, transport):
    # Never create an account or enter a password. Once a confirmed Cancel
    # is clicked, look for an existing shell as well as a reopened modal.
    def prefer(text):
        return G.installed_account_intro(text) or bool(G.installed_terminal_identity(text))

    # The stock first-account dialog can retain focus. Observe or dismiss
    # it before launching the terminal, and don't send more global shortcuts
    # once a launch is in flight (slow guests can open duplicate windows).
    terminal_requested=False
    for attempt in range(6):
        phase=f'workload-entry-{attempt}'
        gate=G.WorkloadEntryGate()
        try:
            text=guest.wait_for(phase,gate,14 if not terminal_requested else 55,prefer=prefer)
        except ScreenTimeout:
            if terminal_requested:
                raise
            transport.send_keys(guest.qmp,('ctrl','alt','t'))
            terminal_requested=True
            continue
        if gate.state == 'terminal':
            return text
        if gate.state != 'account':
            break
        guest.predicates[phase]=G.installed_account_intro
        try:
            guest.click_label(phase,('Cancel','取消'),0.35)
        except ScreenChanged as exc:
            print('MING_QA_WORKLOAD_REFRESH '+str(exc),flush=True)
        time.sleep(6)
    raise RuntimeError('Stock installed terminal could not be positively identified')


def focus_workload_terminal(guest, identity):
    def ready(raw):
        return G.installed_terminal_identity(raw)==identity
    for attempt in range(2):
        phase=f'workload-focus-{attempt}'
        guest.wait_for(phase,ready,24,prefer=ready)
        try:
            guest.click_label(phase,(identity,),0.15)
        except ScreenChanged:
            # Only a fresh matching screen can permit another click.
            continue
        return
    raise RuntimeError('Unable to revalidate the idle terminal target before typing')


def run_offline_workload(guest, image, sha, native):
    transport=load('installed_app_transport', HERE/'installed-app-transport.py')
    transport.connect_after_native_proof(guest,image,sha,native)
    observed=start_workload_terminal(guest,transport)
    transport.launch_with_two_receipts(guest,observed,G.installed_terminal_identity,focus=focus_workload_terminal)
    def workload_terminal_result(raw):
        n=G.norm(raw)
        return 'mingqaappsok' in n or 'mingqafixtureerror' in n
    text=guest.wait_for('workload-complete',workload_terminal_result,1050)
    normalized=G.norm(text)
    if 'mingqafixtureerror' in normalized or 'mingqaappsok' not in normalized:
        raise RuntimeError(f'Installed fixture reported failure: {text[-950:]}')
    with (guest.out/'workload-complete.ppm').open('rb') as photo:
        frame=hashlib.file_digest(photo,'sha256').hexdigest()
    print('MING_QA_INSTALLED_WORKLOAD_PROOF '+json.dumps({
        'checked_iso_sha256':native['checked_iso_sha256'],'fixture_sha256':sha,
        'guest_mib':4096,'network':'none','frame_sha256':frame,
        'observed_text':text[:700],
        'scope':'local browser window, document export/reopen and five-minute telemetry; no AI login or recording',
    }),flush=True)

    failures=[]
    def phase_probe(phase, marker, failure_marker, timeout, proof, scope, required=()):
        def result(raw):
            n=G.norm(raw)
            return failure_marker in n or (marker in n and all(k in n for k in required))
        try:
            observed=guest.wait_for(phase,result,timeout,prefer=result)
        except ScreenTimeout as exc:
            failures.append(f'{phase}: {exc}')
            return
        normalized=G.norm(observed)
        if failure_marker in normalized or not all(k in normalized for k in (marker,*required)):
            failures.append(f'{phase}: {observed[-1100:]}')
            return
        with (guest.out/f'{phase}.ppm').open('rb') as picture:
            digest=hashlib.file_digest(picture,'sha256').hexdigest()
        print(proof+' '+json.dumps({
            'checked_iso_sha256':native['checked_iso_sha256'],'fixture_sha256':sha,
            'guest_mib':4096,'network':'none','frame_sha256':digest,
            'observed_text':observed[-1800:],'scope':scope,
        },ensure_ascii=False),flush=True)

    phase_probe('a11y-complete','mingqaaccesskeyboardok','mingqaaccessfailed',290,
        'MING_QA_INSTALLED_BROWSER_A11Y_PROOF',
        'installed browser local synthetic AT-SPI roles, keyboard focus and disclosure; test-process accessibility enabled, not Orca speech',
        ('mingqaaccesstreeok','mingqaaccessdisclosureok'))
    phase_probe('capture-ab-complete','mingqacaptureabok','mingqacaptureabfailed',195,
        'MING_QA_INSTALLED_CAPTURE_AB_PROOF',
        'GStreamer X11 sources only; two samples per arm, no recording, encoding, fidelity or physical PC claim',
        ('mingqaabfulloff','mingqaabfullon','mingqaabsmalloff','mingqaabsmallon'))
    if failures:
        raise RuntimeError(' / '.join(failures))


def normal_desktop_shutdown(guest, disk, native):
    desktop_gui = load('stock_desktop_power', HERE/'stock-desktop-gui.py')
    desktop = lambda raw: not G.reject_during_error(raw) and desktop_gui.desktop(G.norm,raw)
    def watch(phase, predicate, seconds):
        return guest.wait_for(phase,predicate,seconds,prefer=predicate)
    def dimensions():
        return ppm_dimensions(guest.shot)
    def move(x,y,click=False):
        w,h=dimensions()
        if (w,h)!=(1280,800) or not (0<=x<w and 730<=y<h):
            raise RuntimeError('Uncalibrated taskbar surface')
        events=[{'type':'abs','data':{'axis':axis,'value':round(pos*32767/(size-1))}}
                for axis,pos,size in (('x',x,w),('y',y,h))]
        guest.qmp.query('input-send-event',events=events)
        if click:
            guest.qmp.query('input-send-event',events=[
                {'type':'btn','data':{'button':'left','down':True}}])
            try:
                time.sleep(.18)
            finally:
                guest.qmp.query('input-send-event',events=[
                    {'type':'btn','data':{'button':'left','down':False}}])
    try:
        P.planned_click(watch,move,guest.click_label,lambda x,y:move(x,y,True),
                        dimensions,desktop,G.reject_during_error,G.norm,ScreenTimeout)
        ok = P.consume_orderly_exit(guest.qmp,guest.proc,guest.qmp.shutdown)
    except (RuntimeError,ValueError,TimeoutError,subprocess.SubprocessError) as error:
        # Don't output raw OCR strings or account-related screenshots.
        print('MING_QA_COLD_SHUTDOWN '+json.dumps({
            'verified':False,'method':'desktop-menu','error_type':type(error).__name__,
        }),flush=True)
        return False
    if not ok:
        print('MING_QA_COLD_SHUTDOWN {"verified":false,"method":"desktop-menu"}',flush=True)
        return False
    disk_check=subprocess.run(['qemu-img','check','-f','qcow2',str(disk)],
                              capture_output=True,check=False).returncode == 0
    with (guest.out/'stock-shutdown-dialog.ppm').open('rb') as frame:
        digest=hashlib.file_digest(frame,'sha256').hexdigest()
    print('MING_QA_COLD_SHUTDOWN '+json.dumps({
        'verified':disk_check,'method':'desktop-menu','qmp_guest_shutdown':True,
        'exit_code':0,'qcow2_check_no_repair':disk_check,'guest_mib':4096,'network':'none',
        'checked_iso_sha256':native['checked_iso_sha256'],'dialog_frame_sha256':digest,
    }),flush=True)
    return disk_check


def main():
    shutdown_only = len(sys.argv) == 5 and sys.argv[4] == "--stock-shutdown"
    graphical = len(sys.argv) == 5 and sys.argv[4] in ("--stock-gui","--stock-shutdown")
    if (len(sys.argv) not in (4,6) and not graphical) or not re.fullmatch(r'[a-f0-9]{64}',sys.argv[3]):
        raise SystemExit('Usage: stock-install-runner.py VERIFIED_ISO NEW_EVIDENCE_DIR ISO_SHA256 [--stock-gui | --stock-shutdown | FIXTURE_ISO FIXTURE_SHA256]')
    iso=Path(sys.argv[1]).resolve(strict=True)
    with iso.open('rb') as source:
        if hashlib.file_digest(source,'sha256').hexdigest()!=sys.argv[3]:
            raise SystemExit('ISO SHA-256 mismatch')
    base=Path(sys.argv[2]).resolve()
    if any(',' in str(p) for p in (base,iso)):
        raise SystemExit('Invalid QEMU path')
    base.mkdir(mode=0o700,exist_ok=False)
    disk=base/'disposable.qcow2'
    vars=base/'uefi-vars.fd'
    fw=Path(os.environ.get('MING_QA_OVMF_DIR','/usr/share/OVMF'))
    code=fw/'OVMF_CODE_4M.fd'
    shutil.copyfile(fw/'OVMF_VARS_4M.fd',vars)
    subprocess.run(['qemu-img','create','-f','qcow2',str(disk),'36G'],check=True)
    image=json.loads(subprocess.check_output(['qemu-img','info','--output=json',str(disk)],text=True))
    if image['format']!='qcow2' or image['virtual-size']!=36*1024**3 or image.get('backing-filename'):
        raise RuntimeError('QA target is not a new 36 GiB independent qcow2 file')
    with guest_session(base/'install',iso,disk,code,vars) as guest:
        def optical_live(raw):
            boot=base/'install/serial.log'
            with boot.open('rb') as serial:
                return b'UEFI QEMU DVD-ROM' in serial.read(65536) and H.is_desktop(raw)
        text=guest.wait_for('live-entry',optical_live,720)
        if not H.is_live_install_picker(text) and contains(text,'开始设置','开始使用','Get started'):
            guest.click_label('live-entry',('开始设置','开始使用','Get started'))
            guest.wait_for('live-network',lambda t:contains(t,'连接到网络') and contains(t,'跳过'),90)
            guest.click_label('live-network',('跳过','暂时跳过','Skip'))
            guest.wait_for('live-ready',lambda t:contains(t,'一切就绪','All set'),90)
            guest.click_label('live-ready',('完成','开始使用','进入桌面','Done','Get started'))
        # The default boot entry may already open the stock installer chooser.
        # If the actual screen is still the desktop, open the installer once.
        picker = lambda t: G.mode_chooser(t) or H.is_live_install_picker(t)
        entry = guest.wait_for('installer-entry',lambda t:picker(t) or desktop_icon(t),120)
        if not picker(entry):
            guest.click_label('installer-entry',('安装 Ming OS','Install Ming OS'),double=True)
        guest.wait_for('install-mode',picker,120)
        guest.click_label('install-mode',('继续安装',),0.4)
        guest.open_partition_summary()
        guest.start_stock_install(disk)
        # This exact stock candidate sets prompt-install:false. The validated
        # Install action above is the only confirmation. Low resolution OCR of
        # progress text is diagnostic, not a requirement to keep waiting.
        # Success still requires the stock Finished screen.
        def finished(t):
            if G.confirmation_page(t):
                raise RuntimeError('Unexpected confirmation in stock prompt-install:false build')
            return G.installation_finished(t)
        # Preserve a hard deadline while the emulated disk is writing.
        guest.wait_for('complete',finished,5400)
        with (base/'install/complete.ppm').open('rb') as complete_picture:
            complete_digest=hashlib.file_digest(complete_picture,'sha256').hexdigest()
        print('MING_QA_STOCK_COMPLETE '+json.dumps({
            'checked_iso_sha256':sys.argv[3],'guest_mib':4096,'network':'none',
            'stock_disposable_disk_gib':36,'completion_frame_sha256':complete_digest,
            'cold_boot_not_yet_tested':True,
        }),flush=True)
        shutdown_mode=guest.finish_install_guest()
    subprocess.run(['qemu-img','check','-f','qcow2',str(disk)],check=True)
    print('MING_QA_INSTALL_VM_CLOSED '+json.dumps({
        'method':shutdown_mode,'qcow2_check':'passed, no repair',
        'checked_iso_sha256':sys.argv[3],
    }),flush=True)
    gui_ok = True
    with guest_session(base/'cold',None,disk,code,vars) as guest:
        def installed_ready(t):
            try:
                serial=(base/'cold/serial.log').read_text(errors='replace')
            except OSError:
                return False
            return G.native_disk_boot(serial) and G.installed_desktop_ready(t)
        guest.wait_for('native-installed-ui',installed_ready,720)
        with (base/'cold/native-installed-ui.ppm').open('rb') as native_picture:
            native_digest=hashlib.file_digest(native_picture,'sha256').hexdigest()
        native={
            'checked_iso_sha256':sys.argv[3],'guest_mib':4096,'network':'none',
            'native_disk_uefi':True,'media_on_cold_boot':False,'installed_frame_sha256':native_digest,
        }
        print('MING_QA_NATIVE_COLD_READY '+json.dumps(native),flush=True)
        if graphical:
            native['new_disposable_disk_gib'] = image['virtual-size'] // (1024**3)
            load('stock_oobe_ui', HERE/'stock-oobe-ui.py').complete_first_run(guest, G, H, native)
            gui_ok = load('stock_desktop_gui', HERE/'stock-desktop-gui.py').observe(guest, G, native, shutdown_only=shutdown_only)
        elif len(sys.argv)==6:
            run_offline_workload(guest,Path(sys.argv[4]),sys.argv[5],native)
        print('MING_QA_INSTALL_PROOF '+json.dumps({
            'checked_iso_sha256':sys.argv[3], 'installed_blank_36g':True,'native_disk_uefi':True,
            'guest_mib':4096,'network':'none','media_on_cold_boot':False,
            'scope':'stock installation and installed boot UI; no app, account or hardware claim',
        }),flush=True)
        if shutdown_only:
            shutdown_ok=normal_desktop_shutdown(guest,disk,native)
        else:
            shutdown_ok = False
            try:
                guest.poweroff()
                shutdown_ok = True
            except (subprocess.TimeoutExpired, RuntimeError) as exc:
                print('MING_QA_COLD_SHUTDOWN '+json.dumps({
                    'verified':False, 'error_type':type(exc).__name__,
                }),flush=True)
            else:
                print('MING_QA_COLD_SHUTDOWN {"verified":true,"method":"guest-acpi"}',flush=True)
    if not gui_ok or not shutdown_ok:
        raise RuntimeError('Stock acceptance still open; GUI and graceful shutdown have independent results')


if __name__=='__main__':
    main()
