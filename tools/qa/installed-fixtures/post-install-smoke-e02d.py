#!/usr/bin/env python3
"""Synthetic installed-system checks. Do not run in live installer or on a personal system."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import hashlib
import zipfile

COMMIT = 'cd5cd0e8a6009a0e24cd7d5378347fa87e540df9'
PAPYRUS = '0.1.0~preview6qa.2'
MARK = 'MING QA 4G'

def cmd(*args, **kw):
    return subprocess.run(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=25, check=True, **kw).stdout.strip()

def main():
    if os.geteuid() == 0 or len(sys.argv) != 3 or not re.fullmatch(
        r'2642-rc4-cd5cd0e8a600-[0-9]{8}T[0-9]{6}Z', sys.argv[2] if len(sys.argv)==3 else ''
    ):
        raise SystemExit('Usage (non-root QA guest only): post-install-smoke-afdc.py NEW_OUTPUT EXPECTED_BUILD_ID')
    install = json.loads(Path('/etc/ming-os-build.json').read_text())
    if install.get('source_commit') != COMMIT or install.get('build_id') != sys.argv[2]:
        raise SystemExit('Unexpected installed build.')
    if cmd('findmnt', '-n', '-o', 'FSTYPE', '/') != 'ext4' or 'boot=live' in Path('/proc/cmdline').read_text().split():
        raise SystemExit('Refusing non-stock or Live root: install and restart first.')
    source_root = Path(cmd('findmnt', '-n', '-o', 'SOURCE', '/')).resolve(strict=True)
    if not re.fullmatch(r'/dev/vda[0-9]+', str(source_root)) or cmd(
        'lsblk', '-dno', 'PARTLABEL', str(source_root)
    ) != 'MING-ROOT-A':
        raise SystemExit('Root is not the stock blank-disk UEFI A slot.')
    if any(p.name not in {'lo'} for p in Path('/sys/class/net').iterdir()):
        raise SystemExit('Provenance check requires disconnected disposable guest.')
    mem = int(re.search(r'^MemTotal:\s+([0-9]+)', Path('/proc/meminfo').read_text(), re.M)[1])
    if not 3150000 < mem <= 4194304:
        raise SystemExit('Unexpected guest memory capacity.')
    dest = Path(sys.argv[1]).resolve()
    dest.mkdir(exist_ok=False)
    library = dest / 'data'
    env = {**os.environ, 'XDG_DATA_HOME': str(library)}
    packages = ['ming-papyrus-workbench', 'libreoffice-writer', 'libreoffice-calc',
                'libreoffice-impress', 'libreoffice-draw', 'libreoffice-l10n-zh-cn']
    installed = {p: cmd('dpkg-query', '-W', '-f=${db:Status-Abbrev}${Version}', p)
                 for p in packages}
    assert all(v.startswith('ii ') for v in installed.values())
    assert installed[packages[0]] == f'ii {PAPYRUS}'
    deadline = time.monotonic() + 70
    while True:
        service = cmd('systemctl', 'show', '-p', 'Result', '-p', 'ActiveState', 'ming-service-profile.service')
        if {'Result=success', 'ActiveState=active'} <= set(service.splitlines()):
            break
        if 'ActiveState=failed' in service or time.monotonic() >= deadline:
            raise RuntimeError(service)
        time.sleep(2)
    assert cmd('systemctl', 'is-enabled', 'cups.socket') == 'enabled'
    assert cmd('systemctl', 'is-active', 'cups.socket') == 'active'
    assert 'scheduler is running' in cmd('lpstat', '-r', env={**os.environ, 'LC_ALL':'C'})
    def papyrus(action, payload):
        res=json.loads(cmd('/usr/bin/papyrus-workbench', action, input=json.dumps(payload), env=env))
        assert res['ok'] and res['version']==1, res
        return res['result']
    data = {
        'docx': {'blocks': [{'style':'heading','text':'4 GiB 验收'}, {'style':'paragraph','text':MARK}]},
        'xlsx': {'columns': ['项目','数量'], 'rows': [[MARK,20],['办公',8]], 'totals': [1]},
        'pptx': {'slides': [{'title':f'第 {i} 页', 'bullets':[MARK if i==2 else '合成演示']} for i in range(1,9)]},
        'pdf': {'blocks': [{'style':'heading','text':'验收'}, {'style':'paragraph','text':MARK}]},
    }
    proof = {'source_commit':COMMIT,'build_id':install['build_id'],'guest_memtotal_kib':mem,'packages':installed,
             'service':service,'cups_socket':'enabled & active','exports':{}}
    for kind, payload in data.items():
        item = papyrus('create', {'kind':kind,'title':f'铭系统离线测试 {kind}','data':payload})
        exported = papyrus('export', {'id':item['id']})
        path = Path(exported['path']).resolve(strict=True)
        assert path.is_relative_to(library), path
        final = dest/f'qa-document.{kind}'
        shutil.copyfile(path, final)
        if kind == 'pdf':
            assert final.read_bytes().startswith(b'%PDF-'), final
        else:
            part = dict(docx='word/document.xml', xlsx='xl/worksheets/sheet1.xml', pptx='ppt/slides/slide2.xml')[kind]
            with zipfile.ZipFile(final) as z:
                assert z.testzip() is None
                text = z.read(part)
                if kind == 'xlsx':
                    assert b'SUM(B2:B3)' in text
                    assert MARK.encode() in (text if 'xl/sharedStrings.xml' not in z.namelist() else z.read('xl/sharedStrings.xml'))
                else:
                    assert MARK.encode() in text
        with final.open('rb') as exported_file:
            sha = hashlib.file_digest(exported_file, 'sha256').hexdigest()
        proof['exports'][kind]={'name':final.name,'bytes':final.stat().st_size,'sha256':sha}
    (dest/'installed-smoke.json').write_text(json.dumps(proof,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(proof,ensure_ascii=False,indent=2))

if __name__=='__main__':
    main()
