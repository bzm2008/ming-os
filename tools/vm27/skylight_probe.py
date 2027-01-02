"""Install and exercise a release image offline. Only an allowlisted JSON report leaves CI."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time

from ab_probe import bound, ci_only, save
from candidate_identity import match
from owner_probe import login
import run
import skylight_guest as guest
from update_fixture import appliance, require
from workspace_probe import read, verify_oobe

HERE = Path(__file__).resolve().parent
QA = HERE.parent/'qa'
PIN = HERE/'skylight-request'
ENTRY = '/etc/xdg/autostart/ming-qa-skylight.desktop'
UNIT = '/etc/systemd/system/ming-qa-skylight.service'
LINK = '/etc/systemd/system/multi-user.target.wants/ming-qa-skylight.service'
SOURCES = {name:HERE/(name+'.py') for name in ('candidate_identity','workspace_guest','skylight_guest')}
SOURCES.update({name:QA/'skylight27'/(name+'.py') for name in ('keyring','session','reader_ui')})
SOURCES['workflow'] = QA/'workflow27/guest.py'
# Approved product inputs for the no-stdin account helper. Previous media
# receipts remain tied to their own immutable probe and image commits.
PRODUCT = {
    '/usr/local/lib/ming-os/ming-ai':'d685951701df96789eb40c7c29adbb2c3329f9a1f5e236ef003ee2b4ae9b3af5',
    '/usr/local/lib/ming-os/ming_sca.py':'971866d1b5ae4567850249bae0c832141a90a28180e2f2c0b38fa1321d260104',
    '/usr/local/lib/ming-os/ming-reader/main.py':'d0a06a613198490df86addb4c261f002f0db754fa00ad1a81eb4c805febbac13',
    '/usr/local/lib/ming-os/ming-reader/summary.py':'8fe8ac05a96b331f3a0184e1f96f36cd54fa003396cbd02eac97025543b4522a',
    '/usr/local/lib/ming-os/ming_sca_settings.py':'285edaaebae5c1c5d935d121d5154847b8585ad272df480c68f305fe2c58aaeb',
    '/usr/lib/ming-os/ming-browser-host':'bab91f02b5bb1301610bc5b2e6fd23cb526ca7d4a79704416b803b394179d7af',
    guest.XPI:'581e2801884c3eede367fa32307b7327d9015bc5fb93a50396c61afce7fcaeb7',
}
STEPS = ('unstarted','unknown','isolated','daemon','empty','login','reread','reader-api','reader','offline',
         'reader-guard','reader-import','reader-app','reader-window','reader-preview',
         'reader-button','reader-account','reader-text','reader-disabled','reader-pending',
         'reader-reply','reader-timeout','reader-subprocess',
         'legacy','denied','search-dismissed','switched','cancelled','stale','expired','logout','no-plaintext','ok')


# Match only finite, pre-reviewed diagnoses. The UI helper emits no
# arbitrary text and the host separately restricts what can be archived.
UI_STAGES = STEPS[STEPS.index('reader-guard'):STEPS.index('reader-subprocess') + 1] + (
    'reader-auth','reader-revision','reader-keyring','reader-offline',
    'reader-network-timeout','reader-denied','reader-server','reader-unavailable')
UI_STAGES += ('reader-broker-unavailable','reader-expired','reader-premature-404','reader-launch',
              'reader-helper','reader-finish','reader-broken-pipe','reader-io','reader-json',
              'reader-shape','reader-panel')
STEPS += tuple(mode + '-' + step for mode in ('ok','offline','legacy') for step in UI_STAGES)


def pin(text, build):
    require(re.fullmatch(r'[1-9][0-9]{5,15} [a-f0-9]{40} [a-f0-9]{64} [1-9][0-9]{8,9}\n?',text), 'invalid pin')
    number, commit, sha, size = text.split()
    require(match(build,commit) and build['version']=='27.0.0' and build['profile']=='release-candidate'
            and build['iso_sha256']==sha and type(build['iso_size']) is int and build['iso_size']==int(size),
            'media mismatch')
    return dict(iso_run=number, source_commit=commit, iso_sha256=sha, iso_size=int(size),
                build_id=build['build_id'], version=build['version'], profile=build['profile'])


def checked(data):
    require(type(data) is dict and set(data)==set(guest.RESULTS)|{'keyring_step','extension'}
            and all(type(data[name]) is bool for name in guest.RESULTS)
            and data['keyring_step'] in STEPS and data['keyring']==(data['keyring_step']=='ok')
            and data['extension']==(PRODUCT[guest.XPI] if data['firefox'] else ''), 'invalid result')
    return {name:data[name] for name in (*guest.RESULTS,'keyring_step','extension')}


def inventory(g):
    verify_oobe(g)
    for path,digest in PRODUCT.items():
        require(hashlib.sha256(read(g,path,8*1024**2)).hexdigest()==digest, 'unexpected installed product')


def prepare(vm):
    require(ci_only() and set(SOURCES)==set(guest.SOURCES), 'wrong runner')
    with appliance(vm,False) as (g, build):
        inventory(g)
        for path in (str(guest.ROOT),ENTRY,UNIT,LINK,str(guest.OUT)):
            require(not g.exists(path) and not g.is_symlink(path)
                    and g.realpath(str(Path(path).parent))==str(Path(path).parent), 'unexpected QA destination')
        g.mkdir_mode(str(guest.ROOT),0o755)
        for name, source in SOURCES.items():
            path = str(guest.ROOT/(name+'.py'))
            require(source.resolve(strict=True)==source and source.is_file(), 'unexpected helper')
            g.write(path,source.read_bytes())
            g.chmod(0o644,path)
        command = f"/usr/bin/python3 -IB {guest.ROOT}/skylight_guest.py {build['source_commit']}"
        g.write(ENTRY, ('[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\nName=Offline Skylight acceptance\n'
                        'Exec='+command+'\n').encode())
        g.write(UNIT,f"""[Unit]
Description=Disposable offline test completion marker
ConditionVirtualization=vm
After=local-fs.target
[Service]
Type=simple
User=mingtester
NoNewPrivileges=yes
ExecStart=/bin/sh -c 'until test -f {guest.OUT}/done; do sleep 1; done; echo MING_SKYLIGHT_DONE'
RuntimeMaxSec=410
StandardInput=null
StandardOutput=file:/dev/ttyS0
StandardError=null
""".encode())
        for path in (ENTRY,UNIT):
            g.chmod(0o644,path)
        g.ln_s('../'+Path(UNIT).name,LINK)


def exercise_skylight(vm, secret):
    bound(vm,'installed')
    save(vm,'installed')
    run.normal_power(vm,'shutdown')
    save(vm,'inspect-and-stage-qa')
    prepare(vm)
    save(vm,'offline-relogin')
    vm.boot('ab')
    bound(vm,'ab')
    login(vm,secret)
    save(vm,'offline-session')
    deadline = time.monotonic()+355
    with (vm.work/'ab.serial').open('rb') as serial:
        previous = b''
        while time.monotonic()<deadline:
            vm.alive()
            previous = previous[-24:]+serial.read(65536)
            if b'MING_SKYLIGHT_DONE' in previous:
                break
            time.sleep(.5)
        else:
            raise TimeoutError('offline session')
    bound(vm,'ab')
    save(vm,'poweroff')
    run.normal_power(vm,'shutdown')
    save(vm,'readback')
    with appliance(vm,True) as (g,_):
        inventory(g)
        data = checked(json.loads(read(g,str(guest.OUT/'report'),2048)))
    vm.report.update(results=data, clean_shutdown=True, oobe_preserved=True,
                     product_verified=True, passed=all(data[key] for key in guest.RESULTS))
    save(vm,'finished' if vm.report['passed'] else 'incomplete')


def main(folder):
    require(ci_only() and PIN.resolve()==PIN and PIN.is_file(), 'disconnected CI only')
    qa_commit, qa_run = os.environ['GITHUB_SHA'], os.environ['GITHUB_RUN_ID']
    require(re.fullmatch('[a-f0-9]{40}',qa_commit) and re.fullmatch('[1-9][0-9]{5,15}',qa_run), 'missing QA identity')
    media = folder/'skylight-media'
    require(media.resolve(strict=True)==media and not (media/'build.json').is_symlink(), 'invalid media location')
    report = pin(PIN.read_text(),json.loads((media/'build.json').read_bytes()))
    os.environ['CANDIDATE_SHA'] = report['source_commit']
    iso = run.verified_iso(media)
    with tempfile.TemporaryDirectory(prefix='ming27-',dir='/tmp') as tmp:
        work = Path(tmp)
        private = work/'private'
        private.mkdir(mode=0o700)
        shutil.copyfile(media/'build.json',private/'build.json')
        vm = run.VM(work,private,'bios',4096)
        vm.ab_check = 'skylight'
        vm.metrics = vm.extended = vm.interaction_check = vm.observe_display = False
        vm.performance_check = None
        vm.evidence = folder/'skylight-results'
        vm.evidence.mkdir()
        vm.report = dict(report, schema=1, network='none', side='installed-skylight', passed=False,
                         architecture='amd64', memory_mib=4096, firmware='bios', kvm=True, synthetic=True,
                         production_requests=False, model='in-memory', product_overlay=False,
                         qa_commit=qa_commit, qa_run=qa_run)
        try:
            save(vm,'clean-install')
            run.exercise(vm,iso,1)
            require(vm.report['passed'],'incomplete')
        finally:
            vm.stop()


if __name__=='__main__':
    try:
        require(len(sys.argv)==2,'expected CI temporary folder')
        main(Path(sys.argv[1]).resolve(strict=True))
    except Exception as exc:
        print('Skylight probe stopped:',type(exc).__name__,flush=True)
        raise SystemExit(1) from None
