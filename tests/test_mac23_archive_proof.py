"""Synthetic comparator mechanics only; never treat fixture bytes as signed Debian modules."""
import importlib.util
from pathlib import Path
import lzma
import pytest

ROOT=Path(__file__).resolve().parents[1]
SPEC=importlib.util.spec_from_file_location('archive_proof', ROOT/'tools/qa/mac23/archive-proof.py')
qa=importlib.util.module_from_spec(SPEC); SPEC.loader.exec_module(qa)
K='6.12.122+deb13-amd64'


def cpio(name,blob):
    name=name.encode()+b'\0'
    fields=[1,0o100644,0,0,1,0,len(blob),0,0,0,0,len(name),0]
    part=b'070701'+b''.join(f'{x:08x}'.encode() for x in fields)+name
    return part+b'\0'*((-len(part))%4)+blob+b'\0'*((-len(blob))%4)


def early(vendors=('intel','amd')):
    names={v:k for k,v in qa.MICRO.items()}
    return b''.join(cpio(names[v],v.encode()) for v in vendors)+cpio('TRAILER!!!',b'') + b'\0'*8+b'\x28\xb5\x2f\xfdrest'


def put(root,relative,blob,mode=0o644):
    p=root/relative;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(blob);p.chmod(mode);return p


def fixture(tmp):
    root,main,pkg=(tmp/name for name in ('root','main','pkg'))
    for p in (root,main,pkg):p.mkdir()
    live=put(tmp,'vmlinuz',b'fixture kernel not signed')
    initrd=put(tmp,'initrd',early())
    put(root,'boot/initrd.img-'+K,initrd.read_bytes())
    for p in (root,pkg):put(p,'boot/vmlinuz-'+K,live.read_bytes())
    ref=ROOT/'tools/iso27'
    put(root,'etc/initramfs-tools/scripts/init-top/ming-apple-spi',(ref/'mac-spi-init-top').read_bytes(),0o755)
    put(main,qa.BOOT,(ref/'mac-spi-init-top').read_bytes(),0o755)
    put(root,'etc/initramfs-tools/hooks/ming-apple-spi',(ref/'mac-spi-hook').read_bytes(),0o755)
    for mod in (*qa.NAMES,qa.I915):
        # Signature trailer framing only; this intentionally is not a valid ELF or signature.
        blob=b'\x7fELF'+mod.encode()+b'not-a-verified-signature'+b'\0'*8+(24).to_bytes(4,'big')+qa.MODULE_MAGIC
        for p in (root,pkg):put(p,'usr/lib/modules/'+K+'/'+mod+'.xz',lzma.compress(blob))
        put(main,'usr/lib/modules/'+K+'/'+mod,blob)
    for p in (root,main,pkg):put(p,'usr/lib/'+qa.DMC,b'fixture KBL data')
    return root,main,pkg,K,live,initrd,['intel','amd']


def test_early_order_real_cpio_parser(tmp_path):
    p=put(tmp_path,'early',early());out=qa.early_microcode(p)
    assert set(out['microcode'])=={'intel','amd'}
    assert p.read_bytes()[out['zstd_offset']:][:4]==b'\x28\xb5\x2f\xfd'
    assert out['microcode']['intel']['sha256']==qa.sha(b'intel')


@pytest.mark.parametrize('data',[early(('intel','intel')),early()[:-9],b'garbage',cpio('TRAILER!!!',b'no')+b'\x28\xb5\x2f\xfdrest'])
def test_bad_early(data,tmp_path):
    p=put(tmp_path,'early',data)
    with pytest.raises(ValueError):qa.early_microcode(p)


def test_matching_normalized_payload_and_explicit_unverified_crypto(tmp_path):
    args=fixture(tmp_path);out=qa.compare(*args)
    assert out['i915_early'] and out['kbl_dmc_early'] and len(out['modules'])==3
    assert out['independent_package_provenance_required'] and not out['cryptographic_module_signature_verified']


@pytest.mark.parametrize('case',['script','module','dmc','kernel','vendor','root-initrd','main-microcode','permissions','unsigned'])
def test_exact_bytes_and_early_gate_reject(case,tmp_path):
    args=fixture(tmp_path);root,main,pkg,k,live,initrd,expected=args
    if case=='script':put(main,qa.BOOT,b'wrong',0o755)
    elif case=='module':
        p=main/'usr/lib/modules'/k/qa.NAMES[0];p.write_bytes(p.read_bytes().replace(b'not-a-verified-signature',b'bad-signature-bytedata'))
    elif case=='dmc':put(main,'usr/lib/'+qa.DMC,b'changed')
    elif case=='kernel':live.write_bytes(b'wrong kernel')
    elif case=='vendor':
        initrd.write_bytes(early(('intel',)));(root/('boot/initrd.img-'+K)).write_bytes(initrd.read_bytes())
    elif case=='root-initrd':(root/('boot/initrd.img-'+K)).write_bytes(b'changed')
    elif case=='main-microcode':put(main,'kernel/x86/microcode/GenuineIntel.bin',b'late')
    elif case=='permissions':(main/qa.BOOT).chmod(0o777)
    elif case=='unsigned':put(main,'usr/lib/modules/'+K+'/'+qa.NAMES[1],b'\x7fELFunsigned')
    with pytest.raises(ValueError):qa.compare(*args)
