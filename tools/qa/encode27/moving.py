"""Compare the fixed source and unchanged encoder with deterministic, moving Matroska/I420.

The CPU identification string is a synthetic input. Real FFmpeg processes
execute under the matching QEMU user-mode CPU. No GUI, login or live capture.
"""
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

sys.path[:0]=['/trial/apps/ming-recorder','/lab']
from lib import encoder, timeline
from playback_proof import file_sample

PATCH='53b4262a1c094217cc946fc285819efb2a23036e'
PROFILES={
    'native': ('',21,False),
    'amd-fx': ('Opteron_G4-v1,svm=off,fma4=off,xop=off,xsaveopt=on',21,True),
    'amd-piledriver': ('Opteron_G5-v1,svm=off,fma4=off,xop=off,tbm=off,xsaveopt=on',21,True),
    'amd-zen': ('EPYC-v1,svm=off',23,False),
}


def digest(f):
    return hashlib.sha256(f.read_bytes()).hexdigest()


def main():
    assert __debug__ and os.geteuid()!=0 and Path('/.dockerenv').is_file()
    assert not os.getenv('DISPLAY') and not os.getenv('WAYLAND_DISPLAY') and not Path('/dev/kvm').exists()
    ref=Path('/source/encoder.py')
    assert digest(ref)=='0e04fccb91909e3d751c6a27d31f7b19a1645c6d807ab0f82a71cfc2d084e032'
    stock=runpy.run_path(str(ref))['recording_command']
    proof=Path('/proof/moving.json')
    versions={pkg:subprocess.check_output(['dpkg-query','-W','-f=${Version}',pkg],timeout=8).decode()
              for pkg in ('libx264-164','ffmpeg','libavcodec61','libmlt-data','python3-mlt','qemu-user','gstreamer1.0-plugins-good')}
    report=dict(synthetic=True,real_screen=False,profile_detection_input='synthetic cpuinfo',
                encoder_runtime='native and TCG user-mode FFmpeg, not a full operating system',
                source=PATCH,media_modified=False,versions=versions,original=digest(ref),
                modules={m: digest(Path('/trial/apps/ming-recorder/lib')/(m+'.py')) for m in ('encoder','timeline')},
                tests={},passed=False)
    proof.write_text(json.dumps(report,indent=2))
    with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
        directory=Path(tmp)
        clip=directory/'raw.mkv'
        subprocess.run(['gst-launch-1.0','-q','videotestsrc','pattern=smpte','horizontal-speed=11','num-buffers=65','!',
             'video/x-raw,format=I420,width=1280,height=720,framerate=15/1','!','matroskamux','streamable=true',
             '!','filesink','location='+str(clip)],timeout=30,check=True)
        assert 78*1024**2<clip.stat().st_size<100*1024**2
        report['input_sha256']=digest(clip)
        ffmpeg=Path(shutil.which('ffmpeg')).resolve()
        emulator=Path(shutil.which('qemu-x86_64')).resolve()
        backend=timeline.MltBackend()
        for name,(cpu,family,expected_fallback) in PROFILES.items():
            stage=directory/name
            stage.mkdir()
            original=stage/'original.mp4'
            new=stage/'verified.mp4'
            export=stage/'edited.mp4'
            row=report['tests'][name]=dict(cpu=cpu,passed=False)
            env=os.environ['PATH']
            if cpu:
                wrapper=stage/'ffmpeg'
                assert str(ffmpeg)=='/usr/bin/ffmpeg' and str(emulator).startswith('/usr/bin/')
                wrapper.write_text('#!/bin/sh\nexec '+str(emulator)+' -cpu '+cpu+' '+str(ffmpeg)+' "$@"\n')
                wrapper.chmod(0o700)
                env=str(stage)+':'+env
            flags='lm avx xsave sse4a'+(' avx2' if family==23 else '')
            identity=f'processor: 0\nvendor_id: AuthenticAMD\ncpu family: {family}\nflags: {flags}\n'
            encoder.x264_tuning.cache_clear()
            with patch.dict(os.environ,{'PATH':env}),patch.object(encoder,'_cpu_info',return_value=identity):
                with clip.open('rb') as raw:
                    subprocess.run(stock(original,audio=False,variable_rate=True),stdin=raw,check=True,timeout=90)
                pick=encoder.x264_tuning()
                row['portable']=pick==encoder.PORTABLE_X264
                row['selector_matches_expected']=row['portable']==expected_fallback
                with encoder.OutputFile(new) as destination:
                    with encoder.Encoder(destination.path,audio=False,variable_rate=True) as proc,clip.open('rb') as raw:
                        shutil.copyfileobj(raw,proc.process.stdin,length=128*1024)
                        proc.finish()
                    destination.publish()
                input_stamp=digest(new)
                media=backend.import_clip(new)
                assert media.length>=104
                # Deliberately use two different ranges and an actual MP4 export.
                plan=[timeline.Clip(new,media.length,0,60),timeline.Clip(new,media.length,70,103)]
                backend.export(plan,export)
                row['input_preserved']=digest(new)==input_stamp
                row['selection_count']=encoder.x264_tuning.cache_info().misses
            row.update(original=file_sample(original),recording=file_sample(new),export=file_sample(export))
            row['passed']=bool(row['selector_matches_expected'] and row['recording']['passed'] and row['export']['passed']
                           and row['input_preserved'] and row['selection_count']==1)
            print(name,'auto',row['original']['passed'],'portable',row['portable'],
                  'recording',row['recording']['passed'],'export',row['export']['passed'],flush=True)
            proof.write_text(json.dumps(report,indent=2))
    report['passed']=len(report['tests'])==4 and all(t['passed'] for t in report['tests'].values())
    proof.write_text(json.dumps(report,indent=2))
    assert report['passed']


if __name__=='__main__':
    main()
