"""Ming OS 27 Debian mirror selection. No custom URLs, no relaxed trust options."""
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import urllib.request
import urllib.parse

ARCHIVE_KEYS=Path('/usr/share/keyrings/debian-archive-keyring.gpg')
LIST=Path('/etc/apt/sources.list')
STATE=Path('/etc/apt/ming27')
SOURCE=Path('/etc/apt/sources.list.d/ming-debian.list')
MIRRORS={
    'debian': ('Debian 官方','https://deb.debian.org/debian','https://security.debian.org/debian-security'),
    'tuna': ('清华大学','https://mirrors.tuna.tsinghua.edu.cn/debian','https://mirrors.tuna.tsinghua.edu.cn/debian-security'),
    'ustc': ('中国科学技术大学','https://mirrors.ustc.edu.cn/debian','https://mirrors.ustc.edu.cn/debian-security'),
    'aliyun': ('阿里云','https://mirrors.aliyun.com/debian','https://mirrors.aliyun.com/debian-security'),
}
SUITES=('trixie','trixie-updates','trixie-security')
PROFILES=('auto',*MIRRORS)
COMPONENTS='main contrib non-free-firmware'


def baseline():
    lines = []
    for suite in SUITES:
        url = MIRRORS["debian"][2 if suite.endswith("security") else 1]
        lines.append(f"deb [signed-by={ARCHIVE_KEYS}] {url} {suite} {COMPONENTS}\n")
    return "".join(lines)


def render(profile, state=STATE):
    if profile not in PROFILES:
        raise ValueError('未知的软件源')
    # File names change between profiles, so APT indexes never masquerade as
    # another profile. The two signed archives have distinct mirror lists.
    return '# Managed by Ming OS 27: '+profile+'\n'+''.join(
        'deb [signed-by=%s] mirror+file:%s/%s-%s.list %s %s\n' %
        (ARCHIVE_KEYS,state,profile,'security' if suite.endswith('security') else 'main',suite,COMPONENTS)
        for suite in SUITES)


def paths(profile, ranking=None):
    if profile not in PROFILES:
        raise ValueError('选择无效')
    if profile == 'auto':
        # Start on Debian, then allow measured mirrors after user confirmation.
        order=list(dict.fromkeys(k for k in (ranking or []) if k in MIRRORS))
        order+= [k for k in MIRRORS if k not in order]
    else:
        order=[profile] + ([] if profile=='debian' else ['debian'])
    return {archive:''.join(f'{MIRRORS[k][index]}/\tpriority:{n}\n' for n,k in enumerate(order,1))
            for index,archive in [(1,'main'),(2,'security')]}


def metadata(raw, suite, now):
    if suite not in SUITES or len(raw)>512*1024:
        raise ValueError('索引类型或大小不符')
    with tempfile.TemporaryDirectory(prefix='ming-source-') as tmp:
        message=Path(tmp)/'InRelease'
        message.write_bytes(raw)
        result=subprocess.run(['/usr/bin/gpgv','--keyring',str(ARCHIVE_KEYS),str(message)],
                              stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=8)
        if result.returncode:
            raise ValueError('签名未通过')
    text=raw.decode('utf-8')
    fields=dict(re.findall('^(Date|Valid-Until|Codename|Architectures|Components): (.+)$',text,re.M))
    if (fields.get('Codename')!=suite or 'amd64' not in fields.get('Architectures','').split()
            or not (set(fields.get('Components','').split()) &
                    ({'main','updates/main'} if suite=='trixie-security' else {'main'}))):
        raise ValueError('版本或架构不匹配')
    date=parsedate_to_datetime(fields['Date']).timestamp()
    if date>now+600 or (suite!='trixie' and (
            'Valid-Until' not in fields or parsedate_to_datetime(fields['Valid-Until']).timestamp()<=now)):
        raise ValueError('索引时间不可信或已过期')
    return int(date)


def probe(key):
    started=time.monotonic()
    checked={}
    for suite in SUITES:
        url=MIRRORS[key][2 if suite.endswith('security') else 1]+'/dists/'+suite+'/InRelease'
        try:
            with urllib.request.urlopen(url,timeout=7) as response:
                if urllib.parse.urlsplit(response.geturl()).scheme != 'https':
                    raise ValueError('非加密重定向')
                raw=response.read(512*1024+1)
            checked[suite]=metadata(raw,suite,time.time())
        except (OSError,ValueError,KeyError,UnicodeError,subprocess.SubprocessError,TypeError) as exc:
            reason=str(exc) if isinstance(exc,ValueError) and str(exc) in (
                '签名未通过','版本或架构不匹配','索引时间不可信或已过期') else '暂时无法验证'
            return dict(id=key,ok=False,message=suite+' · '+reason,dates=checked)
    return dict(id=key,ok=True,ms=int((time.monotonic()-started)*1000),dates=checked)


def measure():
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(probe,MIRRORS))
    valid=[r for r in results if r['ok']]
    for record in valid:
        if any(max(o['dates'][s] for o in valid)-record['dates'][s] > 21600 for s in SUITES):
            record.update(ok=False,message='同步滞后，建议选择其他镜像')
    return results


def preferred(results):
    return [r['id'] for r in sorted((r for r in results if r['ok']),key=lambda r:r['ms'])]


def replace(path,text):
    tmp=None
    try:
        with tempfile.NamedTemporaryFile(mode='w',dir=path.parent,delete=False,encoding='utf-8') as stream:
            tmp=Path(stream.name)
            os.fchmod(stream.fileno(),0o644)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp,path)
    finally:
        if tmp is not None and tmp.exists():
            tmp.unlink()


def active():
    try:
        text=SOURCE.read_text()
    except OSError:
        return None
    return next((name for name in PROFILES if text==render(name)),None)


def provision():
    # This path is not reachable through the privileged desktop command.
    if (os.geteuid()!=0 or not Path('/tmp/ming-build/iso27/.building').is_file()
            or LIST.read_text()!=baseline() or SOURCE.exists()):
        raise RuntimeError('预置源布局已变化')
    STATE.mkdir(mode=0o755,exist_ok=True)
    for name in PROFILES:
        for archive,data in paths(name).items():
            replace(STATE/(name+'-'+archive+'.list'),data)
    replace(SOURCE,render('auto'))
    replace(LIST,'# Ming OS: /etc/apt/sources.list.d/ming-debian.list\n')


def apply(profile):
    if (os.geteuid()!=0 or profile not in PROFILES or Path('/run/live/medium').exists()
            or not STATE.is_dir() or STATE.is_symlink() or SOURCE.is_symlink()):
        raise ValueError('当前环境不支持更改软件源')
    with open(STATE/'lock','a') as handle:
        fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        old=active()
        if not old or LIST.read_text()!='# Ming OS: /etc/apt/sources.list.d/ming-debian.list\n':
            raise ValueError('检测到自定义源，未改动任何配置。')
        if profile=='auto':
            ranking=preferred(measure())
        else:
            ranking=[profile] if probe(profile)['ok'] else []
        if not ranking:
            raise ValueError('无法验证所选来源，保留当前配置。')
        files={STATE/(profile+'-'+archive+'.list'):data for archive,data in paths(profile,ranking).items()}
        files[SOURCE]=render(profile)
        originals={p:p.read_text() for p in files}
        try:
            for path,data in files.items():
                replace(path,data)
            # Scope to our source file; custom repositories are not touched.
            r=subprocess.run(['/usr/bin/apt-get','-o','Dir::Etc::sourcelist='+str(SOURCE),
                              '-o','Dir::Etc::sourceparts=-','-o','APT::Get::List-Cleanup=false',
                              '-o','Acquire::Retries=2','-o','Acquire::https::Timeout=12',
                              '-o','APT::Update::Error-Mode=any','update'],
                             env={'PATH':'/usr/sbin:/usr/bin:/bin','LC_ALL':'C.UTF-8'},
                             timeout=240,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            if r.returncode:
                raise RuntimeError('索引未完整刷新，已恢复原配置。')
        except BaseException:
            for path,content in originals.items():
                replace(path,content)
            raise
