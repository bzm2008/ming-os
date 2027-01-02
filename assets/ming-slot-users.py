#!/usr/bin/python3 -I
"""Migrate ordinary local login records between verified slots of one offline OS.

Run just once, before the display manager. Never export databases, recreate
passwords, import root, alter old filesystems, run old programs or modify /home.
"""
from pathlib import Path
import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time


class Refused(ValueError):
    pass


LOGIN = '请先在原系统设置本机密码并关闭免密或自动登录。'
GROUP = '无法安全保留原有用户组或文件访问权限，已停止升级。'


def require(condition, reason='无法验证升级前后的账户对应关系，保留原系统。'):
    if not condition:
        raise Refused(reason)


def records(etc, name, width):
    path = etc/name
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and not info.st_mode & 0o022 and info.st_size < 8*1024*1024 and info.st_nlink == 1)
    result = {}
    for line in path.read_text().splitlines():
        if not line:
            continue
        fields = line.split(':')
        require(len(fields) == width and fields[0] and fields[0] not in result)
        result[fields[0]] = fields
    return result


def check_login(etc):
    # The 26.4.5 boot-time generator also runs when an old root is
    # selected for rollback and can silently re-enable passwordless login
    # for a different user. An empty LightDM configuration alone is not proof.
    units = etc / "systemd/system"
    generator = units / "ming-autologin-setup.service"
    if generator.is_symlink():
        require(os.readlink(generator) == "/dev/null", LOGIN)
    elif generator.exists():
        for directory in (etc/"systemd", units, units/"ming-autologin-setup.service.d"):
            require(not directory.is_symlink(), LOGIN)
        rules = sorted((units/"ming-autologin-setup.service.d").glob("*.conf"))
        require(len(rules) <= 32, LOGIN)
        live_only = False
        for path in [generator, *rules]:
            info = path.lstat()
            require(stat.S_ISREG(info.st_mode) and not info.st_mode & 0o022 and
                    info.st_uid == os.geteuid() and info.st_size <= 65536, LOGIN)
            section = ""
            for raw in path.read_text().splitlines():
                line = raw.strip()
                if line.startswith("["):
                    section = line
                elif section == "[Unit]" and re.match(r"ConditionKernelCommandLine\s*=", line):
                    value = line.split("=", 1)[1].strip()
                    if value == "boot=live":
                        live_only = True
                    elif not value:
                        live_only = False
        require(live_only, LOGIN)
    directory = etc/'lightdm'
    includes = directory/'lightdm.conf.d'
    for folder in (directory, includes):
        require(not folder.is_symlink(), LOGIN)
    for path in [directory/'lightdm.conf', *includes.glob('*.conf')]:
        if not path.exists() and not path.is_symlink():
            continue
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_size <= 1024 * 1024, LOGIN)
        require(not re.search(r'(?im)^\s*autologin-user[ \t]*=[ \t]*\S', path.read_text()), LOGIN)


def check_group_ownership(home, changed):
    """Never chgrp shared files. Reject ambiguous GIDs or ACLs on either boot."""
    if not changed:
        return
    # Only needed if e.g. the render group was assigned a different system
    # GID. Bound the check and inspect metadata only, without following links.
    device = home.stat().st_dev
    deadline = time.monotonic() + 10
    budget = 200000

    def stop(error):
        raise Refused(GROUP) from None

    for _, dirs, files, fd in os.fwalk(home, onerror=stop, follow_symlinks=False):
        for name in ['.', *dirs, *files]:
            budget -= 1
            require(budget >= 0 and time.monotonic() < deadline, GROUP)
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            require(info.st_dev == device and info.st_gid not in changed, GROUP)
            attrs = os.listxattr(f'/proc/self/fd/{fd}/{name}', follow_symlinks=False)
            require(not {'system.posix_acl_access', 'system.posix_acl_default'}.intersection(attrs), GROUP)


def subids(previous, target, users):
    """Preserve user namespace mappings without reassigning overlapping ranges."""
    result = {}
    owners = set(users) | {str(uid) for uid in users.values()}
    for filename in ('subuid', 'subgid'):
        ranges, lines = [], []
        for etc in (target, previous):
            path = etc/filename
            if not path.exists() and not path.is_symlink():
                continue
            info = path.lstat()
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                    and not info.st_mode & 0o022 and info.st_size <= 1048576)
            for line in path.read_text().splitlines():
                if not line:
                    continue
                name, start, count = line.split(':')
                personal = name in owners
                if etc == previous and not personal:
                    continue
                require(etc != target or not personal)
                start, count = int(start), int(count)
                require(65536 <= start < start+count <= 2**32)
                ranges.append((start, start + count))
                lines.append(line)
                if etc == previous:
                    result[filename] = True
        ranges.sort()
        require(all(a[1] <= b[0] for a, b in zip(ranges, ranges[1:])))
        if filename in result:
            result[filename] = ''.join(line+'\n' for line in lines)
    return result


def usable(shadow):
    today = int(time.time()) // 86400
    return (not shadow[1].startswith(('!', '*')) and
            (not shadow[7] or int(shadow[7]) > today) and
            (not shadow[2] or not shadow[4] or int(shadow[2]) + int(shadow[4]) > today))


def prepare(previous, target, home, approved):
    check_login(previous)
    check_login(target)
    old, new = {}, {}
    for filename, count in [('passwd', 7), ('group', 4), ('shadow', 9), ('gshadow', 4)]:
        old[filename] = records(previous, filename, count)
        new[filename] = records(target, filename, count)
    require(not any(1000 <= int(r[2]) < 60000 for r in new['passwd'].values()))
    users, primary = {}, set()
    for name, row in old['passwd'].items():
        uid, gid = int(row[2]), int(row[3])
        if not 1000 <= uid < 60000:
            require(not row[5].startswith('/home/') and (uid != 0 or name == 'root'))
            continue
        require(name not in ('minglive', 'nobody', 'root') and name not in new['passwd']
                and re.fullmatch('[a-z_][a-z0-9_-]{0,31}', name) and row[1] == 'x'
                and row[5] == '/home/'+name and row[6] in ('/bin/bash', '/bin/sh', '/usr/bin/bash')
                and uid not in users.values() and 1000 <= gid < 60000)
        require(approved(home/name, uid) and name in old['shadow'] and name not in new['shadow'])
        require(bool(old['shadow'][name][1]), LOGIN)
        users[name] = uid
        primary.add(gid)
        new['passwd'][name] = row
        new['shadow'][name] = old['shadow'][name]
    require(users)
    transferable = {'sudo', 'audio', 'video', 'render', 'netdev', 'plugdev', 'lp', 'scanner',
                    'bluetooth', 'lpadmin', 'cdrom', 'dialout', 'users', 'adm', 'dip', 'input'}
    names = set(users)
    for database in (old, new):
        require(len({int(row[2]) for row in database['group'].values()}) == len(database['group']), GROUP)
        for name, secret in database['gshadow'].items():
            require(name in database['group'] or not names.intersection(
                secret[2].split(',') + secret[3].split(',')), GROUP)
    for name, group in new['group'].items():
        secret = new['gshadow'].get(name, ['', '', '', ''])
        require(not names.intersection(group[3].split(',') + secret[2].split(',')
                                              + secret[3].split(',')), GROUP)
    admin = False
    seen, changed = set(), set()
    for group, row in old['group'].items():
        gid = int(row[2])
        members = set(row[3].split(',')) - {''}
        secret = old['gshadow'].get(group)
        managers = set(secret[2].split(',')) - {''} if secret else set()
        personal = members & users.keys()
        if secret:
            require(personal == names.intersection(secret[3].split(',')), GROUP)
        if (personal or managers & users.keys() or gid in primary) and group in ('nopasswdlogin', 'autologin'):
            raise Refused(LOGIN)
        if 1000 <= gid < 60000:
            # Keep even empty groups: a shared file can still reference them.
            require(group not in new['group'] and group not in new['gshadow']
                    and not any(int(entry[2]) == gid for entry in new['group'].values())
                    and group not in transferable and re.fullmatch('[a-z_][a-z0-9_-]{0,31}', group)
                    and row[1] == 'x' and secret and members <= users.keys()
                    and managers <= users.keys() and members == set(secret[3].split(',')) - {''}
                    and secret[1].startswith(('!', '*')), GROUP)
            seen.add(gid)
            new['group'][group] = row
            new['gshadow'][group] = secret
            continue
        if not (personal or managers & users.keys()):
            continue
        require(group in transferable and group in new['group'] and group in new['gshadow']
                and secret and not managers & users.keys(), GROUP)
        mapped = int(new['group'][group][2])
        require(0 < gid < 1000 and 0 < mapped < 1000, GROUP)
        if gid != mapped:
            changed.update((gid, mapped))
        if group == 'sudo':
            admin = any(usable(old['shadow'][name]) for name in personal)
        for file in ('group', 'gshadow'):
            dest = new[file][group]
            dest[3] = ','.join(sorted((set(dest[3].split(',')) | personal) - {''}))
    require(primary <= seen, GROUP)
    require(admin, LOGIN)
    check_group_ownership(home, changed)
    plan = {k: ''.join(':'.join(row)+'\n' for row in v.values()) for k, v in new.items()}
    plan.update(subids(previous, target, users))
    return plan


def private_file(dest,text,mode,gid=0):
    with tempfile.NamedTemporaryFile(mode='w',dir=dest.parent,delete=False) as stream:
        temp = Path(stream.name)
        try:
            os.fchmod(stream.fileno(),mode)
            os.fchown(stream.fileno(),0,gid)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temp,dest)
        finally:
            temp.unlink(missing_ok=True)


def unique_object(pairs):
    values = dict(pairs)
    require(len(values) == len(pairs))
    return values


def trusted(path):
    s=path.lstat()
    require(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and
            not (s.st_mode & 0o022) and s.st_size<=65536)
    value = json.loads(path.read_text(), object_pairs_hook=unique_object)
    require(isinstance(value, dict))
    return value


STATE = '应用数据格式或读写版本不兼容，已停止升级并保留原有资料。'
FORMATS = {
    'schema': 1,
    'formats': {'settings': 'settings-v1', 'dock': 'pinned-v1', 'desktop': 'grid-v1',
                'session': 'restore-v1', 'notes': 'journal-entries-v1'},
}
# These pre-contract source trees were reviewed individually. 26.4.5 uses
# XFCE and does not read or write 27's private desktop or journal paths.
LEGACY = {
    '26.4.5-preview.1': 'f2da76cb7785cb3399fea7404f0da50c59f7a5cd',
    '27.0.0-beta.1': '9c14c1adf7b6818c1db467151c36a6cadce91e33',
    '27.0.0-beta.2': '12e35b9c888fc156fdadee61848f85d665b7aa7b',
}
# Format declarations alone cannot detect an undocumented schema change.
# Require explicit review when any of the concrete shared writers changes.
WRITERS = {
    'usr/local/lib/ming-os/ming-tools/journal.py': {
        '0f1ceaa20e90c2864bd6be4fc77c0b40612f2cf9c074abdd85a6fa0f49f9eeef'},
    'usr/lib/ming-os/ming_shell/desktop_grid.py': {
        'eaa1d95166ed6d5961dca8fc138cf41cf8da6a44c6f3fe126df66278627f442a',
        'bb1d84a926dfb5dd9ff3539045a0372cb443b5fd9f303272053a7946a1403fef'},
    'usr/lib/ming-os/ming_shell/dock_settings27.py': {
        'c7699c13d61c8e31855dda29e26da56a9de6537facaea1e071dedab888e74ccd',
        '9a4ecf94ec25836a50ddc1ee2e856176cefa05df32b0c469183aeaf638a87f2b'},
}


def contract(etc, *, source):
    require(etc.resolve(strict=True) == etc and not (etc/'ming-update').is_symlink(), STATE)
    receipt = trusted(etc/'ming-os-build.json')
    path = etc/'ming-update/state-compat.json'
    if source and not path.exists() and not path.is_symlink():
        version = receipt['version']
        require(version in LEGACY and receipt['source_commit'] == LEGACY[version], STATE)
        if version == '26.4.5-preview.1':
            return receipt
    else:
        declaration = trusted(path)
        require(declaration == FORMATS and type(declaration['schema']) is int, STATE)
    for relative, approved in WRITERS.items():
        writer = etc.parent/relative
        info = writer.lstat()
        require(writer.resolve(strict=True) == writer and stat.S_ISREG(info.st_mode)
                and info.st_uid == os.geteuid() and not info.st_mode & 0o022
                and info.st_size <= 1024 * 1024
                and hashlib.sha256(writer.read_bytes()).hexdigest() in approved, STATE)
    return receipt


def verify_pair(previous, target, request):
    try:
        before = contract(previous, source=True)
        after = contract(target, source=False)
        require(after['build_id'] == request['build_id'] and after['version'] == request['version']
                and after['architecture'] == before.get('architecture', 'amd64'), STATE)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise Refused(STATE) from None


def inspect_users(passwd, home):
    found = False
    for line in passwd.splitlines():
        row = line.split(':')
        uid, gid = int(row[2]), int(row[3])
        if not 1000 <= uid < 60000:
            continue
        found = True
        require(re.fullmatch('[a-z_][a-z0-9_-]{0,31}', row[0]) and 1000 <= gid < 60000)
        directory = home/row[0]
        require(directory.resolve(strict=True) == directory and directory.is_dir()
                and directory.stat().st_uid == uid and directory.stat().st_dev == home.stat().st_dev)
        try:
            result = subprocess.run(['/usr/bin/python3', '-I', '-B',
                                     '/usr/local/sbin/ming-state-compat', str(directory)],
                                    user=uid, group=gid, extra_groups=(), cwd='/', env={},
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=6)
        except (OSError, subprocess.SubprocessError):
            raise Refused(STATE) from None
        require(result.returncode == 0, STATE)
    require(found)


def preflight(previous, target, request):
    verify_pair(previous, target, request)
    home = Path('/home')

    def approved(path, uid):
        return (path.resolve(strict=True) == path and path.is_dir()
                and path.stat().st_uid == uid and path.stat().st_dev == home.stat().st_dev)

    files = prepare(previous, target, home, approved)
    inspect_users(files['passwd'], home)
    return files


def install_accounts(target, files, marker, build_id):
    # Write passwd last. A partial install is never marked healthy. Do not
    # record password digests or account names in the receipt.
    for name in ('subuid', 'subgid', 'gshadow', 'group', 'shadow', 'passwd'):
        if name not in files:
            continue
        path = target/name
        info = path.lstat() if path.exists() else None
        mode = stat.S_IMODE(info.st_mode) if info else 0o644
        gid = info.st_gid if info else 0
        private_file(path, files[name], mode, gid)
        installed = path.lstat()
        require(stat.S_ISREG(installed.st_mode) and installed.st_uid == 0 and installed.st_gid == gid
                and stat.S_IMODE(installed.st_mode) == mode and path.read_text() == files[name])
    # Persist the account renames before creating the success receipt.
    fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    private_file(marker, json.dumps({'build_id': build_id}), 0o600)
    os.sync()


def before_stage():
    parser = argparse.ArgumentParser()
    parser.add_argument('--preflight-root', required=True, type=Path)
    parser.add_argument('--version', required=True)
    parser.add_argument('--build-id', required=True)
    args = parser.parse_args()
    root = args.preflight_root
    require(os.geteuid() == 0 and not Path('/run/live/medium').exists())
    require(root.parent == Path('/run') and root.name.startswith('ming-ota-check.')
            and root.resolve(strict=True) == root and root.is_mount()
            and os.statvfs(root).f_flag & os.ST_RDONLY)
    for name in ('ming-slot-users', 'ming-state-compat'):
        helper = root/'usr/local/sbin'/name
        info = helper.lstat()
        require(helper.resolve(strict=True) == helper and stat.S_ISREG(info.st_mode)
                and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o755, STATE)
    preflight(Path('/etc'), root/'etc', vars(args))


def migrate():
    require(os.geteuid()==0 and not Path('/run/live/medium').exists())
    state_dir=Path('/home/.ming-ota')
    require(state_dir.resolve(strict=True)==state_dir and state_dir.stat().st_uid==0
            and not state_dir.stat().st_mode & 0o022)
    request=trusted(state_dir/'ab-transaction.json')
    if request.get('status')!='pending':
        return
    status=json.loads(subprocess.check_output(['/usr/local/sbin/ming-ota-ab','status'],timeout=10))
    if status['active_slot']!=request['target_slot']:
        return
    receipt=trusted(Path('/etc/ming-os-build.json'))
    require(status['inactive_slot']==request['previous_slot'] and
            receipt['build_id']==request['build_id'] and receipt['version']==request['version'])
    marker=Path('/etc/ming-update/account-migration.json')
    volume=status['inactive']
    device=Path('/dev/disk/by-uuid')/volume['uuid']
    require(str(device)==volume['device'] and stat.S_ISBLK(device.stat().st_mode))
    require(subprocess.run(['findmnt','-n','-S','UUID='+volume['uuid']],
                           stdout=subprocess.DEVNULL,timeout=5).returncode==1)
    with tempfile.TemporaryDirectory(prefix='ming-slot-',dir='/run') as scratch:
        subprocess.run(['mount','-t','ext4','-o','ro,noload,nosuid,nodev,noexec',str(device),scratch],
                       check=True,timeout=15)
        try:
            old=Path(scratch)/'etc'
            require(old.resolve(strict=True)==old and
                    trusted(old/'ming-update/slots.json')==trusted(Path('/etc/ming-update/slots.json')))
            target=Path('/etc')
            if marker.exists():
                # A power cut after migration but before health confirmation.
                require(trusted(marker).get('build_id') == receipt['build_id'])
                verify_pair(old, target, request)
                inspect_users((target/'passwd').read_text(), Path('/home'))
                return
            files = preflight(old, target, request)
            install_accounts(target, files, marker, receipt['build_id'])
        finally:
            subprocess.run(['umount',scratch],check=True,timeout=12)


if __name__=='__main__':
    try:
        if len(sys.argv) > 1:
            before_stage()
        else:
            migrate()
    except Refused as exc:
        reason = {LOGIN: 'login', GROUP: 'group', STATE: 'state'}.get(str(exc))
        if reason and len(sys.argv) == 1 and os.geteuid() == 0:
            try:
                private_file(Path('/run/ming-slot-compat-reason'), reason+'\n', 0o600)
            except OSError:
                pass
        raise SystemExit(str(exc))
    except (ValueError,KeyError,OSError,RuntimeError,subprocess.SubprocessError,TypeError):
        # No account names, command output or private input in the journal.
        raise SystemExit('Ming account migration could not be verified.')
