"""Playback visibility versus decoder progress. Only offline generated testsrc2."""
import hashlib
import json
from pathlib import Path
import subprocess

from PIL import Image, ImageChops

SOURCE='/usr/lib/ming-os/compat-bars.mp4'
CONTROL='/home/mingtester/.cache/compat-guest-generated.mp4'
SCENES=('compat-video','compat-motion-a','compat-motion-b')


def require(ok):
    if not ok:
        raise RuntimeError('invalid independent media observation')


def signature(im):
    # Measure the colored picture itself, not the desktop, the clock, the
    # title, the tab icon or a moving video control. Count primary and
    # secondary hue groups at a sparse grid of unmodified pixels.
    rgb=im.convert('RGB')
    hits=[0]*8
    for y in range(2,rgb.height,4):
        for x in range(2,rgb.width,4):
            c=rgb.getpixel((x,y))
            lo,hi=min(c),max(c)
            if hi-lo>=64:
                n=sum(1<<j for j in range(3) if c[j]*2>=lo+hi)
                hits[n]+=1
            else:
                hits[0]+=1
    n=sum(hits)
    return dict(samples=n,saturated=sum(hits[1:7]),hues=hits[1:7],
                colorful=n>160 and hits[0]*2<n and sum(k*100>=n for k in hits[1:7])>=5)


def difference(a,b):
    require(a.size==b.size and a.mode==b.mode=='RGB')
    diff=ImageChops.difference(a,b)
    r,g,b=diff.split()
    counts=ImageChops.lighter(ImageChops.lighter(r,g),b).histogram()
    return sum(counts[32:])


def sequence(images):
    require(len(images)==3)
    metrics=[signature(im) for im in images]
    changes=[difference(left,right) for left,right in zip(images,images[1:])]
    area=images[0].width*images[0].height
    return dict(frames=metrics,changed_pixels=changes,width=images[0].width,height=images[0].height,
                passed=all(x['colorful'] for x in metrics) and all(k*2000>=area for k in changes))


def screens(ROOT):
    images=[]
    stamps={}
    for name in SCENES:
        path=Path(ROOT)/(name+'.png')
        stamps[path.name]=hashlib.sha256(path.read_bytes()).hexdigest()
        with Image.open(path) as im:
            require(im.size==(1280,800) and im.format=='PNG')
            images.append(im.convert('RGB').crop((308,267,972,613)))
    return dict(sequence(images),sha256=stamps)


def file_sample(path):
    require(path.is_file() and not path.is_symlink() and 32<path.stat().st_size<8*1024**2)
    # Use the host's portable decoder, short fixed media input and no network.
    frames=[]
    for sec in ('0.32','1.52','2.68'):
        data=subprocess.check_output(['ffmpeg','-nostdin','-v','error','-cpuflags','0','-threads','1',
            '-protocol_whitelist','file,pipe','-f','mov','-ss',sec,'-i',str(path),'-an','-frames:v','1',
            '-vf','scale=160:90','-pix_fmt','rgb24','-f','rawvideo','pipe:1'],
            timeout=20,stderr=subprocess.DEVNULL)
        require(len(data)==160*90*3)
        frames.append(Image.frombytes('RGB',(160,90),data))
    return dict(sequence(frames),bytes=path.stat().st_size,sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def make_reference(vm,g):
    require(vm.compat_check in ('amd-piledriver','amd-fx') and vm.work.parent==Path('/tmp')
            and not g.exists(SOURCE) and not g.is_symlink(SOURCE) and not g.exists(CONTROL)
            and not g.is_symlink(CONTROL))
    clip=vm.work/'reference-testsrc2.mp4'
    require(not clip.exists())
    subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i','testsrc2=size=1280x720:rate=25',
        '-frames:v','100','-an','-c:v','libx264','-x264-params','asm=0','-preset','ultrafast','-threads','2',
        '-pix_fmt','yuv420p','-movflags','faststart',str(clip)],check=True,timeout=45)
    observation=file_sample(clip)
    require(observation['passed'])
    g.upload(str(clip),SOURCE)
    g.chmod(0o444,SOURCE)
    require(g.filesize(SOURCE)==observation['bytes'] and g.checksum('sha256',SOURCE)==observation['sha256'])
    (vm.out/'compat-reference.json').write_text(json.dumps(observation,indent=2))


def observe(vm,g,row):
    proof=json.loads((vm.out/'compat-reference.json').read_text())
    require(g.checksum('sha256',SOURCE)==proof['sha256'] and proof['passed'])
    result=dict(reference=proof,guest_control=None,screen=None)
    if g.is_file(CONTROL) and not g.is_symlink(CONTROL) and 32<g.filesize(CONTROL)<8*1024**2:
        clip=vm.work/'control-returned.mp4'
        require(not clip.exists())
        g.download(CONTROL,str(clip))
        try:
            result['guest_control']=file_sample(clip)
        except (OSError,RuntimeError,subprocess.SubprocessError):
            result['guest_control']=dict(passed=False,diagnostic='unreadable offline encoder control')
    if all((vm.out/(n+'.png')).is_file() for n in SCENES):
        result['screen']=screens(vm.out)
    result['passed']=bool(result['screen'] and result['screen']['passed'] and row.get('independent_clip')
                          and row.get('reference_color_portable') and row.get('frames_lower_bound',0)>=60)
    (vm.out/'compat-color.json').write_text(json.dumps(result,indent=2))
    return result['passed']
