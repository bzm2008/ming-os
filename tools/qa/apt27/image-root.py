"""Disposable diagnostic for the exact 05 root and the current installer scripts."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import secrets
import time
import subprocess
import sys

APP=Path('/usr/local/lib/ming-os')
PROBE=Path('/qa')
VERSION="27.0.0"
def require(value, message):
    if not value:
        raise RuntimeError(message)


def invoke(argv):
    process=subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=240,universal_newlines=True)
    if process.returncode:
        # Never forward free-form repository output, paths or arbitrary release data.
        print(json.dumps(dict(step=argv[0].split('/')[-1], rc=process.returncode)))
    return process


def diagnose(api, target, version):
    result=api.preview(target,'git',version,local=True)
    print('preview',json.dumps({k:result.get(k) for k in ('ok','code','download_bytes','problem_package')}))
    if not result.get('ok'):
        try:
            api._worker(str(target),'git',version,True)
        except Exception as error:
            import traceback
            print("reason",type(error).__name__,[frame.lineno for frame in traceback.extract_tb(error.__traceback__)
                 if Path(frame.filename).name=='ming_apt_plan.py'])
        import apt
        cache=apt.Cache(memonly=True)
        try:
            candidate=cache["git"].candidate
            print("candidate",dict(same_version=candidate.version==version,
                same_bytes=target.stat().st_size==candidate.size,
                same_hash=hashlib.sha256(target.read_bytes()).hexdigest()==candidate.record.get("SHA256"),
                signed=all(o.trusted for o in candidate.origins if o.archive!="now")))
            rc,out=api._run(["/usr/bin/apt-get","-s","--no-remove","--no-install-recommends","install",str(target)])
            for row in out.splitlines():
                m=api._ACTION.fullmatch(row)
                if m:
                    print("planned",m[1],m[2],dict(is_local=m[6]=="local-deb",
                          also_local="local-deb" in m[6],debian="Debian" in m[6], arch=m[7]))
        finally:
            cache.close()
        return False
    print("initial",[(d["name"], d["version"],d["source"],d["download_bytes"]) for d in result["dependencies"]])
    return True


def main():
    require(os.environ.get('MING_PROBE_ROOT')=='1' and Path('/.dockerenv').is_file() and
            os.geteuid()==0 and Path('/usr/local/bin/ming-store').is_file() and Path.cwd()==Path('/tmp') and
            json.loads(Path('/etc/ming-os-build.json').read_text())['source_commit']==os.environ['BASE_COMMIT'] and
            not any(p.is_symlink() for p in (APP,PROBE,Path('/tmp/ming-check'))),"guest copy only")
    for source,dest in [('ming_apt_plan.py',APP/'ming_apt_plan.py'),('ming_install_review.py',APP/'ming_install_review.py'),
                        ('ming-store-core.py',APP/'ming-store-core.py'),('ming-package-installer.py',Path('/usr/local/sbin/ming-package-installer')),
                        ('ming-store-control.py',Path('/usr/local/sbin/ming-store-control'))]:
        require(not dest.is_symlink() and not (PROBE/source).is_symlink(),'source')
        shutil.copyfile(PROBE/source,dest)
        os.chmod(dest,0o755 if dest.parent.name=='sbin' else 0o644)
    methods=APP/'apt-file-methods'
    methods.mkdir(mode=0o755,exist_ok=True)
    for method in ('file','copy'):
        loc=methods/method
        if not loc.is_symlink():
            loc.symlink_to('/usr/lib/apt/methods/'+method)
        require(os.readlink(loc)=='/usr/lib/apt/methods/'+method,'method')
    Path('/usr/sbin/policy-rc.d').write_text('#!/bin/sh\nexit 101\n')
    Path('/usr/sbin/policy-rc.d').chmod(0o755)
    sys.path.insert(0,str(APP))
    import ming_apt_plan as api
    import ming_install_review as policy
    core=runpy.run_path(str(APP/'ming-store-core.py'))
    driver=core['DebianAptProvider'](catalog_root='/usr/share/ming-os/store/catalog')
    info=driver.resolve('git')
    version=info['resolved_version']
    require(not driver.installed_state('git')['installed'],'initially present')
    folder=Path('/tmp/ming-check')
    folder.mkdir()
    import pwd
    os.chown(folder,pwd.getpwnam('_apt').pw_uid,0)
    os.chdir(folder)
    before=hashlib.sha256(Path('/var/lib/dpkg/status').read_bytes()).hexdigest()
    require(invoke(['apt-get','-o','Acquire::Retries=3','download',info['apt_target']]).returncode==0,'download')
    original,=folder.glob('git_*.deb')
    local=folder/'软件 安装测试.deb'
    original.rename(local)
    require(diagnose(api,local,version),'trustworthy dependency preview required')
    require(hashlib.sha256(Path('/var/lib/dpkg/status').read_bytes()).hexdigest()==before,'preview mutation')
    first=policy.review(str(local),'git',version,local=True)
    require(first['primary']['name']=='git','local approval')
    p=invoke(['ming-authorized-action','package','install',str(local)])
    reply=json.loads(p.stdout.strip().splitlines()[-1]) if p.stdout.strip() else {}
    print('local',json.dumps({k:reply.get(k) for k in ('ok','state','error_code','installed')}))
    if p.returncode:
        diagnose(api,local,version)
    require(p.returncode==0 and reply.get('ok') and reply.get('version')==version and
            driver.installed_state('git')['installed'],'local execution')
    require(invoke(['git','--version']).returncode==0,'git')
    require(Path('/run/user').stat().st_dev != Path('/run').stat().st_dev, 'private request volume')
    control=runpy.run_path('/usr/local/sbin/ming-store-control')['StoreControl']()
    owner=pwd.getpwnam('nobody')
    uid=owner.pw_uid
    folder=Path('/run/user')
    for name in (str(uid),'ming-os','store','requests'):
        folder=folder/name
        folder.mkdir(mode=0o700)
        os.chown(folder,uid,owner.pw_gid)
    for action in ('remove','install','remove'):
        key=secrets.token_hex(16)
        path=folder/(key+'.json')
        path.write_text(json.dumps(dict(schema=core['TRANSACTION_SCHEMA'], request_id=key, uid=uid,
                             action=action, provider='debian-apt', app_id='git',expected_version=version,
                             created_at=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()))))
        path.chmod(0o600)
        os.chown(path,uid,owner.pw_gid)
        with control._claim_request(uid, key):
            reply=control._execute_request(uid, owner, action, key)
        print('store',action,json.dumps({k:reply.get(k) for k in ('ok','state','error_code')}))
        require(reply['ok'] and reply['state']=='succeeded' and not path.exists(),'store '+action)
        require(driver.installed_state('git')['installed']==(action=='install'),'package-state')
        require(bool(shutil.which('git'))==(action=='install'),'executable-state')
    audit=invoke(['dpkg','--audit'])
    require(audit.returncode==0 and not audit.stdout.strip(),'dpkg audit')
    print('PASS: exact earlier root with current packaging code. Not a new ISO or desktop approval test.')


if __name__=='__main__':
    main()
