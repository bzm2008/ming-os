"""Compare two real Ming payloads in disposable OSTree and full-copy stores.

No actual boot entry is changed. Measure the filesystem layer and transfers
separately from boot acceptance in the main QEMU workflow.
"""
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time

def call(*args):
    return subprocess.check_output(args,universal_newlines=True,timeout=180).strip()


def size(root):
    return int(call('du','-s','-B1',root).split()[0])


def stage(base,root):
    for folder,dest in [('apps/ming-recorder','usr/local/lib/ming-os/ming-recorder'),
                        ('apps/ming-calculator','usr/local/lib/ming-os/ming-calculator'),
                        ('apps/papyrus/workbench','usr/share/ming-papyrus/workbench'),
                        ('desktop/shell/ming_shell','usr/lib/ming-os/ming_shell'),
                        ('desktop/design/wallpapers','usr/share/backgrounds/ming')]:
        shutil.copytree(base/folder,root/dest,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    for name in ('ming-store','ming-files','ming-settings','ming-feedback27'):
        (root/'usr/local/bin').mkdir(exist_ok=True)
        shutil.copyfile(base/'assets'/(name+'.py'),root/'usr/local/bin'/name)


def manifest(root):
    return {str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file()}


class Local(SimpleHTTPRequestHandler):
    transferred=0
    def log_message(self,*_):
        pass
    def copyfile(self,source,target):
        while True:
            buf=source.read(65536)
            if not buf:
                return
            type(self).transferred+=len(buf)
            target.write(buf)


def run(tmp):
    a,b=tmp/'alpha4',tmp/'beta'
    repo=tmp/'origin'
    cache=tmp/'client'
    stage(Path('_old'),a)
    stage(Path('.'),b)
    ma,mb=manifest(a),manifest(b)
    assert ma!=mb and any(mb.get(k)==v for k,v in ma.items())
    slots=tmp/'slots'
    shutil.copytree(a,slots/'A')
    full_first=size(slots)
    start=time.monotonic()
    shutil.copytree(b,slots/'B')
    full_elapsed=time.monotonic()-start
    full_extra=size(slots)-full_first
    assert manifest(slots/'B')==mb
    os.environ['GNUPGHOME']=str(tmp/'signing')
    Path(os.environ['GNUPGHOME']).mkdir(mode=0o700)
    call('gpg','--batch','--pinentry-mode','loopback','--passphrase','','--quick-generate-key',
         'Ming tree QA <test@example.invalid>','ed25519','sign','1d')
    key=next(x.split(':')[9] for x in call('gpg','--with-colons','--list-keys').splitlines()
             if x.startswith('fpr:'))
    pub=tmp/'test.gpg'
    call('gpg','--export','--output',pub,key)
    def origin(*args): return call('ostree','--repo='+str(repo),*args)
    def client(*args): return call('ostree','--repo='+str(cache/'repo'),*args)
    cache.mkdir()
    origin('init','--mode=archive')
    client('init','--mode=bare-user-only')
    server=ThreadingHTTPServer(('127.0.0.1',0),lambda *args,**kw:Local(*args,directory=str(repo),**kw))
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        client('remote','add','--gpg-import='+str(pub),'fixture','http://127.0.0.1:%d'%server.server_port)
        # bare-user-only does not preserve arbitrary owners or xattrs. Compose
        # normalized root-owned payload trees at the origin, then fsck both.
        def transfer(source,checkout):
            commit=origin('commit','--owner-uid=0','--owner-gid=0','--no-xattrs','--branch=lab','--subject='+source.name,
                          '--gpg-sign='+key,'--tree=dir='+str(source))
            before=Local.transferred
            start=time.monotonic()
            client('pull','fixture','lab')
            assert client('rev-parse','fixture:lab')==commit
            client('checkout','--user-mode',commit,checkout)
            return dict(commit=commit,transfer=Local.transferred-before,seconds=round(time.monotonic()-start,3))
        first=transfer(a,cache/'A')
        used=size(cache)
        second=transfer(b,cache/'B')
        extra=size(cache)-used
        assert manifest(cache/'A')==ma and manifest(cache/'B')==mb
        shared=sum((cache/'A'/k).samefile(cache/'B'/k) for k in ma if mb.get(k)==ma[k])
        assert shared and second['transfer']<first['transfer']
        origin('fsck','--quiet')
        client('fsck','--quiet')
        # Simulate an unhealthy candidate without modifying any bootloader.
        current=cache/'active'
        current.symlink_to('A')
        for target,expected in [('B',mb),('A',ma)]:
            pending=cache/'next'
            pending.symlink_to(target)
            os.replace(pending,current)
            assert manifest(current)==expected
        return dict(scope='Ming payload only, no system boot',first=first,second=second,
                    files_before=len(ma),files_after=len(mb),shared_inodes=shared,
                    full_copy_extra_bytes=full_extra,full_copy_seconds=round(full_elapsed,3),
                    tree_extra_bytes=extra,reverted_contents=True,signatures='test-only')
    finally:
        server.shutdown()
        server.server_close()
        call('gpgconf','--kill','gpg-agent')


if __name__=='__main__':
    assert Path('/.dockerenv').exists() and os.getenv('GITHUB_ACTIONS')=='true' and os.getuid()!=0
    with tempfile.TemporaryDirectory() as tmp:
        data=run(Path(tmp))
        print(json.dumps(data,indent=2))
        (Path.home()/'tree.json').write_text(json.dumps(data,indent=2))
