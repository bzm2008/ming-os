"""Only re-open the pinned 02 build for this isolated, single-run test recipient."""
from pathlib import Path
import base64
import hashlib
import json
import os
import subprocess
import sys
import time
import zipfile

assert sys.flags.isolated and __debug__ and sys.platform=="linux" and os.geteuid()!=0
os.umask(0o077)
root=Path("/home/runner/work/_temp")
assert Path(os.environ["RUNNER_TEMP"])==root and root.resolve()==root
assert os.environ["GITHUB_REPOSITORY"]=="bzm2008/ming-os"
assert os.environ["GITHUB_REF"]=="refs/heads/codex/qa-2703-fault02"
assert os.environ["RUNNER_ENVIRONMENT"]=="github-hosted" and os.environ["GITHUB_RUN_ATTEMPT"]=="1"
job=os.environ['GITHUB_RUN_ID']
assert job.isdecimal()
repo='repos/bzm2008/ming-os/'
media=root/'media'
cert=root/'receiver.pem'
tmp=Path('/dev/shm')/('isolated-'+job)
def sha(b):
    return hashlib.sha256(b).hexdigest()

def receive():
    assert tmp.resolve()==tmp and tmp.stat().st_mode&0o077==0 and tmp.stat().st_uid==os.getuid()
    grant=root/'ciphertext.json'
    doc=json.loads(grant.read_bytes())
    assert doc["run"]==job and doc["qa_source"]==os.environ["GITHUB_SHA"] and len(doc["parts"])==29
    assert doc["certificate_sha256"]==sha(cert.read_bytes())
    expected=(media/'sealed.sha256').read_text().splitlines()
    assert len(expected)==29
    out=media/'ming-os-27.0.3-amd64.iso'
    with zipfile.ZipFile(root/'sealed.zip') as z,out.open("xb") as iso:
        for i,record in enumerate(doc['parts']):
            name='block-%03d.cms'%i
            assert z.getinfo(name).file_size<65*1024**2
            box=z.read(name)
            assert sha(box)+'  '+name==expected[i]
            base=subprocess.check_output(['openssl','cms','-cmsout','-inform','DER','-outform','DER'],input=box,timeout=20)
            assert sha(base)==record['original']
            header=base64.b64decode(record['cms'],validate=True)
            assert 2048<len(header)<3300
            sealed=header+base[2048:]
            assert sha(sealed)==record['envelope']
            subprocess.run(['openssl','cms','-decrypt','-inform','DER','-binary','-inkey',tmp/'receiver.key','-recip',cert],
                           input=sealed,stdout=iso,stderr=subprocess.DEVNULL,check=True,timeout=60)
    assert out.stat().st_size==1900591104
    with out.open('rb') as s:
        assert hashlib.file_digest(s,'sha256').hexdigest()=='a5d5e6a205a872cc6cdf5bcb38dcb6bebe18f1afc3b0f281324f3dde1a51aa81'
    print('Private candidate 02 whole digest verified',flush=True)

def fetch():
    for n,name,digest in [(18461091825,'inventory','fdd278ede17d7b71ade1ef5cbee62503ceffb273e5b73e85ac3bd8e55083e7c7'),
                          (18459904199,'sealed','a891b14f16e66ee186752b4fbf8bcc09305d6e7348ea06df539f9bfe294f9720')]:
        dest=root/(name+'.zip')
        for attempt in range(3):
            with dest.open('wb') as out:
                ok=subprocess.run(['gh','api',repo+'actions/artifacts/'+str(n)+'/zip'],stdout=out,stderr=subprocess.DEVNULL,timeout=320)
            with dest.open('rb') as stream:
                if ok.returncode==0 and hashlib.file_digest(stream,'sha256').hexdigest()==digest:
                    break
        else:
            raise RuntimeError('artifact digest mismatch')
        if name=='inventory':
            media.mkdir(mode=0o700)
            with zipfile.ZipFile(dest) as z:
                for p in ('build.json','profile.json','index-check.json','sources/manifest.json','sources/notices.tar.gz',
                          'live-efi.json','sources/boot-payloads.json','sealed.sha256','live.sha256','SHA256SUMS'):
                    target=media/p
                    target.parent.mkdir(exist_ok=True)
                    assert z.getinfo(p).file_size<24*1024**2
                    with target.open('xb') as stream:
                        stream.write(z.read(p))
    # A one-use, recipient-specific encrypted CMS prefix only. Never evaluate the input as code.
    for _ in range(90):
        res=subprocess.run(['gh','api',repo+'contents/receiver.cms.json?ref=codex/qa-2703-cipher-'+job,
                            '-H','Accept: application/vnd.github.raw+json'],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=15)
        if res.returncode==0:
            assert 1024<len(res.stdout)<180000
            with (root/'ciphertext.json').open('xb') as f:
                f.write(res.stdout)
            return
        time.sleep(10)
    raise TimeoutError('No authorized recipient for this run')

if sys.argv[1:]==['fetch']:
    fetch()
elif sys.argv[1:]==['receive']:
    assert not os.environ.get('GH_TOKEN') and not os.environ.get('GITHUB_TOKEN')
    try:
        receive()
    finally:
        (tmp/'receiver.key').unlink(missing_ok=True)
else:
    raise SystemExit(2)
