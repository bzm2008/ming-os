"""Read-only offline Live guest footage. No interpolation of source frames."""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from PIL import Image

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'tools/vm27'))
from run import VM, verified_iso
from coordinates import layout
import qinglan_pixels as ql

SHA="aea70b2b6331f1e987dbbbea2c61446636e960e2"
DIGEST="174185e33d284719b9a2bc6b987758f1a06419c4bee7518f564769b6436a9da4"
SIZE=1860247552
WIDTH,HEIGHT=1280,800

def verify(ok,why):
    if not ok: raise RuntimeError(why)

def flatten(text):
    return re.sub(r"\s+","",text)

def ocr(path):
    data=subprocess.check_output(['tesseract',str(path),'stdout','-l','chi_sim+eng','--psm','11','tsv'],
        stderr=subprocess.DEVNULL,text=True,timeout=15)
    grouped=defaultdict(list)
    for row in csv.DictReader(io.StringIO(data),delimiter="\t"):
        if row['level']=='5' and row['text'].strip():
            key=tuple(row[k] for k in ['block_num','par_num','line_num'])
            grouped[key].append((row['text'],int(row['left']),int(row['top']),int(row['width']),int(row['height'])))
    lines=[]
    for values in grouped.values():
        text=" ".join(v[0] for v in values)
        x=min(v[1] for v in values); y=min(v[2] for v in values)
        xx=max(v[1]+v[3] for v in values); yy=max(v[2]+v[4] for v in values)
        lines.append((text,(x+xx)//2,(y+yy)//2))
    return flatten(" ".join(v[0] for v in lines)),lines

def live_desktop(vm):
    """Click only the actual stock Try button. Never select installation."""
    deadline=time.monotonic()+180; tries=0; previous=False
    while time.monotonic()<deadline:
        time.sleep(1)
        img=vm.capture('current')
        if vm.size!=(WIDTH,HEIGHT): continue
        text,lines=ocr(img)
        if '安装向导' in text and ('选择安装方式' in text or '继续试用' in text):
            btn=next(((x,y) for label,x,y in lines if flatten(label)=='继续试用'), None)
            if btn and tries<2:
                vm.click(*btn); tries+=1; time.sleep(3)
            previous=False
            continue
        with Image.open(img) as im:
            plan=layout(vm)
            ready=(tries>0 and ql.desktop_icons(im.convert('RGB')) and
                   bool(ql.dock_icons(im.convert("RGB"),plan.center(0),plan.center(8),plan.icon)))
        if ready and previous:
            vm.capture('verified-Pure-Desktop')
            return
        previous=ready
    raise RuntimeError('could not verify initial Try/clean desktop; no footage exported')

def pointer(vm,x,y):
    verify(0<x<WIDTH and 0<y<HEIGHT,'unexpected pointer target')
    events=[dict(type='abs',data=dict(axis=k,value=round(32767*v/(n-1))))
            for k,v,n in [('x',x,WIDTH),('y',y,HEIGHT)]]
    vm.call('input-send-event',events=events)

def mouse(vm,state):
    vm.call('input-send-event',events=[dict(type='btn',data=dict(button='left',down=state))])

def key(vm,chord):
    vm.call('send-key',keys=[dict(type='qcode',data=part) for part in chord.split('+')],**{'hold-time':65})

def sample(vm, folder, out):
    plan=layout(vm)
    actions=[]
    def point(at,label,where):
        actions.append((at,label,lambda p=where:pointer(vm,*p)))
    def click(at,label,where):
        point(at-0.22,label+' mouse-target',where)
        actions.append((at-0.045,label+' down',lambda:mouse(vm,True)))
        actions.append((at,label+' release',lambda:mouse(vm,False)))
    def press(at,label,chord):
        actions.append((at,label,lambda: key(vm,chord)))
    point(.40,'Dock hover Files',plan.center(0))
    point(1.20,'Dock hover Settings',plan.center(8))
    click(2.25,'Open Start',plan.start)
    press(4.05,'Close Start','esc')
    click(4.8,'Open Control Center',plan.control)
    press(6.6,'Close Control Center','esc')
    click(7.4,'Open Files',plan.center(0))
    click(10.0,'Open task overview',plan.overview)
    press(11.4,'Close task overview','esc')
    click(12.2,'Open Settings',plan.center(8))
    press(15.2,'Switch window','alt+tab')
    press(16.7,'Switch window','alt+tab')
    press(18.3,'Close active window','alt+f4')
    press(20.0,'Close remaining window','alt+f4')
    actions.sort(key=lambda r:r[0])
    folder.mkdir()
    frames=[];records=[]; idx=0
    start=time.monotonic(); period=1/30; due=start
    while True:
        now=time.monotonic()
        if now-start>=22:break
        while idx<len(actions) and now-start>=actions[idx][0]:
            t,label,fn=actions[idx]
            t0=time.monotonic()-start; fn(); t1=time.monotonic()-start
            records.append(dict(label=label,scheduled_seconds=t,actual_start_seconds=t0,ack_seconds=t1))
            idx+=1;now=time.monotonic()
        name=f'{len(frames):05d}.ppm'; p=folder/name
        t0=time.monotonic()-start
        vm.call('screendump',filename=str(p))
        t1=time.monotonic()-start
        with p.open('rb') as fp:
            header=fp.readline(),fp.readline(),fp.readline()
        verify(header[0]==b'P6\n' and header[1].strip()==b'1280 800' and header[2].strip()==b'255','capture resolution changed')
        frames.append(dict(file=name,timestamp_seconds=(t0+t1)/2,capture_duration_seconds=t1-t0))
        due=max(due+period,time.monotonic())
        time.sleep(max(0,due-time.monotonic()))
    verify(len(frames)>150 and idx==len(actions),'too few frames or actions')
    # Keep source screenshot hashes, and exact event/capture timestamps.
    for f in frames:
        f['sha256']=hashlib.file_digest((folder/f['file']).open('rb'),'sha256').hexdigest()
    gaps=[b['timestamp_seconds']-a['timestamp_seconds'] for a,b in zip(frames,frames[1:])]
    marks=[('start',3.55,'常用应用|最近使用|全部应用|电源'),
           ('control-center',6.2,'控制中心|全部设置|勿扰模式|亮度'),
           ('files',9.6,'最近使用|新建文件夹|管理空间|所有文件|我的存储'),
           ('settings',14.7,'网络与蓝牙|显示与亮度|硬件与诊断|系统还原|声音与音频|显示与无障碍')]
    witnesses=[]
    for label,at,pattern in marks:
        search=sorted(frames,key=lambda f:abs(f['timestamp_seconds']-at))[:3]
        for f in search:
            source=folder/f['file']; text,_=ocr(source)
            if re.search(pattern,text,re.I):
                with Image.open(source) as im: im.save(out/(label+'.png'))
                witnesses.append(dict(label=label,source=f['file'],timestamp_seconds=f['timestamp_seconds']))
                break
    # Do not promise all demonstrations passed if actual screen contents differed.
    meta=dict(source_commit=SHA,iso_sha256=DIGEST,iso_bytes=SIZE,mode='unmodified offline Live / Try',firmware='bios',
              memory_mib=4096,vcpus=4,graphics='QEMU standard VGA / KVM software display',resolution=[WIDTH,HEIGHT],
              fps_container=30,source_capture_target_hz=30,frame_count=len(frames),
              interval_median_ms=1000*statistics.median(gaps),interval_max_ms=1000*max(gaps),
              action_records=records,frames=frames,witnessed_surfaces=witnesses,
              no_interpolation=True,not_a_physical_refresh_or_input_latency_test=True)
    (out/'capture.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2))
    # Physical-time playback: each captured frame is held until the next sample.
    # CFR container may repeat frames. No synthesized/in-between frames.
    concat=folder/'capture.ffconcat'
    with concat.open('w') as fh:
        fh.write('ffconcat version 1.0\n')
        for pos,f in enumerate(frames):
            # Tell image demuxer not to round timing to a default 25Hz.
            duration=gaps[pos] if pos<len(gaps) else max(.01,22-f['timestamp_seconds'])
            fh.write(f"file '{f['file']}'\noption framerate 1000\nduration {duration:.9f}\n")
        fh.write(f"file '{frames[-1]['file']}'\noption framerate 1000\n")
    subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y','-safe','0','-f','concat','-i',str(concat),
        '-vf','fps=30','-c:v','libx264','-preset','fast','-crf','21','-pix_fmt','yuv420p','-an','-movflags','+faststart',
        str(out/'MingOS27-candidate23-real-live-motion.mp4')],check=True,timeout=180)
    # A contact sheet is actual unmodified screenshot sampling, not a reconstruction.
    print('Captured',len(frames),'frames; surface checks:',[x['label'] for x in witnesses],flush=True)

def main():
    verify(os.environ.get('CI')=='true' and os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('CANDIDATE_SHA')==SHA,
           'not the intended CI environment')
    media,out=map(lambda s:Path(s).resolve(),sys.argv[1:])
    out.mkdir(mode=0o700)
    iso=verified_iso(media)
    verify(iso.stat().st_size==SIZE and hashlib.file_digest(iso.open('rb'),'sha256').hexdigest()==DIGEST and
           json.loads((media/'build.json').read_bytes())['source_commit']==SHA,'wrong candidate')
    with tempfile.TemporaryDirectory(prefix='ming-motion23-',dir='/tmp') as tmp:
        work=Path(tmp); control=work/'control';control.mkdir()
        vm=VM(work,control,'bios',memory=4096)
        try:
            vm.boot('live',iso)
            topology=json.loads((control/'live-media.json').read_text())
            verify(topology['network']=='none' and len(topology['drives'])==2 and
                   sorted((x['type'],x['readonly']) for x in topology['drives'])==[('qcow2',False),('raw',True)]
                   and vm.call('query-kvm')['enabled'] is True,'not isolated exact guest')
            live_desktop(vm)
            sample(vm,work/'frames',out)
            (out/'topology.json').write_text(json.dumps(topology,indent=2))
        finally:vm.stop()

if __name__=='__main__':main()
