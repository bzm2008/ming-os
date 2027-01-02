"""Reconstitute the already archived source bytes, filling missing assets of one draft only.
No code or build input from a release archive is run. No credentials are persisted.
"""
import os,sys,subprocess,hashlib,tarfile,tempfile,json,zipfile,time,shutil,re,struct
from pathlib import Path
assert __debug__ and sys.flags.isolated
os.umask(0o077)
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import recipe as r
assert os.environ['GITHUB_REPOSITORY']=='bzm2008/ming-os'
assert os.environ['GITHUB_REF']=='refs/heads/codex/qa-2703-source-parts'
assert os.environ['GITHUB_EVENT_NAME']=='push' and os.environ['RUNNER_ENVIRONMENT']=='github-hosted'
REPO='bzm2008/ming-os'
DRAFT=507671357
TAG='ming-os-27.0.3-sources-add7674b002f'
ROOT=Path(os.environ['RUNNER_TEMP'])/'exact-sources'
def digest(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def verify(path,item):
    assert path.resolve()==path and path.is_file() and path.stat().st_size==item['size']
    assert digest(path)==item['checksum']
def manifest(name,pin):
    raw=(HERE/name).read_bytes()
    assert r.sha(raw)==pin
    return json.loads(raw)
prev=manifest('release02.json','5e5c9d4f6ce2139b2ffc6a675ce94fe4f0d6e93e642338ffe6302f8f06599d2b')['source_archive']
exact=manifest('release03.json','a55c8d086b9c421c807f96d19e86abbeeb60491159e6061c029a5e443220daae')
src=exact['source_archive']
assert len(src['parts'])==51 and src['size']==5854300160 and src['checksum']=='a712fc3a9d77ec184bca23a1734f78ee3ab1ade5828d063c59237f8b959c1956'
assert prev['size']==5847347200 and prev['checksum']=='6c9b8a80d596e25da58531b609831eb18e8a04ff75f6dccf8a691532a7b247d1'
def fetch(url,dest,desc):
    assert url.startswith(('https://github.com/bzm2008/ming-os/releases/download/ming-os-27.0.2-sources-9bf7a20f919e/',
        'https://deb.debian.org/debian/pool/','https://security.debian.org/debian-security/pool/'))
    subprocess.run(['curl','-q','-fsSL','--proto','=https','--proto-redir','=https','--max-redirs','3','--connect-timeout','15',
        '--retry','3','--max-time','330','--max-filesize',str(desc['size']),'-o',dest,'--url',url],check=True,
        env={'PATH':'/usr/bin:/bin','HOME':str(ROOT)},stderr=subprocess.DEVNULL,timeout=680)
    verify(dest,desc)
def gh(endpoint,out=None,array=False):
    if array:
        assert endpoint=='releases/507671357/assets?per_page=100' and out is None
    else:
        assert re.fullmatch(r'(releases/(507671357|assets/\d+)|actions/artifacts/18464673777/zip)',endpoint)
    args=['gh','api','repos/'+REPO+'/'+endpoint]
    if 'assets/' in endpoint:args+=['-H','Accept: application/octet-stream']
    for n in range(3):
        with (out or ROOT/'status.json').open('wb') as f:
            q=subprocess.run(args,stdout=f,stderr=subprocess.DEVNULL,timeout=260)
        if q.returncode==0:break
        time.sleep(3)
    assert q.returncode==0
    if out is None:return json.loads((ROOT/'status.json').read_bytes())
expected={x['filename']:(x['size'],'sha256:'+x['checksum']) for x in src['parts']+[exact['notices_archive']]}
sums=''.join(f"{v['checksum']}  {v['filename']}\n" for v in src['parts']+[exact['notices_archive']]).encode()
full=(src['checksum']+'  '+src['filename']+'\n').encode()
for name,body in (('SHA256SUMS',sums),('full.sha256',full)):
    expected[name]=(len(body),'sha256:'+r.sha(body))
def assets():
    doc=gh('releases/507671357')
    assert doc['draft'] and not doc['published_at'] and doc['tag_name']==TAG and doc['target_commitish']==r.COMMIT
    assert doc['id']==DRAFT and not doc['prerelease']
    result={}
    for a in gh('releases/507671357/assets?per_page=100',array=True):
        name=a['name']
        assert a['state']=='uploaded' and name not in result and expected[name]==(a['size'],a['digest'])
        result[name]=a['id']
    return result
def build():
    ROOT.mkdir(mode=0o700)
    assert shutil.disk_usage(ROOT).free>27*1024**3
    gh('actions/artifacts/18464673777/zip',ROOT/'inventory.zip')
    assert digest(ROOT/'inventory.zip')=='5125eb6e73f21f2f9842e9b982faef57af9e320b2a37879826bb79301d4f678b'
    with zipfile.ZipFile(ROOT/'inventory.zip') as inv:
        blobs={name:inv.read('sources/'+name) for name in r.NAMES}
        info=json.loads(inv.read('build.json'))
    assert info['source_commit']==r.COMMIT and info['iso_sha256']=='6f6c41c34c113c6f84054d493f1ced9231c40770b8e175dc795c92d44c5b9f3a'
    assert info['iso_size']==1900591104 and info['version']=='27.0.3'
    items,counts,_=r.sources(blobs,r.COMMIT)
    old=ROOT/'old.tar'
    with old.open('xb') as stream:
        for x in prev['parts']:
            fetch(x['download_url'],ROOT/'part',x)
            with (ROOT/'part').open('rb') as f:shutil.copyfileobj(f,stream,1024**2)
    verify(old,prev)
    print('Original 27.0.2 corresponding source verified',flush=True)
    original=ROOT/'old.zip'
    with tarfile.open(old,'r:') as tar:
        member=tar.getmember('Ming-OS-27.0.2-debian-sources.zip')
        assert member.isreg() and member.size==r.OLD['size']
        with tar.extractfile(member) as f,original.open('xb') as out:shutil.copyfileobj(f,out,1024**2)
    assert digest(original)==r.OLD['sha256']
    old.unlink()
    result=ROOT/'debian.zip'
    with zipfile.ZipFile(original) as z:
        rows=r.open_previous(original,z)
        totals,reuse,needed,discarded=r.delta(rows,items,counts)
        assert totals['object_count']==2784 and len(needed)==27 and not discarded and totals['new_bytes']==6859921
        (ROOT/'objects').mkdir(mode=0o700)
        for name in needed:
            x=items[name]
            fetch(x['url'],ROOT/'objects'/x['sha256'],dict(size=x['size'],checksum=x['sha256']))
        r.create(result,items,reuse,z,ROOT,blobs,info,{'run':r.RUN})
    # Python versions differ in their serialization of small ZIP_STORED members
    # opened with force_zip64. Check the bytes after reproducing the NAS wire format.
    assert zipfile.is_zipfile(result)
    print('Native writer',sys.version_info[:3],result.stat().st_size,digest(result),flush=True)
    original.unlink()
    print('2784 source object digests checked',flush=True)
    for attempt in range(90):
        current=assets()
        if all(src['parts'][i]['filename'] in current for i in (0,-1)):break
        if attempt==0:print('Waiting for pinned first and last draft parts',flush=True)
        time.sleep(20)
    # Restore the exact source TAR prefix/suffix and *only* the Debian ZIP member in between.
    a=ROOT/'full.tar'
    with a.open('xb') as out:
        out.truncate(src['size'])
        for i in [0,-1]:
            item=src['parts'][i]
            gh('releases/assets/'+str(current[item['filename']]),ROOT/'part')
            verify(ROOT/'part',item)
            out.seek(0 if i==0 else src['size']-item['size'])
            with (ROOT/'part').open('rb') as f:shutil.copyfileobj(f,out,1024**2)
    with tarfile.open(a,'r:') as tar:
        assert len(tar.getmembers())==8
        m=tar.getmember('Ming-OS-27.0.3-debian-sources.zip')
        assert m.isreg() and m.size==5690564591 and m.offset_data<500000000 and m.offset_data+m.size>5800000000
    # Read the pinned, original central directory from the final volume.
    # Rebuild each local header from its actual CRC/length, then compare the full
    # header map to the independent observation on the NAS before accepting bytes.
    assert m.offset_data+5690237624>5800000000
    headers=[]
    with a.open('r+b') as f,zipfile.ZipFile(result) as z:
        assert len(z.infolist())==2787 and set(z.namelist())==set(items)|set(r.NAMES)|{'README.txt'}
        f.seek(m.offset_data)
        for info_node in z.infolist():
            assert info_node.compress_type==0 and not info_node.flag_bits & 9
            name=info_node.filename
            raw=name.encode('ascii')
            length=info_node.file_size
            extra=struct.pack('<HHQQ',1,16,length,length) if name in items else b''
            fixed=struct.pack('<4sHHHHHIIIHH',b'PK\x03\x04',20,0,0,0,0x5e22,info_node.CRC,length,length,len(raw),len(extra))
            headers.append([name,fixed.hex(),extra.hex()])
            f.write(fixed+raw+extra)
            with z.open(info_node) as srcfile:
                checksum,n=r.stream(srcfile,f)
                assert n==length
                if name in items:assert checksum==items[name]['sha256']
        assert f.tell()==m.offset_data+5690237624
        assert r.sha((json.dumps(headers,separators=(',',':'))+'\n').encode())=='fc960a41125b58a27884accfff5d303ec661f07667f8d82ac6c6683c0e276022'
        f.seek(m.offset_data)
        whole=hashlib.sha256()
        pending=m.size
        while pending:
            buf=f.read(min(1024**2,pending))
            assert buf
            whole.update(buf);pending-=len(buf)
        assert whole.hexdigest()=='7d660a8e204ccb5e7e05c7230fc167eec152e822a3f04661eb02e5dee84b4bde'
    print('Exact NAS ZIP64 verified',flush=True)
    verify(a,src)
    print('Exact archive verified',digest(a),flush=True)
    with a.open('rb') as combined:
        for item in src['parts']:
            assert r.sha(combined.read(item['size']))==item['checksum']
        assert not combined.read(1)
    print('All 51 expected hashes verified before transfer', flush=True)
def upload():
    a=ROOT/'full.tar'
    verify(a,src)
    path=ROOT/'upload'
    path.mkdir(mode=0o700)
    completed=assets()
    with a.open('rb') as combined:
        for i,item in enumerate(src['parts'],1):
            assert item['filename']==src['filename']+'.%03d'%i
            f=path/item['filename']
            if f.name in completed:
                combined.seek(item['size'],1)
                continue
            assert 3<=i<=50 and item['size']==100000000
            with f.open('xb') as out:out.write(combined.read(item['size']))
            verify(f,item)
            for _ in range(3):
                completed=assets()
                if f.name in completed:break
                subprocess.run(['gh','release','upload',TAG,str(f),'--repo',REPO],capture_output=True,timeout=270)
                completed=assets()
                if f.name in completed:break
                time.sleep(5)
            assert f.name in completed
            print('Verified',i,'draft files',len(completed),flush=True)
            f.unlink()
    assert set(assets())==set(expected) and len(expected)==54
    print('54/54 exact objects. Draft remains unpublished.')
if sys.argv[1:]==['build']:build()
elif sys.argv[1:]==['upload']:upload()
else:raise SystemExit(2)
