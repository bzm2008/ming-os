"""Read an isolated X11 desktop's CPU flags, graphics and decoded frames."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import traceback
import time

HOME=Path('/home/mingtester')
OUT=HOME/'.cache/compat-seen.json'
DMI=Path('/sys/class/dmi/id')
# The title is generated only by decoded frames on a local, synthetic clip.
PAGE='''<!doctype html><html lang="zh"><meta charset="utf-8"><title>准备 720p</title>
<style>body{background:#182c2c;color:white;font:20px sans-serif;text-align:center}
video{max-width:92vw;max-height:72vh}</style>
<p>Ming OS · 本地 720p 视频测试</p><video src="sample.mp4" autoplay loop muted playsinline></video>
<script>
const v=document.querySelector('video');
let shown=0, last=0;
function tick(t,m){
  if(v.videoWidth===1280 && v.videoHeight===720 && m.mediaTime!==last) {
    last=m.mediaTime;shown++;
    if(shown%10===0)document.title='MING720P-'+shown+'-OK';
  }
  v.requestVideoFrameCallback(tick);
}
v.requestVideoFrameCallback(tick);
</script></html>'''


def private_desktop():
    return (sys.flags.isolated and sys.platform=='linux' and os.getuid()==os.geteuid()==1000
            and Path.home()==HOME and HOME.resolve()==HOME and HOME.stat().st_uid==1000
            and (HOME/'.cache').resolve()==HOME/'.cache'
            and (DMI/'product_name').read_text().strip()=='MingQACpu'
            and (DMI/'sys_vendor').read_text().strip()=='QEMU'
            and os.environ.get('XDG_CURRENT_DESKTOP')=='Ming'
            and Path('/etc/ming-ota-slot').read_text().strip()=='A'
            and 'boot=live' not in Path('/proc/cmdline').read_text().split()
            and json.loads(Path('/etc/ming-os-build.json').read_bytes())['release_eligible'] is False
            and not OUT.exists())


def output(*args,timeout=10):
    return subprocess.check_output(args,timeout=timeout,universal_newlines=True,errors='replace',stderr=subprocess.DEVNULL,env={**os.environ,'LC_ALL':'C.UTF-8'})


def sample(result):
    result['phase']='cpu'
    lines=Path('/proc/cpuinfo').read_text().splitlines()
    flags=[set(line.split(':')[1].split()) for line in lines if line.startswith('flags')]
    result['cores']=len(flags)
    for item in ('sse2','ssse3','sse4_1','sse4_2','avx','avx2'):
        result[item]=all(item in row for row in flags)
    result['phase']='network'
    # A restricted slirp network can issue a DHCP lease without a usable gateway.
    result['netdev']=len(list(Path('/sys/class/net').iterdir()))-1
    for _ in range(25):
        addresses=output('ip','-4','address')
        result['default_route']='default via 10.0.2.2' in output('ip','-4','route')
        if re.search(r'inet 10\.0\.2\.[0-9]+/24 ',addresses) and '10.0.2.0/24' in output('ip','-4','route'):
            result['private_dhcp']=True
            break
        time.sleep(.5)
    result['phase']='graphics'
    result['cairo']=os.environ.get('GSK_RENDERER')=='cairo'
    result['render_node']=any(Path('/dev/dri').glob('renderD*'))
    result['drm']=any(Path('/sys/class/drm').glob('card[0-9]'))
    result['compat']=('ming.graphics=compat' in Path('/proc/cmdline').read_text().split())
    try:
        glx=output('glxinfo','-B',timeout=8).casefold()
        result['mesa_software']='llvmpipe' in glx or 'softpipe' in glx
    except (OSError,subprocess.SubprocessError):
        result['mesa_software']=False
    result['phase']='synthetic_media'
    with tempfile.TemporaryDirectory(prefix='compat-',dir='/tmp') as tmp:
        page=Path(tmp,'demo.html')
        page.write_text(PAGE)
        # No external video, sound or browsing history.
        output('ffmpeg','-nostdin','-v','error','-f','lavfi','-i','testsrc2=size=1280x720:rate=25',
               '-frames:v','100','-c:v','libx264','-preset','ultrafast','-threads','2',
               '-pix_fmt','yuv420p','-movflags','faststart',str(page.with_name('sample.mp4')),timeout=45)
        profile=Path(tmp,'browser')
        profile.mkdir(mode=0o700)
        result['phase']='firefox'
        child=subprocess.Popen(['firefox-esr','--no-remote','--new-instance','--profile',str(profile),page.as_uri()],
                               stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            started=time.monotonic()
            seen=0
            while time.monotonic()-started<65 and child.poll() is None:
                # The first window need not exist immediately. Ask X11 only
                # about our own synthetic title, without listing the desktop.
                probe=subprocess.run(['xdotool','search','--onlyvisible','--name','MING720P-[0-9]+-OK',
                                      'getwindowname','%@'],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=6)
                found=re.search(rb'MING720P-(\d+)-OK',probe.stdout)
                if found:
                    seen=max(seen,int(found.group(1)))
                if seen>=60:
                    break
                time.sleep(.25)
            result['frames_lower_bound']=seen
            result['browser_signal']=min(128,abs(child.poll() or 0))
            result['elapsed_ms']=int(1000*(time.monotonic()-started))
            result['phase']='done'
            # Allow the host to capture the actual decoded image.
            write(result)
            time.sleep(6)
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=5)


def write(info):
    with OUT.open('x') as out:
        json.dump(info,out)


if __name__=='__main__' and private_desktop():
    result={'phase':'session'}
    try:
        time.sleep(8)
        sample(result)
    except Exception as exc:
        own=[frame.lineno for frame in traceback.extract_tb(exc.__traceback__) if frame.filename==__file__]
        result['fault_line']=own[-1] if own else -1
        result['fault_code']=int(getattr(exc,'returncode',None) or getattr(exc,'errno',None) or 0)
        if not OUT.exists():
            write(result)
