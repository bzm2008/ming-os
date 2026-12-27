#!/usr/bin/python3 -I
"""Migrate ordinary local login records between verified slots of one offline OS.

Run just once, before the display manager. Never export databases, recreate
passwords, import root, alter old filesystems, run old programs or modify /home.
"""
from pathlib import Path
import json
import os
import re
import stat
import subprocess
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
                personal = name in users or name in {str(uid) for uid in users.values()}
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
    for database in (old, new):
        require(len({int(row[2]) for row in database['group'].values()}) == len(database['group']), GROUP)
        for name, secret in database['gshadow'].items():
            require(name in database['group'] or not set(users).intersection(
                secret[2].split(',') + secret[3].split(',')), GROUP)
    for name, group in new['group'].items():
        secret = new['gshadow'].get(name, ['', '', '', ''])
        require(not set(users).intersection(group[3].split(',') + secret[2].split(',')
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
            require(personal == set(users).intersection(secret[3].split(',')), GROUP)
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


def trusted(path):
    s=path.lstat()
    require(stat.S_ISREG(s.st_mode) and s.st_uid==0 and s.st_nlink==1 and
            not (s.st_mode & 0o022) and s.st_size<=65536)
    return json.loads(path.read_text())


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
    if marker.exists():
        require(trusted(marker).get('build_id')==receipt['build_id'])
        return
    volume=status['inactive']
    device=Path('/dev/disk/by-uuid')/volume['uuid']
    require(str(device)==volume['device'] and stat.S_ISBLK(device.stat().st_mode))
    require(subprocess.run(['findmnt','-n','-S','UUID='+volume['uuid']],
                           stdout=subprocess.DEVNULL,timeout=5).returncode==1)
    def approved(path,uid):
        return (path.resolve(strict=True)==path and path.is_dir()
                and path.stat().st_uid==uid and path.stat().st_dev==Path('/home').stat().st_dev)
    with tempfile.TemporaryDirectory(prefix='ming-slot-',dir='/run') as scratch:
        subprocess.run(['mount','-t','ext4','-o','ro,noload,nosuid,nodev,noexec',str(device),scratch],
                       check=True,timeout=15)
        try:
            old=Path(scratch)/'etc'
            require(old.resolve(strict=True)==old and
                    trusted(old/'ming-update/slots.json')==trusted(Path('/etc/ming-update/slots.json')))
            target=Path('/etc')
            files=prepare(old,target,Path('/home'),approved)
            for name in ('subuid', 'subgid', 'gshadow', 'group', 'shadow', 'passwd'):
                if name not in files:
                    continue
                info = (target/name).lstat() if (target/name).exists() else None
                private_file(target/name, files[name], stat.S_IMODE(info.st_mode) if info else 0o644,
                             info.st_gid if info else 0)
            private_file(marker,json.dumps({'build_id':receipt['build_id']}),0o600)
            os.sync()
        finally:
            subprocess.run(['umount',scratch],check=True,timeout=12)


if __name__=='__main__':
    try:
        migrate()
    except (ValueError,KeyError,OSError,RuntimeError,subprocess.SubprocessError,TypeError):
        # No account names, command output or private input in the journal.
        raise SystemExit('Ming account migration could not be verified.')
