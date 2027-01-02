"""One signed, local-only application update on a stopped vm27 CI disk."""
import contextlib
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile


OLD = '0.1.0'
NEW = '0.1.0+lab1'
APP = 'ming-checksum'
ORIGINAL = '/usr/share/ming-os/packages/ming-checksum_0.1.0_all.deb'
MARKER = '/usr/share/doc/ming-checksum/QA-upgrade'
NOTICE = 'usr/share/doc/ming-checksum/copyright'
NOTICE_SHA = '82b00c5444b04b61e0435b71249a73ade25cfc7689f6c57793fbf01ee3878a66'
DOC = b'Ming OS 27 disposable GUI update check: 0.1.0+lab1\n'
LAB = '/var/lib/ming-qa-update'
LIST = '/etc/apt/sources.list.d/ming-qa-update.list'
SOURCE = f'deb [signed-by={LAB}/public.gpg] file:{LAB}/repo ./\n'.encode()
UNIT = '/etc/systemd/system/ming-qa-update.service'
WANT = '/etc/systemd/system/multi-user.target.wants/ming-qa-update.service'
CACHE = '/home/mingtester/.cache/ming-update/'
UNIT_TEXT = b"""[Unit]
Description=Read the single disposable CI file repository
After=local-fs.target
Before=display-manager.service
ConditionPathExists=/var/lib/ming-qa-update/pending
[Service]
Type=oneshot
PrivateNetwork=yes
ExecStart=/bin/bash /var/lib/ming-qa-update/index
TimeoutStartSec=60
StandardOutput=null
StandardError=null
"""
# No install command, cache seeding, application launch or user-side hook here.
INDEX = rb"""#!/bin/bash
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
cd /var/lib/ming-qa-update
step=identity
trap 'echo "MING_QA_UPDATE:$step" >/dev/ttyS0' EXIT
[[ $(cat /sys/class/dmi/id/product_name) == MingQAUpdate ]]
[[ $(cat /sys/class/dmi/id/sys_vendor) == QEMU ]]
[[ ! -e /run/live/medium && $(cat /etc/ming-ota-slot) == A ]]
[[ $(findmnt -nro SOURCE -T /) == /dev/vda* && $(findmnt -nro SOURCE -T /home) == /dev/vda* ]]
[[ -d /home/mingtester && $(id -u mingtester) -ge 1000 ]]
jq -e '. == @RECEIPT@' /etc/ming-os-build.json
mv pending started
step=index
apt-get -o Dir::Etc::sourcelist=sources.list.d/ming-qa-update.list \
    -o Dir::Etc::sourceparts=- -o APT::Get::List-Cleanup=false \
    -o APT::Update::Error-Mode=any update
step=candidate
LC_ALL=C apt-cache policy ming-checksum | grep -F 'Candidate: 0.1.0+lab1'
[[ $(dpkg-query -W -f='${Version}' ming-checksum) == 0.1.0 ]]
mv started indexed
step=ready
"""


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def identity(vm):
    require(os.environ.get('GITHUB_ACTIONS') == 'true'
            and vm.work.parent == Path('/tmp') and re.fullmatch(r'ming27-[a-z0-9_]{8}', vm.work.name)
            and vm.work.resolve() == vm.work and vm.work.stat().st_uid == os.geteuid()
            and not vm.work.stat().st_mode & 0o077
            and vm.disk == vm.work/'disposable.qcow2' and vm.disk.is_file()
            and not vm.disk.is_symlink() and vm.disk.stat().st_nlink == 1
            and vm.disk.stat().st_uid == os.geteuid(), 'expected private vm27 CI disk')
    build = json.loads((vm.out/'build.json').read_bytes())
    sha = os.environ.get('CANDIDATE_SHA', '')
    from candidate_identity import match
    require(match(build, sha) and build['version'] != '27.0.0-beta.1',
            'unexpected update lab build')
    return build


@contextlib.contextmanager
def appliance(vm, readonly):
    build = identity(vm)
    require(vm.proc.poll() == 0, 'guest must have shut down cleanly')
    info = json.loads(subprocess.check_output(
        ['qemu-img', 'info', '--output=json', '-f', 'qcow2', vm.disk], timeout=15))
    require(info['virtual-size'] == 48*1024**3 and not info.get('backing-filename')
            and not info.get('snapshots') and not info['format-specific']['data'].get('data-file'),
            'expected new, standalone 48 GiB guest')
    import guestfs
    g = guestfs.GuestFS(python_return_dict=True)
    g.set_backend('direct')
    g.set_network(False)
    g.add_drive_opts(str(vm.disk), format='qcow2', readonly=readonly)
    g.launch()
    try:
        device, = g.list_devices()
        require(g.blockdev_getsize64(device) == 48*1024**3, 'wrong appliance disk')
        volumes = {}
        root = None
        for part in g.list_partitions():
            if g.vfs_type(part) != 'ext4':
                continue
            uid = g.vfs_uuid(part)
            require(uid and uid not in volumes, 'ambiguous volume')
            volumes[uid] = part
            g.mount_ro(part, '/')
            if g.is_file('/etc/ming-ota-slot'):
                require(root is None and g.read_file('/etc/ming-ota-slot').strip() == b'A',
                        'expected single fresh slot A')
                root = uid
                slots = json.loads(g.read_file('/etc/ming-update/slots.json'))
                receipt = json.loads(g.read_file('/etc/ming-os-build.json'))
                require(all(receipt[k] == build[k] for k in
                            ('profile', 'source_commit', 'version', 'build_id', 'architecture'))
                        and receipt['release_eligible'] is build['release_eligible']
                        and receipt.get('xiahai_included') == build.get('xiahai_included')
                        and g.read_file('/etc/ming-version').strip().decode() == build['version'],
                        'installed system identity mismatch')
            g.umount_all()
        require(root and len(volumes) == 4 and slots['slots']['A']['uuid'] == root
                and {entry['uuid'] for entry in (slots['slots']['A'], slots['slots']['B'],
                                                  slots['boot'], slots['home'])} == set(volumes),
                'wrong managed A/B layout')
        g.mount_ro(volumes[slots['slots']['B']['uuid']], '/')
        require(not set(g.ls('/')) - {'lost+found'}, 'standby is not empty')
        g.umount_all()
        g.mount_ro(volumes[slots['home']['uuid']], '/')
        owner = 'ming' if getattr(vm, 'fresh_owner', False) else 'mingtester'
        require(g.read_file('/'+owner+'/.config/ming-os/oobe-account-done').strip() == b'configured',
                'missing installed test account')
        g.umount_all()
        (g.mount_ro if readonly else g.mount)(volumes[root], '/')
        g.mount_ro(volumes[slots['home']['uuid']], '/home')
        yield g, build
    finally:
        g.umount_all()
        g.shutdown()
        g.close()


def version(g):
    rows = g.read_file('/var/lib/dpkg/status').decode().split('\n\n')
    item, = [r for r in rows if r.startswith('Package: ming-checksum\n')]
    require('Status: install ok installed' in item.splitlines(), 'not installed')
    return re.search('^Version: (.*)$', item, re.M)[1]


def copy_approved_payload(archive, payload):
    # The original build now ships its package notice. Include exactly
    # the reviewed file, without accepting any other executable or link.
    remaining = {'usr/bin/ming-checksum', 'usr/share/ming-checksum/app.py',
                 'usr/share/ming-checksum/core.py', 'usr/share/applications/ming-checksum.desktop',
                 'usr/share/icons/hicolor/scalable/apps/ming-checksum.svg', 'usr/share/doc/ming-checksum/README.md', NOTICE}
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        for entry in files:
            if entry.isdir():
                continue
            name = entry.name[2:] if entry.name.startswith('./') else entry.name
            require(entry.isfile() and name in remaining, 'unexpected application payload')
            remaining.remove(name)
            out = payload/name
            out.parent.mkdir(parents=True, exist_ok=True)
            require(0 < entry.size <= 2*1024**2, 'unexpected member size')
            value = files.extractfile(entry).read()
            if name == NOTICE:
                require(hashlib.sha256(value).hexdigest() == NOTICE_SHA and entry.mode & 0o7777 == 0o644,
                        'unrecognized packaged license')
            out.write_bytes(value)
            out.chmod(entry.mode & 0o777)
    require(not remaining, 'incomplete application payload')


def repo(g, work):
    original = work/'original.deb'
    g.download(ORIGINAL, str(original))
    payload = work/'payload'
    directory = work/'repo'
    directory.mkdir()
    (payload/'DEBIAN').mkdir(parents=True)
    # Copy only the expected regular files. No maintainer scripts or links.
    control = subprocess.check_output(['dpkg-deb', '-f', original], timeout=15)
    require(all(field in control.splitlines() for field in
                (b'Package: ming-checksum', b'Version: 0.1.0', b'Architecture: all')),
            'unexpected source package')
    (payload/'DEBIAN/control').write_bytes(control.replace(b'\nVersion: 0.1.0\n', b'\nVersion: 0.1.0+lab1\n'))
    archive = subprocess.check_output(['dpkg-deb', '--fsys-tarfile', original], timeout=15)
    copy_approved_payload(archive, payload)
    (payload/MARKER[1:]).write_bytes(DOC)
    deb = directory/f'{APP}_{NEW}_all.deb'
    subprocess.run(['dpkg-deb', '--root-owner-group', '--build', payload, deb], check=True, timeout=30)
    # Use a new keyring and an isolated agent. Never inherit the runner's GPG home.
    with tempfile.TemporaryDirectory(dir=work) as key:
        env = {'HOME': key, 'GNUPGHOME': key, 'PATH': '/usr/bin:/bin', 'LC_ALL': 'C.UTF-8'}
        def command(*args):
            return subprocess.check_output(args, env=env, cwd=directory, timeout=30)
        try:
            command('gpg', '--no-options', '--batch', '--pinentry-mode', 'loopback', '--passphrase', '',
                    '--quick-generate-key', 'Disposable VM lab <qa@example.invalid>', 'ed25519', 'sign', '1d')
            public = work/'public.gpg'
            public.write_bytes(command('gpg', '--no-options', '--batch', '--export'))
            packages = command('apt-ftparchive', 'packages', '.')
            (directory/'Packages').write_bytes(packages)
            (directory/'Packages.gz').write_bytes(gzip.compress(packages, mtime=0))
            (directory/'Release').write_bytes(command('apt-ftparchive', 'release', '.'))
            command('gpg', '--no-options', '--batch', '--clearsign', '-o', 'InRelease', 'Release')
            command('gpgv', '--keyring', public, 'InRelease')
        finally:
            subprocess.run(['gpgconf', '--kill', 'gpg-agent'], env=env, check=True, timeout=15)
    return deb


OBSERVE = rb"""#!/bin/bash
set -u
[[ $(cat /sys/class/dmi/id/product_name) == MingQAUpdate && -f /var/lib/ming-qa-update/indexed ]] || exit 1
home=/home/mingtester
uid=$(id -u mingtester)
for ((n=0; n<29; n++)); do
    sleep 12
    state=missing
    flag=0
    watch=0
    source=0
    lock=0
    net=0
    indexed=0
    summary=$home/.cache/ming-update/summary-v1.json
    if [[ -f "$summary" ]]; then
        state=$(jq -r '.status' "$summary")
        if jq -e 'any(.apps[]; .name=="ming-checksum")' "$summary" >/dev/null; then flag=1; fi
    fi
    pgrep -u "$uid" -f 'ming-updates.*--watch' >/dev/null && watch=1
    pgrep -u "$uid" -f 'ming-update check' >/dev/null && source=1
    LC_ALL=C.UTF-8 nmcli -g STATE general | grep -q '^connected' && net=1
    pgrep -x -u "$uid" ming-lock >/dev/null && lock=1
    LC_ALL=C apt-cache policy ming-checksum | grep -qF 'Candidate: 0.1.0+lab1' && indexed=1
    echo "MING_INBOX:$n $state $flag$watch$source$net$lock$indexed" >/dev/ttyS0
done
"""
OBSERVER_UNIT = b"""[Unit]
Description=Count isolated lab status without changing user or update preferences
After=ming-qa-update.service
ConditionPathExists=/var/lib/ming-qa-update/indexed
[Service]
ExecStart=/bin/bash /var/lib/ming-qa-update/observe
StandardOutput=null
StandardError=null
[Install]
WantedBy=multi-user.target
"""


def index_script(build):
    # Interpolate only the reviewed scalar fields from a matched candidate. No
    # archive-controlled extra keys or strings may reach the guest shell.
    from candidate_identity import match, PROFILES
    require(match(build, os.environ.get('CANDIDATE_SHA')) and build['version'] in PROFILES,
            'not an eligible update fixture candidate')
    fields = ('profile', 'release_eligible', 'version', 'architecture', 'build_id',
              'source_commit', 'xiahai_included')
    receipt = json.dumps({key: build[key] for key in fields}, sort_keys=True).encode()
    return INDEX.replace(b'@RECEIPT@', receipt)


def prepare(vm):
    with appliance(vm, False) as (g, build), tempfile.TemporaryDirectory(dir=vm.work) as temp:
        require(version(g) == OLD and not any(g.exists(p) or g.is_symlink(p)
                for p in (LAB, LIST, UNIT, WANT, MARKER)), 'expected pristine installation')
        if g.is_file(CACHE+'summary-v1.json'):
            require(not json.loads(g.read_file(CACHE+'summary-v1.json'))['count'], 'pending updates at baseline')
        require(g.realpath('/'+NOTICE) == '/'+NOTICE and g.checksum('sha256', '/'+NOTICE) == NOTICE_SHA,
                'installed license readback mismatch')
        deb = repo(g, Path(temp))
        g.mkdir_mode(LAB, 0o755)
        g.mkdir_mode(LAB+'/repo', 0o755)
        def write(path, data):
            g.write(path, data)
            g.chmod(0o644, path)
        for filename in (deb.name, 'Packages', 'Packages.gz', 'Release', 'InRelease'):
            write(LAB+'/repo/'+filename, (deb.parent/filename).read_bytes())
        write(LAB+'/public.gpg', (Path(temp)/'public.gpg').read_bytes())
        write(LIST, SOURCE)
        write(LAB+'/pending', b'once\n')
        write(LAB+'/index', index_script(build))
        write(UNIT, UNIT_TEXT)
        write(LAB+'/observe',OBSERVE)
        write('/etc/systemd/system/ming-qa-observe.service',OBSERVER_UNIT)
        g.ln_s('../ming-qa-observe.service','/etc/systemd/system/multi-user.target.wants/ming-qa-observe.service')
        g.ln_s('../ming-qa-update.service', WANT)
        return dict(build_id=build['build_id'], package=APP, installed=OLD, candidate=NEW,
                    sha256=hashlib.sha256(deb.read_bytes()).hexdigest(),
                    original_sha256=g.checksum('sha256', ORIGINAL), notice_sha256=NOTICE_SHA,
                    application_sha256=g.checksum('sha256', '/usr/share/ming-checksum/app.py'))


def inspect(vm, before):
    with appliance(vm, True) as (g, build):
        require(build['build_id'] == before['build_id'] and g.is_file(LAB+'/indexed')
                and g.read_file(LIST) == SOURCE and g.checksum('sha256', ORIGINAL) == before['original_sha256']
                and g.checksum('sha256', '/usr/share/ming-checksum/app.py') == before['application_sha256']
                and g.checksum('sha256', LAB+'/repo/ming-checksum_0.1.0+lab1_all.deb') == before['sha256'],
                'fixture identity mismatch')
        installed = version(g)
        require(installed == NEW and g.read_file(MARKER) == DOC, 'upgrade missing on disk')
        require(g.realpath('/'+NOTICE) == '/'+NOTICE and g.checksum('sha256', '/'+NOTICE)
                == before['notice_sha256'] == NOTICE_SHA, 'upgrade changed the license')
        require(re.search(rb'(?m)^Upgrade: ming-checksum(?::\w+)? \(0\.1\.0, 0\.1\.0\+lab1\)$',
                          g.read_file('/var/log/apt/history.log')), 'missing exact apt transaction')
        data = json.loads(g.read_file(CACHE+'summary-v1.json'))
        require(data['schema'] == 1 and data['apps'] == [] and data['count'] == 0
                and not data['system_version'] and data['restart_required'] is False
                and data['snoozed_until'] == 0 and data['status'] in ('partial', 'current', 'local', 'offline', 'metered'),
                'inbox did not clear after upgrade')
        items = json.loads(g.read_file(CACHE+'history-v1.json'))['items']
        def exact(item):
            apps = item['apps']
            return len(apps) == 1 and (apps[0]['name'], apps[0]['installed'], apps[0]['candidate']) == (APP, OLD, NEW)
        upgrade, = [i for i in items if i['kind'] == 'upgrade']
        require(exact(upgrade) and upgrade['status'] == 'ok' and
                any(i['kind'] == 'check' and exact(i) and i['at'] <= upgrade['at'] for i in items),
                'missing watcher or graphical upgrade history')
        return dict(installed=installed, marker_sha256=hashlib.sha256(DOC).hexdigest(),
                    apt_transaction=True, history=upgrade['status'], summary_status=data['status'],
                    count=data['count'], restart_required=data['restart_required'])
