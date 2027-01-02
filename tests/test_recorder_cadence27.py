"""Do not lose the first half of a low-rate frame at an odd timeline position."""
import array
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1] / 'apps/ming-recorder'))
from lib import timeline


@pytest.mark.parametrize('start', (0, 1, 29, 30, 31, 120, 121, 123, 363, 370, 100003))
def test_seek_preserves_timeline_origin_and_limits_decode_work(start):
    clip = timeline.Clip(Path('input'), start+45, start, start+45)
    with patch.object(timeline, 'run_media') as record:
        timeline.encode_segment(clip.path,clip,'fixture.mkv',timeline.EXPORT_SETTINGS['.webm'][1],True)
    args = record.call_args.args[0]
    pre = int(args[args.index('-ss')+1])
    offset = start-pre*30
    assert 0 <= pre and 0 <= offset < 60 and (start < 30 or offset >= 30)
    filters = args[args.index('-vf')+1]
    assert filters.startswith(f'fps=30:start_time=0,trim=start_frame={offset},setpts=PTS-STARTPTS,scale=')
    assert args[args.index('-af')+1] == f'atrim=start={offset/30:.9f},asetpts=PTS-{offset}/(30*TB),apad'
    assert args[args.index('-frames:v')+1] == '45'


def quiet(*args, **kwargs):
    return subprocess.check_output(list(map(str,args)),stderr=subprocess.PIPE,timeout=50,**kwargs)


def make_clip(path, rate, dropped):
    # Solid frames alternate distinct brightness. An exact 15->30 alignment
    # must repeat each source level twice and keep the one at the trim boundary.
    # Supply and compare Y directly. Avoid implicit full/limited-range RGB
    # conversions when comparing source samples to lossy H.264 output.
    chroma = bytes([128])*(160*90//2)
    data = b''.join(bytes([32+(i*41)%176])*(160*90)+chroma for i in range(rate*16))
    video = ['-vf',r'select=not(eq(mod(n\,11)\,6))'] if dropped else []
    quiet('ffmpeg','-nostdin','-v','error','-f','rawvideo','-s','160x90','-pix_fmt','yuv420p',
          '-framerate',rate,'-i','pipe:0','-f','lavfi','-i',
          r'aevalsrc=if(between(t\,4.35\,4.45)\,0.25*sin(2*PI*400*t)\,0):s=48000:d=16',
          *video,'-fps_mode','vfr','-filter_threads','1','-c:v','libx264','-threads:v','2',
          '-preset','ultrafast','-pix_fmt','yuv420p','-crf',10,'-c:a','aac',path,input=data)


def pixels(path, reference=False):
    vf = ('fps=30:start_time=0,' if reference else '')+'crop=2:2,extractplanes=y'
    return quiet('ffmpeg','-nostdin','-v','error','-threads',2,'-i',path,'-filter_threads',1,
                 '-vf',vf,'-fps_mode','passthrough','-f','rawvideo','-an','pipe:1')[::4]


@pytest.mark.skipif(not (shutil.which('ffmpeg') and shutil.which('ffprobe')),reason='FFmpeg needed')
@pytest.mark.parametrize('rate,dropped', [(15,False), (15,True), (30,False)])
def test_odd_and_even_actual_frames_and_audio(tmp_path, rate, dropped):
    source = tmp_path/'bars.mp4'
    make_clip(source,rate,dropped)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    reference = pixels(source,True)
    assert len(reference) >= 415
    backend = timeline.MltBackend.__new__(timeline.MltBackend)
    # The frame rate conversion and export use the unmodified FFmpeg path.
    # The separately installed VM tests measure the actual MLT/UI timeline.
    backend.producer = lambda _:SimpleNamespace(get_length=lambda:len(reference))
    target = tmp_path/'result.mp4'
    starts = (123,370)
    clips = [timeline.Clip(source,len(reference),start,start+45) for start in starts]
    backend.export(clips,target)
    observed = pixels(target)
    expected = b''.join(reference[start:start+45] for start in starts)
    assert len(observed)==len(expected)==90
    assert max(abs(a-b) for a,b in zip(observed,expected)) <= 6
    assert hashlib.sha256(source.read_bytes()).hexdigest()==before
    # A 100 ms calibration pulse at t=4.35s must follow the first cut
    # (4.10s) by 250ms, with silent output either side.
    sound = array.array('h',quiet('ffmpeg','-nostdin','-v','error','-i',target,'-vn',
                                   '-ac',1,'-ar',48000,'-f','s16le','pipe:1'))
    def level(a,b):
        return max(map(abs,sound[int(a*48000):int(b*48000)]))
    assert level(.05,.18)<300 and level(.27,.32)>1000 and level(.44,.57)<300


@pytest.mark.skipif(not (shutil.which('ffmpeg') and shutil.which('ffprobe')),reason='FFmpeg needed')
def test_actual_mlt_file_roundtrip_with_two_odd_starts(tmp_path):
    pytest.importorskip('mlt7')
    src=tmp_path/'light.mp4'
    make_clip(src,15,False)
    backend=timeline.MltBackend()
    original=backend.import_clip(src)
    target=tmp_path/'odd.mp4'
    backend.export([timeline.Clip(src,original.length,s,s+45) for s in (121,363)],target)
    assert len(pixels(target))==90
