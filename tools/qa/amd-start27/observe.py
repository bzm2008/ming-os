"""Ephemeral image copy only. Emit installer stage enums, never a raw log or an install result."""
from pathlib import Path
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time

SRC=Path(__file__).resolve().parents[3]
PIN='a7f9e8b49d0be2a2066ae8d1f707f8657c6efc17'
SHA='596f7840321e04a463871c62c1b099bab5bf4feff35291be9152a9e26f1cebe2'
STAGES=('launch','policy','mode','receipt','version','calamares','standard','glx','softglx','softpipe','softwareqt','softresult','exit')
TAGS=('fatal','qt','modules','dbus','display','partition','denied','illegal','config','warning','storage','oserror',
      'kernel_signal','loader','libc','libqt','icudata','libstd','opengl','libcalamares','graphics','no_log','llvm','mesa','softgl','llvmpipe','softpipe')


def require(ok):
    if not ok:
        raise RuntimeError('unexpected diagnostic environment')


def instrument(source):
    # PolicyKit entry, UID, signature of the input file, live boot, firmware,
    # mode, exclusive lock and receipt checks are unchanged. Observe the helper
    # only within the newly built, deliberately non-deliverable diagnostic copy.
    source=source.replace('set -euo pipefail\n','''set -euo pipefail
[[ $(cat /sys/class/dmi/id/sys_vendor) == QEMU && -f /run/live/medium/.disk/ming-boot-observation ]]
phase=launch
report() {
    local n=$?
    trap - EXIT
    printf 'MINGLAB_STAGE=%s/%d;\n' "$phase" "$n" >/dev/ttyS0
    exit "$n"
}
trap report EXIT
printf 'MINGLAB_STAGE=launch/0;\n' >/dev/ttyS0
''',1)
    for label,needle in [('policy','install -d -m755'),('mode','/usr/local/sbin/ming-install-mode write'),
                         ('receipt','/usr/local/sbin/ming-installer-verify receipt')]:
        require(source.count(needle)==1)
        source=source.replace(needle,'phase='+label+'\nprintf "MINGLAB_STAGE='+label+'/0;" >/dev/ttyS0\n'+needle)
    command='exec /usr/bin/calamares > /run/ming-installer/calamares.log 2>&1'
    require(source.count(command)==1)
    block=r'''phase=calamares
printf 'MINGLAB_STAGE=calamares/0;' >/dev/ttyS0
set +e
# The unmodified launch runs first (no --version, no renderer variables).
# Only a repeatable early crash permits the offline render comparison.
ulimit -c 0
/usr/bin/calamares > /run/ming-installer/calamares.log 2>&1
status=$?
printf 'MINGLAB_STAGE=standard/%d;' "$status" >/dev/ttyS0
phase=exit
log=/run/ming-installer/calamares.log
if [[ -f $log && ! -L $log ]]; then
    tag() { if grep -aiEq "$2" "$log"; then printf 'MINGLAB_TAG=%s;' "$1" >/dev/ttyS0; fi; }
    tag fatal 'fatal|exception|terminate|assert'
    tag qt 'Qt[.:0-9]|qml'
    tag modules 'module|plugin'
    tag dbus 'd-bus|dbus'
    tag display 'display|xcb|x11'
    tag partition 'parted|kpmcore|partition'
    tag denied 'denied|not permitted|polkit'
    tag illegal 'illegal instruction|invalid opcode'
    tag config 'config|yaml'
    tag warning 'warn'
    tag storage 'filesystem|mount'
    tag oserror 'could not|not found|unable to|failed to'
fi
[[ -s $log ]] || printf 'MINGLAB_TAG=no_log;' >/dev/ttyS0
# Collect only a fixed family name for our disposable installer. Do not
# forward any raw journal line, processor state, address or application text.
classify() {
    case "$1" in
        *ld-linux*|*ld-2.*) family=loader ;;
        *libc.so*|*libc-2.*) family=libc ;;
        *libQt*) family=libqt ;;
        *libicu*) family=icudata ;;
        *libstdc++*) family=libstd ;;
        *libLLVM*) family=llvm ;;
        *libGL*|*libEGL*|*swrast*|*libgallium*) family=opengl ;;
        *libcalamares*) family=libcalamares ;;
        *libxcb*|*libX11*) family=graphics ;;
        *) family=kernel_signal ;;
    esac
    printf 'MINGLAB_TAG=%s;' "$family" >/dev/ttyS0
}
while IFS= read -r row; do
    case "$row" in *calamares*segfault*|*calamares*trap*) classify "$row" ;; esac
done < <(dmesg --notime 2>/dev/null)
if [[ $status == 139 ]]; then
    for driver in llvmpipe softpipe; do
        if [[ $driver == llvmpipe ]]; then stage=glx; else stage=softglx; fi
        info=$(GALLIUM_DRIVER="$driver" timeout 25s /usr/bin/glxinfo -B 2>/dev/null)
        printf 'MINGLAB_STAGE=%s/%d;' "$stage" "$?" >/dev/ttyS0
        if grep -qi "renderer.*$driver" <<<"$info"; then
            printf 'MINGLAB_TAG=%s;' "$driver" >/dev/ttyS0
        fi
        unset info
    done
    printf 'MINGLAB_STAGE=softpipe/0;' >/dev/ttyS0
    GALLIUM_DRIVER=softpipe /usr/bin/calamares > /run/ming-installer/calamares.soft.log 2>&1
    status=$?
    printf 'MINGLAB_STAGE=softresult/%d;' "$status" >/dev/ttyS0
    if [[ $status == 139 ]]; then
        printf 'MINGLAB_STAGE=softwareqt/0;' >/dev/ttyS0
        QT_QUICK_BACKEND=software /usr/bin/calamares > /run/ming-installer/calamares.qt.log 2>&1
        status=$?
    fi
fi
exit "$status"'''
    return source.replace(command,block)


def prepare(work):
    require(os.geteuid()==0 and work.parent==Path(os.environ['RUNNER_TEMP']).resolve())
    root=work/'extracted'
    launch=root/'usr/local/sbin/ming-live-install'
    require(launch.is_file() and launch.resolve()==launch and launch.stat().st_nlink==1)
    require(launch.read_bytes()==(SRC/'tools/iso27/ming-live-install').read_bytes())
    require(json.loads((root/'etc/ming-os-build.json').read_text())['source_commit']==PIN)
    launch.write_text(instrument(launch.read_text()))


def summary(raw):
    stages=[(s.decode(),int(code)) for s,code in re.findall(rb'MINGLAB_STAGE=([a-z]{1,14})/([0-9]{1,3});',raw)
            if s.decode() in STAGES and int(code)<=255][:16]
    tags=[t.decode() for t in re.findall(rb'MINGLAB_TAG=([a-z]{1,12});',raw) if t.decode() in TAGS][:12]
    return dict(stages=stages,tags=tags)


def observe(work,profile):
    require(os.geteuid()!=0 and profile in ('amd-fx','amd-piledriver'))
    sys.path.insert(0,str(SRC/'tools/vm27'))
    from run import VM, verified_iso
    from installer_view import location, mode
    from PIL import Image
    from performance_beta2 import frame
    from update_gui import ocr
    media=work/'media'
    image=work/'diagnostic.iso'
    original=verified_iso(media)
    require(image.resolve()==image and image.is_file() and not image.samefile(original))
    receipt=json.loads((media/'build.json').read_bytes())
    require(receipt['source_commit']==PIN and receipt['iso_sha256']==SHA)
    with image.open('rb') as f:
        derived=hashlib.file_digest(f,'sha256').hexdigest()
    require(derived!=SHA)
    record=dict(profile=profile,original=SHA,diagnostic_sha256=derived,acceptance=False,
                selected_destination=False,network=False,installer_observed=False,renderer_comparison=True)
    with tempfile.TemporaryDirectory(prefix='ming27-',dir='/tmp') as name:
        lab=Path(name)
        out=lab/'private'
        out.mkdir(mode=0o700)
        # Original identity goes to the common CPU configuration check only.
        shutil.copyfile(media/'build.json',out/'build.json')
        vm=VM(lab,out,'bios' if profile=='amd-fx' else 'uefi',4096 if profile=='amd-fx' else 2048)
        vm.compat_check=profile
        vm.metrics=vm.extended=vm.observe_display=False
        try:
            vm.boot('live',image)
            require(vm.call('query-kvm')['enabled'] is False and vm.proc.args[vm.proc.args.index('-nic')+1]=='none')
            vm.wait('live','选择安装方式|继续试用',120)
            time.sleep(2)
            im=frame(vm)
            origin=location(im)
            require(mode(im,origin)=='empty')
            x,y=origin
            vm.click(x+495,y+364)
            time.sleep(3)
            require(mode(frame(vm),origin)=='clean')
            vm.click(x+828,y+548)  # Launch only. No disk choice, next steps or account fields.
            record['requested']=True
            end=time.monotonic()+206
            while time.monotonic()<end:
                time.sleep(2)
                row=summary((lab/'live.serial').read_bytes())
                record.update(row)
                if any(phase=='exit' for phase,code in row['stages']):break
                if '/dev/vda' in ocr(frame(vm),(80,54,1196,688),'eng',11,1):
                    record['installer_observed']=True
                    record['observed_stage']=next((label for label,code in reversed(row['stages'])
                              if label in ('calamares','softpipe','softwareqt')), 'unknown')
                    break
        finally:
            vm.stop()
            (work/(profile+'.json')).write_text(json.dumps(record,indent=2)+'\n')


if __name__=='__main__':
    require(os.environ.get('GITHUB_ACTIONS')=='true' and
            os.environ.get('GITHUB_REPOSITORY')=='bzm2008/ming-os' and
            os.environ.get('GITHUB_REF')=='refs/heads/codex/ming-os-27-rc2')
    folder=Path(sys.argv[1]).resolve(strict=True)
    require(folder.name=='diagnosis' and folder.parent==Path(os.environ['RUNNER_TEMP']).resolve())
    if sys.argv[2]=='prepare':prepare(folder)
    else:observe(folder,sys.argv[2])
