"""Read-only QMP boot-animation lab for a pinned Ming image; no production actions."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
from witness import match_logo, witnessed_pair, textlike

TOOLS = HERE.parents[1]
sys.path[:0] = [str(TOOLS/'vm27'),str(TOOLS/'qa/secure-boot27'),str(TOOLS/'iso27')]
import run
import installed
import measure
from graphics_probe import english

MEDIA, REPORT = Path('/media'),Path('/report')
MARK = Image.open(TOOLS/'iso27/bootsplash/watermark.png').convert('RGBA')
LIVE = r'选择安装方式|选择安装位置|继续试用|当前不会写入磁盘'
LOG = re.compile(r'starting|started|reachedtarget|mounting|mounted|systemd|linuxversion|loadinginitialramdisk|kernelcommandline|commandline|filesystem|live-boot|initramfs',re.I)


def write(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def photo(vm):
    vm.alive()
    raw=vm.work/'boot-qmp.ppm'
    vm.call('screendump',filename=str(raw))
    with Image.open(raw) as source:
        return source.convert('RGB')


def record_image(img,path):
    # Save the entire actual QMP frame; no cropping, overlays, retouching.
    img.save(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def observe_loop(vm, report, phase, *, toggle=False):
    started=time.monotonic()
    first=None
    count=0
    while time.monotonic()-started<90:
        frame=photo(vm)
        now=time.monotonic()
        mask=match_logo(frame,MARK)
        count+=1
        if mask:
            if first:
                dt=now-first[0]
                facts=witnessed_pair(first[1],frame,MARK,dt)
                if facts:
                    facts.update(samples=count,first_s=round(first[0]-started,3),
                                 second_s=round(now-started,3),images=[
                                 record_image(first[1],report/(phase+'-frame-1.png')),
                                 record_image(frame,report/(phase+'-frame-2.png'))])
                    write(report/(phase+'-animation.json'),facts)
                    if toggle:
                        vm.key('esc')
                        logs=sample_logs(vm,report,phase+'-escape',seconds=10)
                        require(logs['startup_text'],'Esc did not show textual startup messages')
                    return
                if dt>6:
                    first=(now,frame)
            else:
                first=(now,frame)
        time.sleep(.12)
    write(report/(phase+'-animation.json'),dict(samples=count,passed=False,
          classified_logo=first is not None))
    if first:
        record_image(first[1],report/(phase+'-single-boot-frame.png'))
    raise RuntimeError('two real Ming Plymouth frames not observed: '+phase)


def sample_logs(vm,report,phase,*,seconds, sample_no_logo=False):
    """Fast private sampling first, OCR afterward so early boot isn't missed."""
    began=time.monotonic()
    candidates=[]
    count=0
    seen_logo=False
    previous=None
    last_kept=-1.0
    while time.monotonic()-began<seconds:
        frame=photo(vm)
        t=time.monotonic()-began
        count+=1
        logo=match_logo(frame,MARK)
        seen_logo |= bool(logo)
        # Keep up to a small bounded set of distinct, text-like screen states.
        if not logo and textlike(frame) and t-last_kept>.55:
            sample=hashlib.sha256(frame.tobytes()).hexdigest()
            if sample != previous:
                if len(candidates)==12:
                    # Keep the first two possible early boot/escape states.
                    candidates.pop(2)
                candidates.append((t,frame.copy()))
                previous=sample
                last_kept=t
        time.sleep(.16)
    result=dict(startup_text=False,sampled_frames=count,observed_s=round(time.monotonic()-began,2),
                branded_animation_seen=seen_logo)
    for t,im in candidates:
        data=io.BytesIO()
        im.save(data,format='PNG')
        try:
            out=subprocess.check_output(['tesseract','stdin','stdout','-l','eng','--psm','11'],
                                        input=data.getvalue(),stderr=subprocess.DEVNULL,timeout=7)
        except subprocess.TimeoutExpired:
            continue
        text=re.sub(r'\s+','',out.decode('utf-8','replace'))
        matches=sorted(set(m.group().lower() for m in LOG.finditer(text)))
        if matches and (len(matches)>1 or matches[0] in ('systemd','kernelcommandline','linuxversion','initramfs')):
            result.update(startup_text=True,match_classes=matches,sample_at_s=round(t,3),
                          image_sha256=record_image(im,report/(phase+'-messages.png')))
            break
    write(report/(phase+'-messages.json'),result)
    if sample_no_logo:
        require(not seen_logo,'diagnostic mode unexpectedly displayed Ming splash')
    return result


def select_menu(vm,report,mode):
    require(mode in ('compat','diagnostics'),'unexpected GRUB action')
    until=time.monotonic()+40
    while time.monotonic()<until:
        image=vm.capture('private-menu')
        try:
            text=english(image)
        except subprocess.TimeoutExpired:
            continue
        if 'compatib' in text and 'graphics' in text and ('install' in text or 'startup' in text):
            shutil.copyfile(image,report/(mode+'-menu.png'))
            for _ in range(1 if mode=='compat' else 2):
                vm.key('down')
            selected=vm.capture('private-menu-selected')
            shutil.copyfile(selected,report/(mode+'-menu-selected.png'))
            require('compatib' in english(selected),'GRUB menu no longer visible')
            vm.key('ret')
            return
        time.sleep(.08)
    raise RuntimeError('verified GRUB menu not observed')


def preserve_serial(vm,report,phase,filename=None):
    path=vm.work/((filename or phase)+'.serial')
    if path.is_file() and not path.is_symlink():
        require(path.stat().st_size <= 4*1024*1024,'excessive boot serial output')
        target=report/(phase+'.serial')
        shutil.copyfile(path,target)
        data=target.read_text(errors='replace')
        # Serial captured only from newly-created offline disposable guests,
        # not from a personal machine, application or authentication terminal.
        facts=measure.evidence(data)
        facts['contains_kernel_cmdline']=bool(re.search('(?:Kernel )?[Cc]ommand line:',data))
        facts['logs_requested']=bool(re.search(r'\bnosplash\b.*\bsystemd.show_status=true\b',data))
        facts['bytes']=target.stat().st_size
        write(report/(phase+'-serial.json'),facts)
        return facts
    return dict(bytes=0)


def optical(iso,report,firmware,mode):
    report.mkdir()
    with tempfile.TemporaryDirectory(prefix='ming27-boot-',dir='/tmp') as temp:
        work=Path(temp)
        private=work/'evidence'
        private.mkdir()
        vm=run.VM(work,private,firmware,2048)
        try:
            vm.boot(mode,iso)
            require(vm.call('query-kvm')['enabled'] is True,'not KVM')
            disks=[d['inserted'] for d in vm.call('query-block') if 'inserted' in d and
                   not d['inserted']['file'].endswith('.fd')]
            require({(d['file'],d['drv'],d['ro']) for d in disks} ==
                    {(str(iso),'raw',True),(str(vm.disk),'qcow2',False)},'unexpected virtual media')
            shutil.copyfile(private/(mode+'-media.json'),report/'media.json')
            if mode=='normal':
                observe_loop(vm,report,mode,toggle=True)
            else:
                select_menu(vm,report,mode)
                text=sample_logs(vm,report,mode,seconds=(25 if mode=='diagnostics' else 20),sample_no_logo=True)
                if mode=='diagnostics':
                    require(text['startup_text'],'text boot entry has no verified console messages')
            found=vm.wait('private-live',LIVE,110,2)
            pic=private/'private-live.png'
            if mode=='compat':
                require('cairo' in found.casefold() or 'cairo' in english(pic),
                        'missing actual compatibility graphics software renderer')
            shutil.copyfile(pic,report/'live.png')
            facts=preserve_serial(vm,report,mode)
            if mode=='diagnostics':
                require(facts.get('logs_requested'),'serial lacks explicit diagnostic kernel arguments')
            write(report/'result.json',dict(passed=True,mode=mode,firmware=firmware,
                                          live_ui=True,installation=False,serial=facts))
        finally:
            vm.stop()
            if getattr(vm,'sock',None):
                vm.stream.close()
                vm.sock.close()
            preserve_serial(vm,report,mode)


def pin():
    request=(HERE/'request').read_text()
    require(re.fullmatch(r'[1-9][0-9]{5,16} [a-f0-9]{40} [a-f0-9]{64} [1-9][0-9]{8,9}\n',request),'bad media pin')
    number,commit,digest,size=request.split()
    require(commit==os.environ.get('CANDIDATE_SHA'),'candidate pin differs from fetched artifact')
    iso=run.verified_iso(MEDIA)
    build=json.loads((MEDIA/'build.json').read_bytes())
    require((build['version'],build['profile'],build['source_commit'],build['iso_sha256'],build['iso_size'])
            == ('27.0.0','release-candidate',commit,digest,int(size)),'unexpected image')
    profile=json.loads((MEDIA/'profile.json').read_bytes())
    proof=MEDIA/'live-efi.json'
    require(profile['run']==int(number) and proof.is_file() and not proof.is_symlink() and
            profile['live_efi_sha256']==measure.digest(proof),'missing signed Live provenance')
    inv=json.loads(proof.read_bytes())
    require(inv['commit']==commit and inv['boot_payloads_sha256']==profile['boot_payloads_sha256']==
            measure.digest(MEDIA/'sources/boot-payloads.json'),'different source receipt')
    return iso,build,inv


def secure(iso,build,proof,report):
    require(shutil.disk_usage('/tmp').free>=30*1024**3,'private sparse disk space unavailable')
    report.mkdir()
    with tempfile.TemporaryDirectory(prefix='ming27-splashsecure-',dir='/tmp') as temp:
        work=Path(temp)
        private=work/'evidence'
        private.mkdir()
        shutil.copyfile(MEDIA/'build.json',private/'build.json')
        measure.REPORT=private
        installed.REPORT=private

        class SecureAnimationVM(installed.EnrolledVM):
            def boot(self,name,iso=None):
                super().boot(name,iso)
                observe_loop(self,report,name)
                preserve_serial(self,report,name)
                if name=='installed':
                    # Validate the normal greeter before injecting any credentials.
                    self.wait('startup-greeter',r'欢迎回来|mingtester|输入登录密码|登录密码|登录账户',90,1)
                    shutil.copyfile(private/'startup-greeter.png',report/'greeter.png')

        vm=SecureAnimationVM(work,private,iso)
        try:
            try:
                run.exercise(vm,iso,1)
            except installed.FirstLogin:
                # Existing isolated secure checker reads real EFI vars and
                # lockdown, confirms root UUID and disk-only signed boot.
                installed.observe(vm)
            else:
                raise RuntimeError('missing disk-only first login')
            runtime=installed.inspect_disk(vm,build,proof)
            for name in ('firmware','live-media','installed-media','runtime','installed-chain','after'):
                shutil.copyfile(private/(name+'.json'),report/(name+'.json'))
            shutil.copyfile(private/'live.png',report/'live.png')
            write(report/'result.json',dict(passed=True,mode='secure-install',runtime=runtime,
                  disk_only_login=True,secure_boot_installed_verified=True,physical_hardware=False))
        finally:
            vm.stop()
            for phase in ('live','installed'):
                preserve_serial(vm,report,phase)


if __name__=='__main__':
    arg=argparse.ArgumentParser()
    arg.add_argument('lane',choices=('bios','uefi','secure-install'))
    args=arg.parse_args()
    require(Path('/.dockerenv').is_file() and Path.cwd()==Path('/src') and os.geteuid()!=0 and
            set(os.listdir('/sys/class/net'))=={'lo'} and os.environ.get('CI')=='true',
            'offline non-root QA container only')
    os.umask(0o077)
    iso,build,proof=pin()
    write(REPORT/'build.json',build)
    results=[]
    jobs=['secure-install'] if args.lane=='secure-install' else ['normal','compat','diagnostics']
    for job in jobs:
        report=REPORT/job
        # One failed mode never suppresses independent diagnostic results.
        try:
            if job=='secure-install':
                secure(iso,build,proof,report)
            else:
                optical(iso,report,args.lane,job)
            results.append(dict(mode=job,passed=True))
        except Exception as error:
            results.append(dict(mode=job,passed=False,error=type(error).__name__,detail=str(error)))
        write(REPORT/'result.json',dict(lane=args.lane,results=results,
                                      passed=all(i['passed'] for i in results),production=False))
    require(all(i['passed'] for i in results),'a boot-animation witness is incomplete')
