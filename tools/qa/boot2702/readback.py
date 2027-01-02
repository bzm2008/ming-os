"""Offline boot-artifact inspection. Never mount media, extract files, or execute guest code."""
import hashlib
import io
import json
import re
import stat
import tempfile

MAGIC = (b'070701',b'070702')
ZSTD = b'\x28\xb5\x2f\xfd'


def require(ok, why):
    if not ok:
        raise ValueError(why)


def unpack(data):
    """Concatenated early newc and zstd archives, streamed into bounded scratch space."""
    import zstandard as zstd
    def readn(stream,n):
        result=stream.read(n)
        require(len(result)==n,'truncated archive')
        return result
    entries={}
    hardlinks={}
    keep={'init','usr/bin/sh','usr/bin/dash','usr/bin/bash','usr/bin/busybox','bin/sh','bin/dash','bin/busybox'}
    stats=dict(early_archives=0,main_archives=0,frames=0,compressed_bytes=len(data),uncompressed_main=0)
    def scan(stream,area):
        while True:
            prefix=stream.read(6)
            if not prefix:
                return
            if prefix.startswith(b'\0'):
                while not prefix.strip(b'\0'):
                    prefix=stream.read(4096)
                    if not prefix:return
                stream.seek(-len(prefix.lstrip(b'\0')),1)
                continue
            if area=='early' and prefix.startswith(ZSTD):
                stream.seek(-6,1)
                return
            require(prefix in MAGIC,'unexplained archive bytes')
            stats[area+'_archives']+=1
            archive=stats[area+'_archives']
            for _ in range(200000):
                fields=readn(stream,104)
                require(re.fullmatch(b'[0-9a-fA-F]{104}',fields),'invalid newc header')
                ino,mode,uid,gid,links,mtime,size,maj,minor,rmaj,rminor,namesize,crc=[
                    int(fields[pos:pos+8],16) for pos in range(0,104,8)]
                require(0<namesize<=4096 and size<=192*1024**2,'unbounded archive member')
                name=readn(stream,namesize)
                require(name.endswith(b'\0') and b'\0' not in name[:-1],'invalid name')
                name=name[:-1].decode('utf-8','surrogateescape')
                if name.startswith('./'):
                    name=name[2:]
                name=name.lstrip('/')
                readn(stream,(-stream.tell())%4)
                if name=='TRAILER!!!':
                    require(size==0,'invalid trailer')
                    break
                require('..' not in name.split('/'),'unsafe name')
                block=readn(stream,size)
                if prefix==b'070702':
                    require((sum(block)&0xffffffff)==crc,'cpio checksum mismatch')
                readn(stream,(-stream.tell())%4)
                key=(area,archive,maj,minor,ino)
                store = name in keep or 'ld-linux' in name or 'ld-2.' in name or stat.S_ISLNK(mode)
                if stat.S_ISREG(mode) and links>1 and block:
                    hardlinks[key]=block
                entries[name]=(mode,uid,size,key,block if store else None)
                prefix=readn(stream,6)
                require(prefix in MAGIC,'malformed newc entry')
            else:
                raise ValueError("archive entry budget")
    source=io.BytesIO(data)
    scan(source,'early')
    require(data[source.tell():].startswith(ZSTD),'missing zstd payload')
    with tempfile.TemporaryFile() as spool:
        pending=b''
        while source.tell()<len(data) or pending:
            obj=zstd.ZstdDecompressor(max_window_size=256*1024**2).decompressobj()
            while not obj.eof:
                piece=pending or source.read(65536)
                require(piece,'incomplete compressed frame')
                pending=b''
                output=obj.decompress(piece)
                stats['uncompressed_main']+=len(output)
                require(stats['uncompressed_main']<=1024**3,'unexpected initrd expansion')
                spool.write(output)
            pending=obj.unused_data
            stats['frames']+=1
        spool.seek(0)
        scan(spool,'main')
        require(spool.tell()==stats['uncompressed_main'],'not fully consumed')
    require(stats['main_archives']>0,'missing main archive')
    stats['members']=len(entries)
    def resolve(path,need_body=True):
        parts=path.lstrip('/').split('/')
        chain=[]
        done=[]
        while parts:
            part=parts.pop(0)
            if part in ('','.'):continue
            if part=='..':
                require(done,'link leaves archive')
                done.pop()
                continue
            done.append(part)
            name='/'.join(done)
            if name not in entries:
                require(parts,'no '+name)
                continue
            mode,uid,size,key,block=entries[name]
            if stat.S_ISLNK(mode):
                require(uid==0 and len(chain)<24,'unsafe link')
                target=block.decode('utf8')
                chain.append([name,target])
                if target.startswith('/'):done=[]
                else:done.pop()
                parts=target.split('/')+parts
            elif parts:
                require(stat.S_ISDIR(mode),'non-directory path component')
        require(stat.S_ISREG(mode) and uid==0 and mode&0o111,'not an executable')
        block=block or hardlinks.get(key)
        require(block or (not need_body and size>0),'empty program')
        return dict(path=path,resolved='/'+name,links=chain,mode=oct(stat.S_IMODE(mode)),
                    bytes=len(block) if block else size,sha256=hashlib.sha256(block).hexdigest() if block else None),block
    stats['init'],init=resolve('/init')
    first=init.partition(b'\n')[0]
    require(first==b'#!/bin/sh','unrecognized init interpreter')
    stats['shebang']=first.decode()
    stats['shell'],shell=resolve('/bin/sh')
    from elftools.elf.elffile import ELFFile
    app=ELFFile(io.BytesIO(shell))
    require(app.elfclass==64 and app['e_machine']=='EM_X86_64','wrong shell architecture')
    interps=[s.get_interp_name() for s in app.iter_segments() if s['p_type']=='PT_INTERP']
    require(len(interps)<=1,'invalid interpreter count')
    stats['dynamic']=bool(interps)
    if interps:
        stats['loader'],raw=resolve(interps[0])
        linker=ELFFile(io.BytesIO(raw))
        require(linker.elfclass==64 and linker['e_machine']=='EM_X86_64','wrong loader')
    stats['needed']=[]
    for seg in app.iter_segments():
        if seg['p_type']=='PT_DYNAMIC':
            for entry in seg.iter_tags('DT_NEEDED'):
                name=entry.needed
                candidates=[p for p in entries if p.split('/')[-1]==name and entries[p][2]>0 and
                    p.startswith(('lib/','usr/lib/','lib64/','usr/lib64/'))]
                require(candidates,'missing dependency '+name)
                stats['needed'].append(dict(soname=name,available=candidates))
    return stats


def verify(loader, build, hashes):
    def bound(name):
        data=loader('/live/'+name)
        require(hashlib.sha256(data).hexdigest()==hashes[name],'mismatched '+name)
        return data
    cfg=loader('/boot/grub/grub.cfg').decode('utf-8')
    sections=re.split(r'(?m)^\s*menuentry\s+',cfg)[1:]
    require(len(sections)>=3,'missing Live boot modes')
    for part in sections:
        linux=re.findall(r'(?m)^\s*linux(?:efi)?\s+(\S+)(.*)$',part)
        init=re.findall(r'(?m)^\s*initrd(?:efi)?\s+([^\n]+)$',part)
        require(len(linux)==1 and linux[0][0]=='/live/vmlinuz' and 'boot=live' in linux[0][1].split()
                and not any(x.startswith(('init=','rdinit=')) for x in linux[0][1].split())
                and [i.strip() for i in init]==['/live/initrd.img'],'boot entry mismatch')
    require(bound('vmlinuz')[0x202:0x206]==b'HdrS','kernel file mismatch')
    data=bound('initrd.img')
    return dict(verified=True,scope='Live ISO boot files only',vmware_tested=False,installed_initrd_tested=False,
                build_id=build['build_id'],iso_sha256=build['iso_sha256'],initrd_sha256=hashes['initrd.img'],
                kernel_sha256=hashes['vmlinuz'],grub_sha256=hashlib.sha256(cfg.encode()).hexdigest(),
                entries=len(sections),initramfs=unpack(data))


def disc(stream, root):
    import pycdlib
    media=pycdlib.PyCdlib()
    media.open_fp(stream)
    try:
        def get(path):
            out=io.BytesIO()
            media.get_file_from_iso_fp(out,rr_path=path)
            return out.getvalue()
        return verify(get,json.loads((root/'build.json').read_bytes()),
                      {p:h for h,p in (line.split() for line in (root/'live.sha256').read_text().splitlines())})
    finally:
        media.close()


def hosted():
    import os
    import sys
    import subprocess
    from pathlib import Path
    require(__debug__ and sys.flags.isolated and sys.platform == 'linux' and os.getuid() != 0
            and os.getenv('GITHUB_REF') in ('refs/heads/codex/ming-os-27-0-2','refs/heads/codex/ming-os-27-0-3')
            and os.getenv('GITHUB_REPOSITORY') == 'bzm2008/ming-os'
            and os.getenv('RUNNER_ENVIRONMENT') == 'github-hosted', 'hosted readback only')
    root=Path('/home/runner/work/_temp/media')
    expected='27.0.3' if os.getenv('GITHUB_REF').endswith('27-0-3') else '27.0.2'
    path=root/f'ming-os-{expected}-amd64.iso'
    require(path.is_file() and path.resolve(strict=True)==path,'invalid ISO input')
    build=json.loads((root/'build.json').read_bytes())
    with path.open('rb') as f:
        require(build['source_commit']==os.environ['GITHUB_SHA'] and build['version']==expected and
                path.stat().st_size==build['iso_size'] and build['iso_sha256']==os.environ['SEALED_MEDIA_HASH']
                ==hashlib.file_digest(f,'sha256').hexdigest(),'unbound ISO input')
    with tempfile.TemporaryDirectory() as raw:
        def extract(name):
            require(name in ('/live/initrd.img','/live/vmlinuz','/boot/grub/grub.cfg'),'outside boot payload')
            out=Path(raw)/Path(name).name
            subprocess.run(['xorriso','-no_rc','-osirrox','on','-indev',str(path),'-extract',name,str(out)],
                           check=True,timeout=80,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL)
            require(out.resolve(strict=True)==out and out.is_file() and out.stat().st_size<256*1024**2,'wrong payload')
            return out.read_bytes()
        result=verify(extract,build,{p:h for h,p in
            (line.split() for line in (root/'live.sha256').read_text().splitlines())})
    print(json.dumps(result,indent=2))


if __name__=='__main__':
    hosted()
