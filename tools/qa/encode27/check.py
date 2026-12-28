"""Compare real Ming Recorder encoder arguments and synthetic input on an isolated Debian worker."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, '/lab')
from playback_proof import file_sample

ORIGINAL='99818c0a150f2ef68052d5938e3a8537ea1090459fbf720fce5cc2c5328f36ee'
SOURCE='0e04fccb91909e3d751c6a27d31f7b19a1645c6d807ab0f82a71cfc2d084e032'
CPU={'amd-fx':'Opteron_G4-v1,svm=off,fma4=off,xop=off,xsaveopt=on',
     'amd-piledriver':'Opteron_G5-v1,svm=off,fma4=off,xop=off,tbm=off,xsaveopt=on',
     'amd-zen':'EPYC-v1,svm=off'}


def require(ok):
    if not ok:
        raise RuntimeError('independent encoder control failed')


def sample(folder,profile,command,mode,source=None):
    tag=profile+'-'+mode+('-pipe' if source else '-lavfi')
    target=folder/(tag+'.mp4')
    require(not target.exists())
    cmd=list(command)
    if mode!='auto':
        cmd[cmd.index('libx264')+1:cmd.index('libx264')+1]=['-x264-params','asm='+mode]
    cmd[-1]=str(target)
    cmd[0]='/usr/bin/ffmpeg'
    if profile in CPU:
        cmd=[shutil.which('qemu-x86_64'),'-cpu',CPU[profile]]+cmd
    start=time.monotonic()
    result=dict(profile=profile,mode=mode,input='recorder' if source else 'lavfi',passed=False)
    with (source or Path('/dev/null')).open('rb') as stream:
        try:
            proc=subprocess.run(cmd,stdin=stream,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=130)
            result['returncode']=proc.returncode
            result['ms']=int((time.monotonic()-start)*1000)
            if not proc.returncode:
                colors=file_sample(target)
                result['three_color_frames']=all(s['colorful'] for s in colors['frames'])
                result['motion']=colors['changed_pixels']
                result['sha256']=colors['sha256']
                result['matches_vm_generated_gray_file']=colors['sha256']==ORIGINAL
                result['passed']=colors['passed']
        except (OSError,RuntimeError,subprocess.SubprocessError) as problem:
            result['failure']=type(problem).__name__
    print(tag,result.get('returncode'),result.get('three_color_frames'),result.get('motion'),
          result.get('matches_vm_generated_gray_file'),flush=True)
    return result


def main():
    require(os.geteuid()!=0 and Path('/.dockerenv').exists() and not Path('/dev/kvm').exists())
    require(not os.environ.get('DISPLAY') and not os.environ.get('WAYLAND_DISPLAY'))
    code=Path('/source/encoder.py')
    require(hashlib.sha256(code.read_bytes()).hexdigest()==SOURCE)
    recorder=runpy.run_path(str(code))['recording_command']
    packages={}
    for name in ('ffmpeg','libavcodec61','libx264-164','qemu-user','gstreamer1.0-plugins-good','gstreamer1.0-plugins-base'):
        packages[name]=subprocess.check_output(['dpkg-query','-W','-f=${Version}',name],timeout=10).decode()
    data=dict(synthetic=True,network=False,screen_capture=False,auth=False,profile='Debian x86 userspace only',
              source_sha256=SOURCE,versions=packages,results=[])
    report=Path('/proof/encode.json')
    with tempfile.TemporaryDirectory(prefix='video-lab-') as tmp:
        folder=Path(tmp)
        clip=folder/'fixture.mkv'
        # Substitute a known signal only at the source. Matroska I420 and
        # the exact no-audio, variable-rate application command are used.
        subprocess.run(['gst-launch-1.0','-q','videotestsrc','pattern=smpte','num-buffers=55','!',
                        'video/x-raw,format=I420,width=1280,height=720,framerate=15/1',
                        '!','matroskamux','streamable=true','!','filesink','location='+str(clip)],
                        timeout=30,check=True)
        require(50*1024**2<clip.stat().st_size<95*1024**2)
        data['input_bytes']=clip.stat().st_size
        original=['ffmpeg','-nostdin','-v','error','-f','lavfi','-i','testsrc2=size=1280x720:rate=25',
                  '-frames:v','100','-c:v','libx264','-preset','ultrafast','-threads','2',
                  '-pix_fmt','yuv420p','-movflags','faststart','sample.mp4']
        for profile in ('native','amd-fx','amd-piledriver','amd-zen'):
            tests=[(original,'auto',None),(recorder(folder/'recording.mp4',audio=False,variable_rate=True),'auto',clip)]
            if profile in ('amd-fx','amd-piledriver'):
                tests.extend([(original,'0',None),
                    (recorder(folder/'safe.mp4',audio=False,variable_rate=True),'0',clip)])
            for command,mode,raw in tests:
                data['results'].append(sample(folder,profile,command,mode,raw))
                report.write_text(json.dumps(data,indent=2))
    require(len(data['results'])==12)
    data['collection_complete']=True
    report.write_text(json.dumps(data,indent=2))


if __name__=='__main__':
    main()
