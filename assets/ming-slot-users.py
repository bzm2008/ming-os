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


class Refused(ValueError):
    pass


def require(condition):
    if not condition:
        raise Refused('无法验证升级前后的账户对应关系，保留原系统。')


def records(etc, name, width):
    path = etc/name
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
            and not info.st_mode & 0o022 and info.st_size < 8*1024*1024)
    result = {}
    for line in path.read_text().splitlines():
        if not line:
            continue
        fields = line.split(':')
        require(len(fields) == width and fields[0] and fields[0] not in result)
        result[fields[0]] = fields
    return result


def prepare(previous, target, home, approved):
    old, new = {}, {}
    for filename, count in [('passwd',7),('group',4),('shadow',9),('gshadow',4)]:
        old[filename] = records(previous,filename,count)
        new[filename] = records(target,filename,count)
    require(not any(1000 <= int(r[2]) < 60000 for r in new['passwd'].values()))
    users = {}
    primary = {}
    for name, row in old['passwd'].items():
        uid, gid = int(row[2]), int(row[3])
        if not 1000 <= uid < 60000:
            continue
        require(name not in ('minglive','nobody','root') and name not in new['passwd']
                and re.fullmatch('[a-z_][a-z0-9_-]{0,31}',name) and row[1]=='x'
                and row[5]=='/home/'+name and row[6] in ('/bin/bash','/bin/sh','/usr/bin/bash')
                and uid not in users.values() and 1000 <= gid < 60000)
        require(approved(home/name,uid) and name in old['shadow'] and name not in new['shadow'])
        require(bool(old['shadow'][name][1]))
        users[name] = uid
        primary[gid] = name
        new['passwd'][name] = row
        new['shadow'][name] = old['shadow'][name]
    require(users)
    transferable = {'sudo','audio','video','render','netdev','plugdev','lp','scanner','bluetooth',
                    'lpadmin','cdrom','dialout','users'}
    admin = False
    seen = set()
    for group, row in old['group'].items():
        gid = int(row[2])
        members = set(row[3].split(',')) & users.keys()
        if gid in primary or (1000 <= gid < 60000 and members):
            require(group not in new['group'] and group not in new['gshadow'] and gid not in seen
                    and not any(int(entry[2])==gid for entry in new['group'].values())
                    and re.fullmatch('[a-z_][a-z0-9_-]{0,31}',group))
            seen.add(gid)
            new['group'][group] = [group,'x',str(gid),'']
            new['gshadow'][group] = [group,'!','','']
        elif group not in transferable or group not in new['group']:
            continue
        if group=='sudo':
            admin = any(not old['shadow'][n][1].startswith(('!', '*')) for n in members)
        for file in ('group','gshadow'):
            if group in new[file]:
                dest = new[file][group]
                dest[3] = ','.join(sorted((set(dest[3].split(',')) | members) - {''}))
    require(set(primary) <= seen and admin)
    return {k:''.join(':'.join(row)+'\n' for row in v.values()) for k,v in new.items()}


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
            for name in ('gshadow','group','shadow','passwd'):
                info=(target/name).lstat()
                private_file(target/name,files[name],stat.S_IMODE(info.st_mode),info.st_gid)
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
