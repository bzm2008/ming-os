"""Classify a failed pre-login boot of a disposable RC3 guest. No raw log export."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from PIL import Image
from update_fixture import appliance, identity, require

MARKERS={
    'login_service':r'lightdm|light display manager',
    'login_started':r'started .*light display manager|starting greeter session',
    'login_failed':r'failed to start .*light display manager|lightdm.service: failed',
    'greeter_started':r'ming-lightdm-greeter|starting greeter session|greeter connected',
    'greeter_exit':r'greeter.*(exited|crash|stopped|fail|segfault|signal)',
    'x_server':r'xorg|x server|display server',
    'x_failed':r'failed to start (x|display)|no screens found|fatal server error',
    'session_ready':r'session .* greeter|greeter connected',
    'graphics':r'libgl\b|glx|libegl|mesa|libgallium|dri[23]|llvmpipe|softpipe',
    'software_renderer':r'llvmpipe|softpipe|swrast',
    'llvm':r'libllvm',
    'gtk':r'libgtk|gsk|gtk-warning',
    'signal':r'segfault|general protection fault|signal 11|segmentation fault|SIGSEGV',
    'invalid_opcode':r'invalid opcode|illegal instruction|SIGILL',
    'drm':r'bochs|virtio[_-]gpu|\[drm\]|qxl',
    'graphical_target':r'graphical interface|graphical.target',
    'fs_failed':r'dependency failed for .*file system|failed to mount|mount failed|fsck failed',
    'boot_recovery':r'emergency mode|rescue mode',
    'kernel_fault':r'kernel panic|BUG: soft lockup',
    'python_trace':r'traceback \(most recent call last\)',
}


def classify(text):
    # Fixed, finite labels only. Never retain strings, hostnames, account
    # names, paths, error details or any values from authentication prompts.
    return sorted(name for name,regex in MARKERS.items() if re.search(regex,text,re.I))


def before_first_input(vm):
    require(os.environ.get('MING_PRELOGIN_EVIDENCE') == '1'
            and getattr(vm, 'compat_check', None) in ('amd-fx', 'amd-piledriver')
            and os.environ.get('GITHUB_REPOSITORY') == 'bzm2008/ming-os'
            and vm.proc.poll() is None and vm.work.parent == Path('/tmp')
            and vm.disk == vm.work / 'disposable.qcow2', 'wrong pre-login scope')
    build = identity(vm)
    release = build['version'] == '27.0.0'
    ref = 'codex/ming-os-27-release' if release else 'codex/ming-os-27-rc3'
    require(os.environ.get('GITHUB_REF') == 'refs/heads/' + ref, 'wrong pre-login source')
    context=json.loads((vm.out/'installed-media.json').read_bytes())
    elapsed=json.loads((vm.out/'compat-wait.json').read_bytes())
    digest=os.environ.get('CANDIDATE_DIGEST','')
    require(re.fullmatch('[0-9a-f]{64}',digest) and build['iso_sha256']==digest
            and build['profile'] == ('release-candidate' if release else 'beta-candidate') and build['release_eligible'] is True
            and build['version'] in ('27.0.0-rc.3','27.0.0') and str(build['iso_size'])==os.environ.get('CANDIDATE_BYTES')
            and context['phase']=='installed' and context['network']=='none'
            and context['drives']==[dict(name='disposable.qcow2',type='qcow2',readonly=False)]
            and elapsed['last_wait']=='greeter' and not (vm.out/'input-proof.json').exists()
            and (vm.out/'finished.png').is_file(), 'wrong pre-login media')
    evidence=dict(profile=vm.compat_check,media=digest,installation_completed=True,observed_login=False,
                  acceptance=False,prelogin_timeout=elapsed['timeout_seconds'],diagnostic='prelogin-readonly',
                  credentials_entered_since_disk_boot=False,public_service=False)
    file=vm.out/'compat-login-failure.json'
    def note():
        file.write_text(json.dumps(evidence,indent=2))
    note()
    with Image.open(vm.out/'greeter.png') as frame:
        evidence.update(frame=list(frame.size),dark=frame.convert('L').getextrema()[1]<22)
    note()
    vm.call('system_powerdown')
    try:
        evidence['poweroff']=vm.proc.wait(timeout=95)==0
    except subprocess.TimeoutExpired:
        evidence['poweroff']=False
    note()
    if not evidence['poweroff']:
        return
    # The same managed A/B identity and ownership test as all other guest
    # readbacks. No writable mounts, active domains, credentials or network.
    with appliance(vm,True) as (g,_):
        evidence['read_only_attested']=True
        note()
        labels={}
        for name,path in (('login','/var/log/lightdm/lightdm.log'),
                          ('greeter','/var/log/lightdm/seat0-greeter.log'),
                          ('display','/var/log/lightdm/x-0.log'),
                          ('xorg','/var/log/Xorg.0.log')):
            if g.is_file(path) and not g.is_symlink(path) and g.filesize(path)<2*1024*1024:
                labels[name]=classify(g.read_file(path).decode('utf8','replace'))
        evidence['labels']=labels
        note()
        with tempfile.TemporaryDirectory(dir=vm.work) as tmp:
            for path in g.glob_expand('/var/log/journal/*/system.journal'):
                if not (re.fullmatch('/var/log/journal/[a-f0-9]{32}/system[.]journal',path)
                        and g.is_file(path) and not g.is_symlink(path)
                        and 0<g.filesize(path)<=64*1024*1024):
                    continue
                dest=Path(tmp)/'system.journal'
                g.download(path,str(dest))
                query=subprocess.run(['journalctl','--file',str(dest),'--boot=0','-o','cat','--no-pager',
                    '--lines=2200'],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=22)
                evidence['journal_result']=query.returncode
                if query.returncode==0:
                    lines=query.stdout.decode('utf8','replace').splitlines()
                    labels['boot']=classify('\n'.join(lines))
                    labels['signals']=classify('\n'.join(line for line in lines if
                                             re.search(MARKERS['signal']+'|'+MARKERS['invalid_opcode'],line,re.I)))
                note()
                break
