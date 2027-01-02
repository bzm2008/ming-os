"""Authorized, exact APT upgrades of installed applications only."""
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from updates import APP_LABELS, VERSION, available_apps, busy


def plan(args, rows, running=busy):
    if not 1 <= len(args) <= len(APP_LABELS):
        raise ValueError('请选择要更新的应用。')
    expected = {r['name']: r['candidate'] for r in rows}
    targets = {}
    for arg in args:
        name, sep, version = arg.partition('=')
        if not sep or name in targets or name not in APP_LABELS or not VERSION.fullmatch(version):
            raise ValueError('不支持此更新请求。')
        if expected.get(name) != version:
            raise ValueError('版本已变化，请重新检查并确认。')
        if running(name):
            raise ValueError(APP_LABELS[name]+' 正在使用，请保存工作并退出后再试。')
        targets[name] = version
    return targets


def command(argv):
    return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, universal_newlines=True,errors='replace',
                          env={'LC_ALL':'C.UTF-8','PATH':'/usr/sbin:/usr/bin:/sbin:/bin',
                               'DEBIAN_FRONTEND':'noninteractive'},cwd='/')


def status(name):
    result = command(['/usr/bin/dpkg-query','-W','-f=${db:Status-Abbrev}\t${Version}',name])
    fields = result.stdout.strip().split('\t')
    return fields[1] if result.returncode == 0 and len(fields)==2 and fields[0].strip()=='ii' else None


def perform(args):
    if os.geteuid() != 0 or Path('/run/live/medium').is_dir():
        raise ValueError('请在已安装的桌面中通过管理员授权操作。')
    if args == ['--refresh']:
        result=command(['/usr/bin/apt-get','-o','Acquire::Retries=2',
                        '-o','APT::Update::Error-Mode=any','update'])
        if result.returncode:
            raise RuntimeError('应用来源未完全刷新，请在商店检查来源和网络。')
        return '已刷新应用索引。'
    if not args or args[0] not in ('--upgrade','--download'):
        raise ValueError('不支持的操作。')
    targets=plan(args[1:],available_apps())
    held=command(['/usr/bin/apt-mark','showhold'])
    if held.returncode or set(held.stdout.split()) & targets.keys():
        raise ValueError('存在锁定版本，未更改应用。')
    cmd=['/usr/bin/apt-get','--no-remove','--no-install-recommends','--only-upgrade',
         '-o','Dpkg::Use-Pty=0','-o','Dpkg::Lock::Timeout=45','-o','Acquire::Retries=2',
         'install',*args[1:]]
    simulation=command(cmd[:1]+['--simulate']+cmd[1:])
    changed={x.split(':')[0] for x in re.findall(r'^Inst (\S+)',simulation.stdout,re.M)}
    if simulation.returncode or changed != set(targets) or re.search(r'^Remv ',simulation.stdout,re.M):
        raise ValueError('这次操作还需要更新其他组件。请先通过系统更新处理依赖。')
    extra=['-y']
    if args[0]=='--download':
        extra.append('--download-only')
    for name in targets:
        if busy(name):
            raise ValueError(APP_LABELS[name]+' 刚刚启动，请退出后再试。')
    result = command(cmd[:1]+extra+cmd[1:])
    if result.returncode:
        raise RuntimeError('未完成更新。请检查软件源、可用空间和其他安装任务。')
    if args[0]=='--download':
        return '更新包已下载到系统缓存。安装前将再次检查版本。'
    if any(status(name)!=version for name,version in targets.items()):
        raise RuntimeError('无法核实更新后的版本，请在应用商店查看状态。')
    return '已核对 %d 个应用版本。' % len(targets)


def main():
    try:
        print(perform(sys.argv[1:]))
    except (RuntimeError, ValueError, OSError, SystemError, ImportError) as exc:
        print(str(exc) if isinstance(exc,(RuntimeError, ValueError)) else '软件包服务暂不可用。')
        return 1
    return 0
