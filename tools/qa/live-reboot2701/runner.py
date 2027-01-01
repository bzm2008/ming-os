"""Exercise the retail installer *Finish / Reboot now* checkbox, not ACPI poweroff.

Frozen signed media, blank isolated QEMU guest only. No actual OS files changed,
no host devices or networks. Retain bounded screenshots and classified serial
markers, not credentials or raw logs. The same pflash is observed read-only.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import traceback
from unittest.mock import patch
from PIL import Image, ImageChops

TOOLS = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(TOOLS/'qa/mbr2701'), str(TOOLS/'vm27')]
# This file is __main__, so runner resolves to the original approved MBR QA helper.
import runner as mbr
import run
from update_fixture import require

COMMIT='5669ed59e2f33d0004cc076e3dfb1892e824be9c'
ISO_SHA='74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a'
ISO_SIZE=1860415488
PIN=('52952548523', COMMIT, ISO_SHA, ISO_SIZE)
BRANCH='refs/heads/dot/2701-live-reboot-qa-20270101'


def nvram(path):
    """Use the same read-only firmware library as the signed-install QA."""
    from virt.firmware.varstore import autodetect
    before=hashlib.sha256(path.read_bytes()).hexdigest()
    variables=autodetect.open_varstore(str(path)).get_varlist()
    def order(name):
        if name not in variables: return []
        raw=bytes(variables[name].data)
        require(len(raw)%2==0 and len(raw)<=1024,'bad boot order length')
        return ['Boot%04X'%num[0] for num in struct.iter_unpack('<H',raw)]
    entries={}
    for key in variables:
        if not re.fullmatch(r'Boot[0-9A-F]{4}',key): continue
        raw=bytes(variables[key].data)
        require(len(raw)>=8,'short load option')
        attrs,length=struct.unpack_from('<IH',raw)
        sep=next((i for i in range(6,len(raw)-1,2) if raw[i:i+2]==b'\0\0'),None)
        require(sep is not None and sep+2+length<=len(raw),'invalid load option')
        label=raw[6:sep].decode('utf-16le','replace')[:120]
        device_path=raw[sep+2:sep+2+length]
        shim=r'\EFI\Ming_OS\shimx64.efi'.encode('utf-16le').lower() in device_path.lower()
        fallback=r'\EFI\BOOT\BOOTX64.EFI'.encode('utf-16le').lower() in device_path.lower()
        entries[key]={'label':label,'active':bool(attrs&1),'ming_shim':shim,'fallback':fallback}
    boot_order=order('BootOrder')
    require(before==hashlib.sha256(path.read_bytes()).hexdigest(),'NVRAM read modified template')
    return {'sha256':before,'BootOrder':boot_order,'BootNext':order('BootNext'),
            'BootCurrent_persistent':order('BootCurrent'),'entries':entries,
            'first_active_entry':next((k for k in boot_order if entries.get(k,{}).get('active')),None),
            'ming_registered':[k for k,v in entries.items() if v['ming_shim'] and v['active']]}


def serial_markers(path):
    raw=path.read_bytes() if path.is_file() else b''
    text=raw.decode('utf-8','replace')
    markers={
      'systemd_shutdown':r'systemd-shutdown', 'sync':r'syncing filesystems|syncing block devices',
      'unmount':r'unmounting|unmounted|all filesystems unmounted', 'reboot':r'reboot: restarting system|rebooting',
      'stop_job':r'a stop job is running|stop job', 'media_prompt':r'please remove|remove the live|remove.*installation medium',
      'timed_out':r'timed out|timeout stopping', 'kernel_panic':r'kernel panic', 'blocked_task':r'blocked for more than|soft lockup',
      'partition_error':r'invalid partition table', 'efivars':r'efivars',
    }
    return {'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest(),
            'matches':{key:len(re.findall(expr,text,re.I)) for key,expr in markers.items()},
            'known_units':sorted({m[0] for m in re.findall(r'\b([a-zA-Z0-9_.@:-]{2,80}\.(service|mount|scope|socket))\b',text[-24000:])})[:40]}


class Probe(mbr.Probe):
    def wait(self,name,*args,**kwargs):
        if name=='finished':
            require(json.loads((self.out/'wizard.json').read_bytes())['chosen']=='clean','wrong policy')
            self.report['whole_disk_selected']=True
            mbr.save(self,'installer-running')
        result=run.VM.wait(self,name,*args,**kwargs)
        if name=='finished':
            self.report['finished_screen']=True
            mbr.save(self,'installer-finished')
        return result

    def boot(self,name,iso=None):
        # Do not pass QEMU's -boot order=c (or explicit bootindex) for the
        # installed phase: let the actual saved UEFI BootOrder choose.
        original=subprocess.Popen
        def launch(args,*rest,**kwargs):
            if name=='installed' and isinstance(args,list) and args[0]=='qemu-system-x86_64':
                where=args.index('-boot')
                require(args[where+1]=='order=c' and not any('bootindex=' in str(x) for x in args),'unexpected forced boot')
                args=args[:where]+args[where+2:]
                self.report['default_firmware_boot_no_override']=True
            return original(args,*rest,**kwargs)
        with patch.object(run.subprocess,'Popen',launch):
            super().boot(name,iso)


def screenshot(vm,name):
    path=vm.capture(name)
    shutil.copyfile(path,vm.proof/path.name)
    (vm.proof/path.name).chmod(0o644)
    return path


def close_monitor(vm):
    for name in ('stream','sock'):
        try: getattr(vm,name).close()
        except (AttributeError,OSError,ValueError): pass


def checked_reboot(vm, secret, _cycles):
    # The exact retail SATA fixture's finished.png has visible unchecked
    # "现在重启" and Finish at these coordinates in the fixed 1280x800 guest.
    require(vm.size==(1280,800) and vm.report['finished_screen'],'not complete screen')
    finished=screenshot(vm,'reboot-now-before')
    # Two actual exact retail frames (52955110693 SATA and our 53092757957
    # UEFI NVMe) were human-reviewed: installation succeeded, the checkbox
    # is visibly unchecked, and Finish is enabled at these coordinates.
    # Their three local RGB regions are byte-for-byte identical. Keep the
    # original screenshot OCR completion gate in VM.wait, but don't rely on
    # OCR's small-font recognition of the extra checkbox label.
    reviewed = {
        (688,420,780,441):'2b21dc2b34d6a0423d05ea53a65a7ea308054b9b8e88f9987fa4ba0919fc22eb',
        (670,266,786,299):'3465952ff678b7de74088f9e3e9369f54423b330ac0457d9e7181b1764f67f32',
        (1060,617,1145,652):'07a1971009a432611c355aeb6a9233db1665f2a7140410ac2b3f8644186e5e41',
    }
    with Image.open(finished) as im:
        im=im.convert('RGB')
        require(all(hashlib.sha256(im.crop(r).tobytes()).hexdigest()==sha for r,sha in reviewed.items()),
                'finished controls differ from both reviewed exact retail frames')
        box=im.crop((691,423,706,438))
    vm.report['reviewed_final_controls']=list(reviewed.values())
    vm.click(698,430)
    time.sleep(.35)
    marked=screenshot(vm,'reboot-now-checked')
    with Image.open(marked) as im: new=im.convert('RGB').crop((691,423,706,438))
    require(ImageChops.difference(box,new).getbbox() is not None,'checkbox did not change')
    before_dark=sum(max(pixel)<120 for pixel in box.getdata())
    after_dark=sum(max(pixel)<120 for pixel in new.getdata())
    require(after_dark>before_dark+5,'checkbox not visibly checked')
    vm.report['selected_checkbox']=dict(before_dark=before_dark,after_dark=after_dark)
    mbr.save(vm,'before-ui-reboot')
    # Exact action under investigation. No ACPI signal, guest shell command,
    # Enter, or forced host reset during this waiting interval.
    start=time.monotonic()
    vm.click(1103,633)
    ret=None
    for index, budget in enumerate((2,3,5,10,20,30,40,40)):
        try:
            ret=vm.proc.wait(timeout=budget)
            break
        except subprocess.TimeoutExpired:
            try: screenshot(vm,'live-reboot-wait-%02d'%index)
            except (ConnectionError,RuntimeError,OSError):
                if vm.proc.poll() is None: raise
                ret=vm.proc.poll(); break
    elapsed=round(time.monotonic()-start,2)
    events=list(vm.terminal_events)
    if ret is not None:
        for line in vm.stream:
            event=json.loads(line)
            if event.get('event') in ('SHUTDOWN','RESET'):events.append(event)
    guest_reset=ret==0 and any(e.get('event') in ('SHUTDOWN','RESET') and e.get('data',{}).get('guest') is True and e['data'].get('reason')=='guest-reset' for e in events)
    vm.report['live_reboot']={'elapsed_seconds':elapsed,'process_exit':ret,'events':events,
                              'guest_reset':guest_reset,'no_second_input':True,
                              'timeout':ret is None,'serial':serial_markers(vm.work/'live.serial')}
    mbr.save(vm,'observed-reboot')
    if ret is None:
        # The only forced action is stopping the disposable private QEMU
        # after the observed timeout. It is never recorded as a clean reboot.
        vm.stop()
    close_monitor(vm)
    if vm.firmware=='uefi':vm.report['nvram_after_live']=nvram(vm.work/'nvram.fd')
    try:
        mbr.readback(vm)
        vm.report['preboot_readback_verified']=True
    except Exception as error:
        vm.report['preboot_readback_error']=type(error).__name__
        if guest_reset: raise
    mbr.save(vm,'before-default-disk-boot')
    # The test removes the verified optical medium only after the QEMU reset
    # or timed-out disposable guest is no longer running. Save same NVRAM.
    vm.boot('installed')
    run.signin(vm,secret,True)
    vm.report['disk_only_login']=True
    mbr.save(vm,'default-disk-login')
    run.normal_power(vm,'shutdown')
    vm.report['desktop_shutdown']=True
    if vm.firmware=='uefi': vm.report['nvram_after_installed']=nvram(vm.work/'nvram.fd')
    vm.report['installed_serial']=serial_markers(vm.work/'installed.serial')
    mbr.save(vm,'completed')


def main():
    folder=Path(sys.argv[1]); firmware=sys.argv[2]
    require(__debug__ and sys.platform=='linux' and os.geteuid()==0 and sys.flags.isolated and
            folder==Path('/home/runner/work/_temp') and folder.resolve()==folder and
            socket.if_nameindex()==[(1,'lo')] and os.environ.get('CI')=='true' and
            os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('GITHUB_REPOSITORY')=='bzm2008/ming-os' and
            os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted' and os.environ.get('GITHUB_REF')==BRANCH and
            Path('/dev/kvm').is_char_device() and firmware in ('bios','uefi'),'host boundary')
    os.environ['CANDIDATE_SHA']=COMMIT
    if firmware=='uefi':os.environ['MING_UEFI_NVME']='1'
    media=folder/'media';iso=run.verified_iso(media)
    identity=json.loads((media/'build.json').read_bytes())
    require(identity['iso_sha256']==ISO_SHA and identity['iso_size']==ISO_SIZE and identity['source_commit']==COMMIT and identity['version']=='27.0.1','retail identity')
    proof=folder/'live-reboot-proof';proof.mkdir(mode=0o755);proof.chmod(0o755)
    with tempfile.TemporaryDirectory(prefix='ming27-',dir='/tmp') as directory:
        work=Path(directory);private=work/'private';private.mkdir(mode=0o700)
        shutil.copyfile(media/'build.json',private/'build.json')
        vm=Probe(work,private,firmware,4096,disk_gib=64 if firmware=='uefi' else 32)
        vm.bus='nvme' if firmware=='uefi' else 'sata';vm.proof=proof
        vm.report=dict(passed=False,firmware='OVMF' if firmware=='uefi' else 'SeaBIOS',controller=vm.bus,
                       gib=vm.disk_gib,iso_run=PIN[0],**identity,qa_commit=os.environ['GITHUB_SHA'],
                       physical=False,guest_network=False,qa_only=True)
        vm.metrics=vm.extended=vm.interaction_check=vm.observe_display=False
        vm.performance_check=None
        if firmware=='uefi':vm.report['nvram_template']=nvram(work/'nvram.fd')
        mbr.save(vm,'verified')
        try:
            with patch.object(mbr,'pin',lambda:PIN),patch.object(run,'cold_boot',checked_reboot):
                run.exercise(vm,iso,1)
        except Exception as error:
            vm.report['error']={'type':type(error).__name__,'lines':[(Path(f.filename).name,f.lineno) for f in traceback.extract_tb(error.__traceback__)[-6:]]}
        finally:
            vm.stop();close_monitor(vm)
            for name in ('finished','live','summary','layout','greeter','desktop'):
                file=private/(name+'.png')
                # No account entry forms, raw logs or terminal screenshots.
                if file.is_file() and (name!='greeter' or not vm.report.get('disk_only_login')):
                    # Greeter is only before credential entry; otherwise omit it.
                    if name=='greeter':continue
                    shutil.copyfile(file,proof/file.name);(proof/file.name).chmod(0o644)
            vm.report['passed']=bool(vm.report.get('live_reboot',{}).get('guest_reset') and
                vm.report.get('preboot_readback_verified') and vm.report.get('default_firmware_boot_no_override') and
                vm.report.get('disk_only_login') and vm.report.get('desktop_shutdown') and 'error' not in vm.report)
            mbr.save(vm,'complete' if vm.report['passed'] else 'diagnostic')
        require(vm.report['passed'],'immediate reboot or disk-only login incomplete; see proof')

if __name__=='__main__':main()
