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
READY=HOME/'.cache/compat-video-ready'
PLAYING_MARKER=HOME/'.cache/compat-video-playing'
SAMPLE_MARKERS=tuple(HOME/f'.cache/compat-video-sample-{i}' for i in range(3))
SAMPLE_RECEIPT=HOME/'.cache/compat-video-samples.json'
SAMPLE_MS=(320,1520,2680)
DMI=Path('/sys/class/dmi/id')
CPU_FLAGS = ('sse2', 'pni', 'cx16', 'lahf_lm', 'nx', 'ssse3', 'sse4a', 'sse4_1',
             'sse4_2', 'avx', 'avx2', 'fma', 'fma4', 'f16c', 'xop', 'tbm',
             'popcnt', 'bmi1', 'bmi2', 'aes', 'xsave', 'xsaveopt')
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


# First exercise at least 60 actual playback callbacks. Then seek the paused
# test clip to three predeclared times. Await the matching presented video
# frame, settle the compositor, and freeze until the host acknowledges it.
# No image-dependent frame choice or timing guess is involved.
SAMPLE_PAGE=PAGE.split('<script>')[0].replace('src="sample.mp4"','src="known.mp4"')+"""<script>
const v=document.querySelector('video');
const times=[320,1520,2680];
let shown=0, last=-1, index=-1, held=false, clockProgress=0, wraps=0;
let firstStamp=null, firstPresented=0, lastPresented=0, warmup=null;
function metrics(){return [Math.round(performance.now()-firstStamp),Math.round(clockProgress*1000),
                           lastPresented-firstPresented,wraps].join('-');}
function title(suffix){document.title='MING720P-'+shown+'-'+suffix;}

function holdFrame(i){
  index=i; held=false;
  v.pause(); title('SEEK-'+i);
  let sought=false, presented=null, publishing=false;
  function publish(){
    if(!sought || presented===null || publishing)return;
    publishing=true;
    requestAnimationFrame(()=>requestAnimationFrame(()=>{
      held=true; title('WARM-'+warmup+'-SAMPLE-'+i+'-'+presented+'-READY');
    }));
  }
  function confirm(t,m){
    const ms=Math.round(m.mediaTime*1000);
    if(v.videoWidth!==1280 || v.videoHeight!==720 || Math.abs(ms-times[i])>80){
      v.requestVideoFrameCallback(confirm);return;
    }
    presented=ms; publish();
  }
  function seekTarget(){
    v.addEventListener('seeked',()=>{sought=true;publish();},{once:true});
    v.requestVideoFrameCallback(confirm);
    v.currentTime=times[i]/1000;
  }
  // Guarantee a real seek even if warmup happens to stop exactly at the
  // first fixed timestamp. This intermediate seek is never sampled.
  if(Math.abs(v.currentTime-times[i]/1000)<0.002){
    v.addEventListener('seeked',seekTarget,{once:true});
    v.currentTime=times[i]/1000+0.24;
  }else seekTarget();
}
function tick(t,m){
  if(index!==-1)return;
  if(v.videoWidth===1280 && v.videoHeight===720 && m.mediaTime!==last){
    if(firstStamp===null){firstStamp=performance.now();firstPresented=m.presentedFrames;}
    if(last>=0){
      if(m.mediaTime>last)clockProgress+=m.mediaTime-last;
      else{wraps++;clockProgress+=v.duration-last+m.mediaTime;}
    }
    last=m.mediaTime;lastPresented=m.presentedFrames;shown++;
    if(shown>=70)title('LIVE-'+metrics()+'-READY');
    else if(shown%10===0)title('OK');
  }
  if(index===-1)v.requestVideoFrameCallback(tick);
}
window.addEventListener('keydown',event=>{
  if(event.key.toLowerCase()!=='n' || event.repeat)return;
  if(index===-1 && shown>=70){
    event.preventDefault();warmup=metrics();holdFrame(0);return;
  }
  if(!held)return;
  event.preventDefault(); held=false;
  if(index+1<times.length)holdFrame(index+1);
  else title('SAMPLES-DONE');
});
v.requestVideoFrameCallback(tick);
</script></html>"""


def private_desktop():
    if sys.argv[1:] not in ([], ['--tcg'], ['--tcg', '--record']):
        return False
    if not (sys.flags.isolated and sys.platform=='linux' and os.getuid()==os.geteuid()==1000
            and Path.home()==HOME and HOME.resolve()==HOME and HOME.stat().st_uid==1000
            and (HOME/'.cache').resolve()==HOME/'.cache'
            and not OUT.exists() and not READY.exists()
            and all(not path.exists() and not path.is_symlink() for path in (PLAYING_MARKER,*SAMPLE_MARKERS,SAMPLE_RECEIPT))):
        return False
    build=json.loads(Path('/etc/ming-os-build.json').read_bytes())
    return ((DMI/'product_name').read_text().strip()=='MingQACpu'
            and (DMI/'sys_vendor').read_text().strip()=='QEMU'
            and os.environ.get('XDG_CURRENT_DESKTOP')=='Ming'
            and Path('/etc/ming-ota-slot').read_text().strip()=='A'
            and not {'boot=live','noxsave'}.intersection(Path('/proc/cmdline').read_text().split())
            and build['architecture']=='amd64'
            and ((build['version']=='27.0.0-rc.2' and build['release_eligible'] is False and build['profile']=='vm-test'
                  and '--record' not in sys.argv[1:]) or
                 (build['release_eligible'] is True and (build['version'], build['profile']) in
                  (('27.0.0-rc.3','beta-candidate'), ('27.0.0','release-candidate')))))


def output(*args,timeout=10):
    return subprocess.check_output(args,timeout=timeout,universal_newlines=True,errors='replace',stderr=subprocess.DEVNULL,env={**os.environ,'LC_ALL':'C.UTF-8'})


def cpu_observations(content):
    """Observe every online vCPU; inconsistent/missing records cannot pass."""
    cpus=[]
    for block in content.strip().split('\n\n'):
        row=dict((name.strip(), value.strip()) for name, value in
                 (line.split(':',1) for line in block.splitlines() if ':' in line))
        if 'processor' in row:
            cpus.append(row)
    if not cpus or any('flags' not in row or 'cpu family' not in row for row in cpus):
        raise ValueError('missing x86 CPU observations')
    flags=[set(row['flags'].split()) for row in cpus]
    families={int(row['cpu family']) for row in cpus}
    result={item:all(item in row for row in flags) for item in CPU_FLAGS}
    result.update(cores=len(cpus), long_mode=all('lm' in row for row in flags),
                  amd_vendor=all(row.get('vendor_id')=='AuthenticAMD' for row in cpus),
                  cpu_family=families.pop() if len(families)==1 else -1)
    return result


def virtio_gpu_bound(card):
    """Follow only this DRM card to an actual bound VirtIO GPU.

    Linux virtgpu registers DRM with the VirtIO device's parent, which
    on PCI exposes the transport driver. A PCI transport, a different
    VirtIO device or a loaded module alone is not a GPU observation.
    """
    try:
        parent=(card/'device').resolve(strict=True)
        if not (parent/'driver').is_symlink():
            return False
        driver=(parent/'driver').resolve(strict=True).name
        if driver=='virtio_gpu':
            candidates=[parent]
        elif driver in ('virtio-pci','virtio_pci'):
            candidates=parent.glob('virtio[0-9]*')
        else:
            return False
        for child in candidates:
            if not re.fullmatch(r'virtio[0-9]+',child.name):
                continue
            if child.is_symlink() or (child!=parent and child.resolve(strict=True).parent!=parent):
                continue
            link=child/'driver'
            if (link.is_symlink() and link.resolve(strict=True).name=='virtio_gpu'
                    and (child/'device').read_text().strip().lower()=='0x0010'):
                return True
    except (OSError,RuntimeError,UnicodeError):
        return False
    return False


def graphics_inventory(result):
    # Availability of kernel modules and installed firmware is useful evidence
    # for later hardware testing. It does not show that a Radeon device works.
    drm=Path('/lib/modules', os.uname().release, 'kernel/drivers/gpu/drm')
    for driver in ('radeon', 'amdgpu'):
        result[driver+'_module_available']=any(drm.glob('**/'+driver+'.ko*'))
        result[driver+'_firmware_present']=any(path.is_file() for path in
                                              Path('/lib/firmware',driver).glob('*'))
        result[driver+'_loaded']=Path('/sys/module',driver).is_dir()
    adapters=[card for card in Path('/sys/class/drm').glob('card[0-9]*')
              if re.fullmatch(r'card[0-9]+',card.name)]
    gpu=any(virtio_gpu_bound(card) for card in adapters)
    result['virtio_gpu_bound']=gpu
    result['virtual_graphics_driver']=gpu or any((card/'device/driver').is_symlink() and
            (card/'device/driver').resolve().name in ('bochs','bochs-drm','qxl','simple-framebuffer')
            for card in adapters)


def close_video_window(child, result):
    # Only the local synthetic page has this title in the isolated browser.
    # Require one visible window, belonging to the exact launched process.
    windows=output('xdotool','search','--all','--onlyvisible','--pid',str(child.pid),
                   '--name','^MING720P-[0-9]+-OK').splitlines()
    if len(windows)!=1 or not windows[0].isdigit():
        raise ValueError('missing synthetic browser window')
    window=hex(int(windows[0]))
    if 'WM_DELETE_WINDOW' not in output('xprop','-id',window,'WM_PROTOCOLS'):
        raise ValueError('no normal window close protocol')
    with READY.open('x'):
        pass
    # Keep playback visible long enough for the host to capture the frame.
    time.sleep(8)
    output('wmctrl','-ic',window)
    result['browser_exit_code']=child.wait(timeout=35)
    probe=subprocess.run(['xprop','-id',window,'WM_CLASS'],stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL,timeout=10)
    result['browser_window_closed']=probe.returncode!=0



def warmup_observation(values):
    callbacks,wall,progress,presented,wraps=map(int,values)
    if not (70<=callbacks<=100000 and wall>0 and progress>=(callbacks-1)*40-120
            and presented>=callbacks-1 and wraps>=0):
        raise ValueError('insufficient continuous video clock or frame progress')
    return dict(callbacks=callbacks,wall_elapsed_ms=wall,media_clock_advance_ms=progress,
                presented_frame_delta=presented,loops=wraps)


def owned_sample_window(child, timeout=15):
    # The first decoded title can arrive before the WM has published the
    # client's XID and PID together. Treat only a single no-match status as
    # pending. Never activate an ambiguous, foreign or replaced window.
    end = time.monotonic() + timeout
    previous = None
    while time.monotonic() < end and child.poll() is None:
        try:
            windows = output('xdotool', 'search', '--all', '--onlyvisible', '--pid', str(child.pid),
                             '--name', '^MING720P-', timeout=4).splitlines()
        except subprocess.CalledProcessError as error:
            if error.returncode != 1 or error.output:
                raise
            windows = []
        if windows:
            if len(windows) != 1 or re.fullmatch('[1-9][0-9]*', windows[0]) is None:
                raise ValueError('ambiguous synthetic video window')
            window = windows[0]
            if (output('xdotool', 'getwindowpid', window).strip() != str(child.pid)
                    or not re.match(r'^MING720P-[0-9]+-(OK|LIVE|SEEK|WARM)', output('xdotool', 'getwindowname', window))):
                raise ValueError('foreign playback window')
            if previous is not None and previous != window:
                raise ValueError('replaced playback window')
            if previous == window:
                if 'WM_DELETE_WINDOW' not in output('xprop', '-id', hex(int(window)), 'WM_PROTOCOLS'):
                    raise ValueError('missing normal browser close protocol')
                if output('xdotool', 'getactivewindow').strip() != window:
                    output('xdotool', 'windowactivate', '--sync', window, timeout=10)
                if (child.poll() is not None or time.monotonic() >= end
                        or output('xdotool', 'getactivewindow').strip() != window
                        or output('xdotool', 'getwindowpid', window).strip() != str(child.pid)):
                    raise ValueError('playback window lost identity')
                return window
            previous = window
        else:
            previous = None
        time.sleep(.25)
    raise RuntimeError('no stable synthetic video window')


def close_sampled_video_window(child,result):
    window = owned_sample_window(child)
    window_hex = hex(int(window))
    observations=[]
    continuous=None
    until=time.monotonic()+95
    while time.monotonic()<until and child.poll() is None:
        title=output('xdotool','getwindowname',window)
        match=re.search(r'^MING720P-(\d+)-LIVE-(\d+)-(\d+)-(\d+)-(\d+)-READY(?:\s|$)',title)
        if match:
            continuous=warmup_observation(match.groups())
            if output('xdotool','getactivewindow').strip()!=window:
                raise ValueError('playback window is not the active owned browser')
            with PLAYING_MARKER.open('x'):
                pass
            break
        time.sleep(.18)
    else:
        raise RuntimeError('missing continuous playback observation')
    warmup=None
    for index,requested in enumerate(SAMPLE_MS):
        until=time.monotonic()+95
        while time.monotonic()<until and child.poll() is None:
            title=output('xdotool','getwindowname',window)
            match=re.search(r'^MING720P-(\d+)-WARM-(\d+)-(\d+)-(\d+)-(\d+)-SAMPLE-(\d+)-(\d+)-READY(?:\s|$)',title)
            if match:
                callback_metrics=warmup_observation(match.groups()[:5])
                current,media_ms=map(int,match.groups()[5:])
                if warmup is None:
                    warmup=callback_metrics
                if warmup!=callback_metrics:
                    raise ValueError('playback changed during held sample sequence')
                callbacks=warmup['callbacks']
                if current==index:
                    if callbacks<60 or abs(media_ms-requested)>80:
                        raise ValueError('wrong presented video time')
                    if output('xdotool','getactivewindow').strip()!=window:
                        raise ValueError('sample window is not the active owned browser')
                    observations.append(dict(index=index,requested_ms=requested,media_ms=media_ms,
                                             playback_callbacks=callbacks))
                    with SAMPLE_MARKERS[index].open('x'):
                        pass
                    break
            time.sleep(.18)
        else:
            raise RuntimeError('timed out awaiting predeclared presented video sample')
    # The last sample remains paused until the host explicitly acknowledges it.
    until=time.monotonic()+95
    while time.monotonic()<until and child.poll() is None:
        if re.search(r'^MING720P-\d+-SAMPLES-DONE(?:\s|$)',output('xdotool','getwindowname',window)):
            break
        time.sleep(.18)
    else:
        raise RuntimeError('missing host acknowledgement of final video sample')
    if any(warmup[key]<continuous[key] for key in continuous):
        raise ValueError('continuous playback counters regressed')
    result['frames_lower_bound']=warmup['callbacks']
    with SAMPLE_RECEIPT.open('x') as stream:
        json.dump(dict(method='paused-presented-fixed-times',continuous=continuous,warmup=warmup,samples=observations),stream)
    output('wmctrl','-ic',window_hex)
    result['browser_exit_code']=child.wait(timeout=35)
    probe=subprocess.run(['xprop','-id',window_hex,'WM_CLASS'],stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL,timeout=10)
    result['browser_window_closed']=probe.returncode!=0


def decode_color(clip,portable):
    args=['ffmpeg','-v','error','-nostdin','-threads','1']
    if portable:
        args+=['-cpuflags','0']
    try:
        raw=subprocess.check_output(args+['-protocol_whitelist','file,pipe','-f','mov','-i',str(clip),
            '-an','-frames:v','1','-vf','scale=96:54','-pix_fmt','rgb24','-f','rawvideo','pipe:1'],
            stderr=subprocess.DEVNULL,timeout=35)
    except (OSError,subprocess.SubprocessError):
        return False
    if len(raw)!=96*54*3:
        return False
    rgb=zip(raw[0::3],raw[1::3],raw[2::3])
    return sum(max(pixel)-min(pixel)>=64 for pixel in rgb)>96*54//2


def sample(result):
    tcg = '--tcg' in sys.argv[1:]
    recording = '--record' in sys.argv[1:]
    result['phase']='cpu'
    result.update(cpu_observations(Path('/proc/cpuinfo').read_text()))
    result['efi']=Path('/sys/firmware/efi').is_dir()
    memory=re.search(r'^MemTotal:\s+(\d+) kB$', Path('/proc/meminfo').read_text(), re.M)
    if not memory:
        raise ValueError('missing MemTotal')
    result['memory_kib']=int(memory.group(1))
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
    graphics_inventory(result)
    if tcg:
        try:
            result['native_1280x800']=bool(re.search(r'\bcurrent\s+1280\s+x\s+800\b',
                  output('xrandr','--current',timeout=12)))
        except (OSError,subprocess.SubprocessError):
            result['native_1280x800']=False
    try:
        glx=output('glxinfo','-B',timeout=30 if tcg else 8).casefold()
        result['mesa_software']='llvmpipe' in glx or 'softpipe' in glx
        result['virgl_renderer']=any('renderer' in line and 'virgl' in line for line in glx.splitlines())
    except (OSError,subprocess.SubprocessError):
        result['mesa_software']=False
    result['phase']='synthetic_media'
    with tempfile.TemporaryDirectory(prefix='compat-',dir='/tmp') as tmp:
        page=Path(tmp,'demo.html')
        page.write_text(PAGE)
        # No external video, sound or browsing history.
        output('ffmpeg','-nostdin','-v','error','-f','lavfi','-i','testsrc2=size=1280x720:rate=25',
               '-frames:v','100','-c:v','libx264','-preset','ultrafast','-threads','2',
               '-pix_fmt','yuv420p','-movflags','faststart',str(page.with_name('sample.mp4')),timeout=150 if tcg else 45)
        control=page.with_name('sample.mp4')
        reference=Path('/usr/lib/ming-os/compat-bars.mp4')
        if tcg and reference.exists():
            if (reference.is_symlink() or not reference.is_file() or reference.stat().st_uid!=0
                    or reference.stat().st_mode&0o222 or not 32<reference.stat().st_size<8*1024**2):
                raise ValueError('unexpected independent video')
            if not 32<control.stat().st_size<8*1024**2:
                raise ValueError('unexpected native video')
            # Keep the ordinary, guest-encoded control for isolated pixel
            # analysis after shutdown. The second input is the known-color
            # reference from the external encoder, on the same local page.
            saved=HOME/'.cache/compat-guest-generated.mp4'
            with saved.open('xb') as output_file:
                output_file.write(control.read_bytes())
            independent=page.with_name('known.mp4')
            independent.write_bytes(reference.read_bytes())
            result['reference_color_portable']=decode_color(independent,True)
            result['reference_color_native']=decode_color(independent,False)
            result['control_color_portable']=decode_color(control,True)
            result['control_color_native']=decode_color(control,False)
            page.write_text(SAMPLE_PAGE if recording else PAGE.replace('src="sample.mp4"','src="known.mp4"'))
            result['independent_clip']=True
        profile=Path(tmp,'browser')
        profile.mkdir(mode=0o700)
        result['phase']='firefox'
        child=subprocess.Popen(['firefox-esr','--no-remote','--new-instance','--profile',str(profile),page.as_uri()],
                               stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            started=time.monotonic()
            seen=0
            while time.monotonic()-started<(180 if tcg else 65) and child.poll() is None:
                # The first window need not exist immediately. Ask X11 only
                # about our own synthetic title, without listing the desktop.
                pattern='MING720P-[0-9]+-(OK|LIVE|SEEK|WARM)' if recording else 'MING720P-[0-9]+-OK'
                probe=subprocess.run(['xdotool','search','--onlyvisible','--name',pattern,
                                      'getwindowname','%@'],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=6)
                found=re.search(rb'MING720P-(\d+)-(?:OK|LIVE|SEEK|WARM)' if recording else rb'MING720P-(\d+)-OK',probe.stdout)
                if found:
                    seen=max(seen,int(found.group(1)))
                if seen>=60:
                    break
                time.sleep(.25)
            result['frames_lower_bound']=seen
            result['browser_signal']=min(128,abs(child.poll() or 0))
            result['elapsed_ms']=int(1000*(time.monotonic()-started))
            if tcg and seen>=60 and child.poll() is None:
                if recording:
                    close_sampled_video_window(child,result)
                else:
                    close_video_window(child,result)
            if recording:
                if not (result.get('browser_window_closed') and result.get('browser_exit_code') == 0
                        and result.get('independent_clip') and result.get('cpu_family') == 21):
                    raise RuntimeError('recording requires prior completed independent playback')
                result['phase']='recorder'
                child_record = subprocess.run(['/usr/bin/python3', '-IB', '/usr/lib/ming-os/compat-recorder-check.py'],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=530)
                result['recorder_exit_code'] = child_record.returncode
                if child_record.returncode != 0:
                    raise RuntimeError('recorder regression failed')
            result['phase']='done'
            write(result)
            if not tcg:
                # Historical path observes the actual decoded image before exit.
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
        # Keep a location in the QA caller, never the command, title or arguments.
        own=[frame.lineno for frame in traceback.extract_tb(exc.__traceback__)
             if frame.filename==__file__ and frame.name!='output']
        result['fault_line']=own[-1] if own else -1
        result['fault_code']=int(getattr(exc,'returncode',None) or getattr(exc,'errno',None) or 0)
        if not OUT.exists():
            write(result)
