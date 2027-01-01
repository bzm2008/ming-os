#!/usr/bin/env python3
"""Original Ming OS sound identity V2: materially driven, non-melodic gestures.
No external audio or musical motifs. Offline deterministic synthesis. No samples.
"""
from pathlib import Path
import json, wave, math, hashlib, subprocess
import numpy as np
from scipy.signal import butter, sosfilt
ROOT=Path(__file__).resolve().parent
SR=32000
SEED=2701022
TAU=2*np.pi

def smooth(x):
    z=np.clip(x,0,1)
    return z*z*(3-2*z)

def band(n,center,q=1.0):
    lo=max(90.,center/max(1.1,q+1.0))
    hi=min(7000.,center*(q+1.0))
    return sosfilt(butter(2,(lo,hi),fs=SR,btype='bandpass',output='sos'),n)

def unit(x):
    return x/max(1e-9,np.sqrt(np.mean(x*x)))

def noise(n,seed):
    return np.random.default_rng(SEED+seed).standard_normal(n)

def pulse(t,a,d):
    return smooth(t/a)*np.exp(-t/d)

def time(n):return np.arange(n)/SR

def contact(length,modes,seed=0,a=.006,noise_amt=.09,damping=1,brightness=1500):
    """A rounded modeled striking/resonant surface. Not equal-tempered notes."""
    n=round(length*SR);t=time(n)
    rnd=np.random.default_rng(SEED+seed+41)
    out=np.zeros(n)
    for i,(f,amp,decay) in enumerate(modes):
        # The modes relax naturally a few Hz at onset. Amplitude dependent damping.
        phase=TAU*f*t+TAU*(f*.005)*.04*(1-np.exp(-t/.04))+rnd.uniform(-.8,.8)
        natural=pulse(t,a*(1+i*.07),decay*damping)
        # Subtle diffuse beating of an irregular excited surface, not chorus.
        natural*=1+.045*np.sin(TAU*(2.2+i*.83)*t+rnd.uniform(0,TAU))
        out+=amp*natural*np.sin(phase)
    transient=unit(band(noise(n,seed+23),brightness,1.25))
    out+=noise_amt*pulse(t,max(.003,a*.58),.026)*transient
    out*=smooth((length-t)/min(.060,length*.23))
    return out

def breath(length,center_start,center_end,seed,attack=.12,hold=.15,decay=.6,grain=.0,focus=.5):
    """Cross-faded broad moving formants, generated air, no voice or tonal note."""
    n=round(length*SR);t=time(n);raw=noise(n,seed)
    centers=np.geomspace(center_start,center_end,6)
    layers=[]
    for i,c in enumerate(centers):
        # Each formant has a different mineral/silk noise resonance; two broad bands
        # at non-musical ratios make a distinct texture without a melody.
        a=unit(band(raw,c,.62))
        b=unit(band(noise(n,seed+100+i),c*1.86,.40))
        layers.append(a*(.74+focus*.11)+b*(.14+focus*.14))
    layers=np.array(layers)
    interp=smooth((t/length)**.86)*5
    lower=np.minimum(4,np.floor(interp).astype(int))
    mix=interp-lower
    idx=np.arange(n)
    y=(1-mix)*layers[lower,idx]+mix*layers[lower+1,idx]
    e=smooth(t/attack)*np.exp(-np.maximum(0,t-attack-hold)/decay)*smooth((length-t)/min(.24,length*.23))
    if grain:
        r=np.random.default_rng(SEED+seed+201)
        m=unit(band(r.standard_normal(n),18,.8)) if False else unit(sosfilt(butter(2,22,fs=SR,output='sos'),r.standard_normal(n)))
        m=np.clip(m,-1.6,1.6);e*=1+grain*m
    return y*e

def texture(length,seed=0,center=980):
    # Soft interlocking contact / leaf rustle; clipped mechanical keyboard clicks avoided.
    n=round(length*SR);t=time(n)
    y=unit(band(noise(n,seed),center,.6))
    z=unit(band(noise(n,seed+2),center*1.74,.7))
    return (.7*y+.24*z)*pulse(t,.009,.023)*smooth((length-t)/min(.025,length*.25))

def hollow(length,f0,f1,seed=0,a=.3,d=.4):
    # Single continuously changing resonant surface body: not a sequence of notes
    n=round(length*SR);t=time(n);u=t/length
    # Smooth sweep less than a semitone-ish? direction is continuous deliberately.
    f=f0+(f1-f0)*smooth(u)
    ph=TAU*np.cumsum(f)/SR
    return (.76*np.sin(ph)+.25*np.sin(ph*1.718+.31)+.08*np.sin(ph*2.153-.5))*pulse(t,a,d)*smooth((length-t)/min(.2,length*.2))

def blank(l):return np.zeros(round(l*SR),dtype=float)
def put(x,s,y,g=1):
    i=round(s*SR);n=min(len(y),len(x)-i)
    if n>0:x[i:i+n]+=g*y[:n]

def room(v,level=.1):
    # Two tiny damped delays preserve organic spatial hint; no lush chime reverb.
    y=v.copy();r=sosfilt(butter(2,2400,fs=SR,output='sos'),v)
    for s,g in ((.021,.15),(.039,-.08),(.066,.075),(.100,.04)):
        j=round(s*SR)
        if j<len(v): y[j:]+=level*g*r[:-j]*3
    return y

def final(v,rms=-25.5,peak=-11.8,ambient=.11):
    v=room(v,ambient)
    v=sosfilt(butter(2,140,fs=SR,btype='highpass',output='sos'),v)
    v=sosfilt(butter(2,5200,fs=SR,output='sos'),v)
    t=time(len(v)); e=smooth(t/.004)*smooth((len(v)/SR-t)/.026)
    v=(v-v.mean())*e
    v*=min(10**(rms/20)/np.sqrt(np.mean(v*v)),10**(peak/20)/np.max(abs(v)))
    out=np.rint(32767*v).astype('<i2')
    out[0]=out[-1]=0
    return out

def dawn_d(short=False):
    """岚息：一呼、两触、一轻舒展。节奏声标，不以旋律为记忆锚。"""
    if short:
        x=blank(.820)
        put(x,.00,breath(.80,1170,510,101,attack=.08,hold=.08,decay=.36,grain=.14),.18)
        put(x,.085,contact(.30,[(390,1,.086),(673,.39,.05),(1081,.20,.028),(1807,.085,.021)],102,a=.011,noise_amt=.055),.60)
        put(x,.26,contact(.43,[(320,1,.13),(561,.43,.08),(931,.16,.042),(1510,.06,.027)],103,a=.018,noise_amt=.054),.77)
        put(x,.30,hollow(.49,360,345,105,a=.10,d=.23),.26)
        return final(x,-26.2,-12.3,.055)
    x=blank(1.93)
    put(x,.012,breath(1.82,1250,470,101,attack=.19,hold=.09,decay=.61,grain=.15,focus=.43),.20)
    put(x,.25,contact(.78,[(390,1,.115),(673,.39,.065),(1081,.20,.035),(1807,.085,.024)],102,a=.014,noise_amt=.06),.62)
    put(x,.53,contact(1.27,[(320,1,.24),(561,.43,.11),(931,.16,.072),(1510,.06,.038)],103,a=.019,noise_amt=.05),.83)
    put(x,.62,hollow(1.21,360,333,105,a=.23,d=.53),.31)
    return final(x,-25.15,-11.8,.07)

def stone_e():
    """叩玉：击发不是旋律；一近一远、最后落稳，短促且富有触感。"""
    x=blank(1.72)
    put(x,.022,texture(.15,210,1080),.13)
    put(x,.095,contact(.51,[(424,1,.092),(747,.31,.062),(1221,.145,.027),(1967,.072,.019)],211,a=.009,noise_amt=.12),.66)
    put(x,.245,contact(.55,[(424,1,.103),(747,.27,.060),(1221,.082,.033),(1967,.06,.02)],212,a=.009,noise_amt=.08),.47)
    put(x,.585,texture(.11,213,920),.08)
    put(x,.61,contact(1.05,[(282,1,.205),(469,.59,.111),(819,.23,.072),(1303,.10,.033)],214,a=.023,noise_amt=.08),.78)
    put(x,.69,breath(.96,820,420,215,attack=.045,hold=.06,decay=.25,grain=.08),.08)
    return final(x,-25.7,-11.6,.06)

def mountain_f():
    """山影：不分音阶，一条渐显的流体声带在触点后渐息。"""
    x=blank(2.16)
    put(x,.00,breath(2.12,510,1030,301,attack=.32,hold=.28,decay=.60,grain=.09,focus=.59),.24)
    put(x,.23,hollow(1.78,286,372,302,a=.45,d=.72),.39)
    put(x,.57,breath(.86,1520,700,303,attack=.13,hold=.15,decay=.22,grain=.22,focus=.32),.14)
    put(x,.91,contact(.99,[(352,1,.18),(595,.39,.09),(967,.13,.05),(1439,.08,.041)],304,a=.019,noise_amt=.048),.49)
    return final(x,-25.4,-12.1,.10)

def screenshot():
    # Paper/soft mechanical shutter-inspired double friction. Not a real shutter recording.
    x=blank(.185)
    put(x,.006,texture(.078,411,1610),.85)
    put(x,.058,texture(.081,412,1090),.44)
    put(x,.019,contact(.143,[(540,1,.035),(924,.26,.022),(1762,.13,.015)],413,a=.007,noise_amt=.09),.36)
    return final(x,-30.3,-17.1,.02)
def mount_ready():
    x=blank(.345)
    put(x,.007,texture(.085,421,1260),.35)
    put(x,.035,contact(.25,[(405,1,.072),(704,.23,.043),(1153,.11,.031)],422,a=.009,noise_amt=.05),.65)
    put(x,.151,contact(.177,[(324,1,.065),(558,.32,.038),(903,.14,.022)],423,a=.014,noise_amt=.045),.75)
    return final(x,-29.2,-15.2,.04)
def safely_ejected():
    x=blank(.295)
    put(x,.006,contact(.205,[(320,1,.063),(541,.32,.042),(876,.12,.019)],431,a=.011,noise_amt=.055),.70)
    put(x,.119,breath(.162,1040,460,432,attack=.018,hold=.022,decay=.04,grain=.13),.27)
    return final(x,-29.8,-15.8,.025)
def task_complete():
    x=blank(.46)
    put(x,.005,contact(.25,[(384,1,.083),(663,.36,.063),(1051,.11,.031)],441,a=.011,noise_amt=.040),.78)
    put(x,.163,hollow(.267,430,419,442,a=.033,d=.094),.41)
    put(x,.178,breath(.25,1080,710,443,attack=.022,hold=.05,decay=.098),.082)
    return final(x,-27.8,-14.6,.045)

def write(path,x):
    path.parent.mkdir(parents=True,exist_ok=True)
    with wave.open(str(path),'wb') as w:
        w.setparams((1,2,SR,0,'NONE','not compressed'));w.writeframes(x.tobytes())

def main():
    clips=[
      ('D-开机-岚息',dawn_d(),'推荐 D：空气展开、两次圆润触点、柔和舒展'),
      ('E-开机-叩玉',stone_e(),'E：两短一稳的表面打击，干爽有节奏'),
      ('F-开机-山影',mountain_f(),'F：一条连续变化的声带渐显，然后落稳'),
      ('G-开机D-820ms兼容',dawn_d(True),'D 的原时长兼容重新设计'),
      ('H-建议新增-截图已保存',screenshot(),'仅候选，未接线'),
      ('I-建议新增-外置存储就绪',mount_ready(),'仅候选，确认挂载可用，非普通USB插入'),
      ('J-建议新增-已安全弹出',safely_ejected(),'仅候选，真实安全弹出成功，非意外拔出'),
      ('K-建议新增-长任务成功完成',task_complete(),'仅候选，仅经过验证的显式长任务成功'),
    ]
    records=[]; data=[np.zeros(round(SR*.22),dtype='<i2')]; pos=.22; tl=[]
    for name,x,desc in clips:
        p=ROOT/'preview'/(name+'.wav')
        write(p,x)
        z=x.astype(float)/32768
        records.append(dict(filename=p.name,description=desc,duration_s=len(z)/SR,rms_dbfs=round(20*np.log10(np.sqrt(np.mean(z*z))),2),peak_dbfs=round(20*np.log10(np.max(np.abs(z))),2),bytes=p.stat().st_size,sha256=hashlib.sha256(p.read_bytes()).hexdigest()))
        end=pos+len(z)/SR
        tl.append(dict(title=name,start_s=round(pos,3),end_s=round(end,3),description=desc))
        data.extend((x,np.zeros(round(.68*SR),dtype='<i2')))
        pos=end+.68
    write(ROOT/'Ming-OS-原创音效V2-全辑.wav',np.concatenate(data))
    (ROOT/'metrics.json').write_text(json.dumps(records,ensure_ascii=False,indent=2))
    (ROOT/'试听时间轴.json').write_text(json.dumps(tl,ensure_ascii=False,indent=2))
    meta=';FFMETADATA1\ntitle=Ming OS 原创音效 V2 · 岚息 叩玉 山影\n'
    for j,item in enumerate(tl):
        e=tl[j+1]['start_s'] if j+1<len(tl) else pos
        meta+=f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={round(item['start_s']*1000)}\nEND={round(e*1000)}\ntitle={item['title']}\n"
    (ROOT/'chapters.ffmeta').write_text(meta)
    subprocess.run(['ffmpeg','-v','error','-y','-i',str(ROOT/'Ming-OS-原创音效V2-全辑.wav'),'-i',str(ROOT/'chapters.ffmeta'),'-map_metadata','1','-map_chapters','1','-codec:a','libmp3lame','-b:a','192k',str(ROOT/'Ming-OS-原创音效V2-全辑.mp3')],check=True)
    print(json.dumps(records,ensure_ascii=False,indent=2))
if __name__=='__main__':main()

