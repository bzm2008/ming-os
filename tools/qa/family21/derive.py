"""Repack a separately identified, never-shippable graphics repair experiment.

Original tree, ISO, update endpoints, package keys, account logic and firmware
are read-only inputs. Only the fixed three graphics files and build identity
may differ inside the unpacked root. Never output the experimental ISO.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
FILE = 'ming-os-27.0.0-rc.2-amd64.iso'
ORIGINAL = '596f7840321e04a463871c62c1b099bab5bf4feff35291be9152a9e26f1cebe2'
BASE = 'a7f9e8b49d0be2a2066ae8d1f707f8657c6efc17'
FIX = 'ffbe60e5d54df24dc7f21963fa5216f31d04a537'
PATCH = 'dc86960f9171b1f3226f24d1e0340b6cdc13b321297edce71176b85067f8fa09'
RUNTIME = {
    'desktop/greeter/lightdm27/ming-lightdm-greeter': 'usr/libexec/ming-lightdm-greeter',
    'desktop/greeter/lightdm27/software_display.py': 'usr/lib/ming-os/lightdm27/software_display.py',
    'tools/iso27/ming-live-install': 'usr/local/sbin/ming-live-install',
}
TEST = 'desktop/greeter/lightdm27/tests/test_software_display.py'


def require(value):
    if not value:
        raise RuntimeError('experimental inputs did not match')


def digest(path):
    require(path.is_file() and not path.is_symlink())
    sha = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(2**20), b''):
            sha.update(chunk)
    return sha.hexdigest()


def pinned():
    spec = json.loads((HERE/'source.json').read_bytes())
    require(spec['parent'] == BASE and spec['patch_commit'] == FIX and
            spec['patch_sha256'] == digest(HERE/'pilot.diff') == PATCH)
    require(set(spec['files']) == set(RUNTIME) | {TEST})
    return spec


def test_overlay(target):
    require(os.geteuid()!=0 and not target.exists())
    target.mkdir(mode=0o700)
    spec = pinned()
    for source,ref in spec['files'].items():
        orig=REPO/source
        if ref['before'] is not None:
            require(digest(orig)==ref['before'])
            copy=target/source
            copy.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(orig,copy)
            copy.chmod(orig.stat().st_mode&0o777)
        else:
            require(not orig.exists())
    subprocess.run(['git','apply','--unidiff-zero',str(HERE/'pilot.diff')], cwd=target,check=True,timeout=14)
    require({p.relative_to(target).as_posix() for p in target.rglob('*') if p.is_file()}==set(spec['files']))
    for source,ref in spec['files'].items():
        require(digest(target/source)==ref['after'])
    subprocess.run([sys.executable,'-IB',str(target/TEST)],check=True,cwd=target,timeout=30)
    subprocess.run(['bash','-n',str(target/'tools/iso27/ming-live-install')],check=True,timeout=10)


def run(*args):
    subprocess.run(list(args),stdout=subprocess.DEVNULL,check=True,timeout=390)


def repack(work):
    require(os.geteuid()==0 and work.is_dir() and work==work.resolve() and not (work/'trial').exists())
    media=work/'original'
    iso=media/FILE
    source=json.loads((media/'build.json').read_bytes())
    require(source['source_commit']==BASE and source['iso_sha256']==ORIGINAL==digest(iso)
            and source['version']=='27.0.0-rc.2' and source['iso_size']==iso.stat().st_size==1859129344
            and source['profile']=='vm-test' and source['release_eligible'] is False)
    spec=pinned()
    trial=work/'trial'
    trial.mkdir(mode=0o755)
    with tempfile.TemporaryDirectory(prefix='repair-',dir=work) as stage:
        tmp=Path(stage)
        tree=tmp/'fs'
        squash=tmp/'input.squashfs'
        run('xorriso','-osirrox','on','-indev',iso,'-extract','/live/filesystem.squashfs',squash)
        run('unsquashfs','-no-progress','-d',tree,squash)
        identity=tree/'etc/ming-os-build.json'
        require(identity.resolve()==identity and identity.stat().st_nlink==1)
        metadata=json.loads(identity.read_bytes())
        require(all(source[k]==v for k,v in metadata.items()) and metadata['source_commit']==BASE
                and metadata['profile']=='vm-test' and not metadata['release_eligible'])
        installed={}
        for origin,rel in RUNTIME.items():
            inp=work/'overlay'/origin
            dest=tree/rel
            ref=spec['files'][origin]
            require(inp.resolve()==inp and dest.resolve()==dest and digest(inp)==ref['after'])
            if ref['before'] is not None:
                require(dest.stat().st_nlink==1 and dest.stat().st_uid==0 and digest(dest)==ref['before'])
            else:
                require(not dest.exists())
            run('install','-m','0644' if rel.endswith('.py') else '0755',inp,dest)
            require(dest.stat().st_uid==0 and digest(dest)==ref['after'])
            installed[rel]=ref['after']
        now=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        metadata.update(build_id='2700-rc2-'+FIX[:12]+'-'+now,source_commit=FIX)
        identity.write_text(json.dumps(metadata,indent=2)+'\n')
        disc=tmp/'disc'
        for folder in ('.disk','boot/grub','live'):
            (disc/folder).mkdir(parents=True)
        for name in ('live/vmlinuz','live/initrd.img','boot/grub/grub.cfg','.disk/info'):
            with (disc/name).open('xb') as out:
                subprocess.run(['bsdtar','-xOf',str(iso),name],stdout=out,check=True,timeout=40)
            require((disc/name).stat().st_size>0)
        (disc/'.disk/diagnostic-only').write_text('Standard VGA experiment only. Not a fallback release.\n')
        result=disc/'live/filesystem.squashfs'
        run('mksquashfs',tree,result,'-noappend','-no-progress','-comp','zstd','-Xcompression-level','3','-processors','2')
        for name,tag in installed.items():
            checked=subprocess.check_output(['unsquashfs','-cat',result,name],timeout=20)
            require(hashlib.sha256(checked).hexdigest()==tag)
        run('grub-mkrescue','-o',trial/FILE,disc,'--','-volid','MING_DIAG_F21')
        report=subprocess.check_output(['xorriso','-indev',trial/FILE,'-report_el_torito','plain'],timeout=25)
        require(b'BIOS' in report and b'UEFI' in report)
    metadata.update(iso_size=(trial/FILE).stat().st_size,iso_sha256=digest(trial/FILE))
    require(metadata['iso_sha256']!=ORIGINAL and digest(iso)==ORIGINAL)
    (trial/'build.json').write_text(json.dumps(metadata,indent=2)+'\n')
    (work/'derivation.json').write_text(json.dumps(dict(
        schema=1,input=source,output=metadata,render_fixes=installed,isolated_patch=spec,
        shipping=False,original_acceptance=False,qa_source=os.environ['GITHUB_SHA'],
        scope='Separate, ephemeral derivative for the standard VGA experiment. Never merge with RC2-04 results.'
    ),indent=2)+'\n')
    print('Diagnostic media ground truth',metadata['build_id'],metadata['iso_sha256'],flush=True)


if __name__=='__main__':
    require(__debug__ and os.environ.get('GITHUB_ACTIONS')=='true'
            and os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted'
            and os.environ.get('GITHUB_REPOSITORY')=='bzm2008/ming-os'
            and os.environ.get('GITHUB_REF')=='refs/heads/codex/ming-os-27-rc2')
    target=Path(os.environ['RUNNER_TEMP']).resolve(strict=True)
    if sys.argv[1:]==['overlay']:
        test_overlay(target/'overlay')
    elif sys.argv[1:]==['image']:
        repack(target)
    else:
        raise SystemExit(2)
