#!/usr/bin/env python3
"""Ming OS original sonic identity v1. All pitched and noisy components are synthesized locally.
No third-party recordings, melodies, or samples. Offline; fixed seed; mono PCM.
"""
from pathlib import Path
import json, wave, math, hashlib, subprocess
import numpy as np
from scipy.signal import butter, sosfilt, resample_poly
ROOT=Path(__file__).resolve().parent
SR=32000
SEED=270102
rng=np.random.default_rng(SEED)
TAU=2*np.pi

def hz(m): return 440*2**((m-69)/12)

def smooth(x):
    return np.clip(x,0,1)**2*(3-2*np.clip(x,0,1))

def env(t,a,d,s=0.0,rel=.09):
    # shape attack smoothly; exponential natural decay; end fades outside voice
    return smooth(t/max(a,.0001))*((1-s)*np.exp(-t/d)+s)

def filt(x,cut,kind='lowpass'):
    return sosfilt(butter(2,cut,fs=SR,btype=kind,output='sos'),x)

def instrument(note,length,color='jade',strength=1,attack=None,decay=None,seed=0):
    n=round(length*SR); t=np.arange(n)/SR; f=hz(note)
    local=np.random.default_rng(SEED+seed+round(note*100))
    # Three families deliberately based on original modal recipes.
    specs={
        'jade':(.012,.28,[(1,1,.86),(2.006,.28,.29),(3.013,.072,.15),(4.171,.033,.085),(5.31,.016,.035)],.017),
        'pearl':(.021,.43,[(1,1,.95),(2.000,.18,.54),(3.004,.061,.22),(4.008,.019,.15),(6.1,.009,.04)],.010),
        'wood':(.007,.13,[(1,1,.61),(2.002,.15,.27),(3.96,.055,.09),(5.44,.018,.04),(6.8,.009,.02)],.020),
        'silk':(.15,.64,[(1,1,1.0),(2,.13,.7),(3,.045,.34),(4,.012,.12)],0),
        'body':(.051,.49,[(1,1,1.0),(2.001,.21,.48),(3,.05,.2)],0)
    }
    a,d,modes,noise=specs[color]
    a=attack if attack is not None else a
    d=decay if decay is not None else d
    # Tiny attack-dependent pitch relaxation plus smooth modulated partials.
    phase=TAU*f*t + .14*(1-np.exp(-t/.024))*np.sin(.4+seed*.17)
    v=np.zeros(n)
    for idx,(ratio,amp,relative_decay) in enumerate(modes):
        if f*ratio>7000: continue
        # Different partials decay at genuinely different rates.
        p=phase*ratio+local.uniform(-.95,.95)
        if color in ('jade','pearl','silk'):
            p+=.12*np.exp(-t/.18)*np.sin(TAU*f*.503*t)
        v+=amp*env(t,a*(1+.1*idx),d*relative_decay)*np.sin(p)
        if idx==0 and color in ('pearl','silk','jade'):
            v+=.065*env(t,a*1.8,d*relative_decay*.85)*np.sin(phase*1.0018+local.uniform(-1,1))
    if noise:
        raw=local.standard_normal(n)
        raw=filt(filt(raw,750,'highpass'),3650)
        v+=noise*raw*env(t,.0036,.027)
    # No DC or abrupt edge; a short shaped transient remains at the tip.
    v-=v.mean()
    release=min(.115 if color in ('jade','pearl','silk','body') else .030,length*.23)
    v*=smooth((length-t)/release)
    return v*strength

def sound(length):
    return np.zeros(round(length*SR),np.float64)

def note(x,start,m,length,color='jade',gain=1,a=None,d=None,seed=0):
    i=round(start*SR); n=min(round(length*SR),len(x)-i)
    if n<=0:return
    y=instrument(m,n/SR,color,gain,a,d,seed)
    x[i:i+n]+=y

def room(v,amount=.15):
    # A small non-resonant, mono early-reflection room; short and restrained.
    y=v.copy()
    damp=filt(v,3400)
    taps=[(.013,.15),(.027,-.10),(.041,.14),(.057,.095),(.081,-.06),(.108,.052),(.147,.030)]
    for delay,a in taps:
        offset=round(delay*SR)
        if offset<len(y):
            y[offset:]+=amount*a*damp[:-offset]*3.5
    return y

def finalize(v,level,peak_max=-10.4,room_amt=.1):
    v=room(v,room_amt)
    v=filt(v,155,'highpass');v=filt(v,7200,'lowpass')
    # smooth final fade; no hard truncations or clipping.
    t=np.arange(len(v))/SR
    v*=smooth(t/.004)*smooth((len(v)/SR-t)/.023)
    v-=np.mean(v)
    v*=smooth(t/.004)*smooth((len(v)/SR-t)/.023)
    rms=np.sqrt(np.mean(v*v)); peak=np.max(np.abs(v))
    target=min(10**(level/20)/max(rms,1e-9),10**(peak_max/20)/max(peak,1e-9))
    v*=target
    s=np.clip(np.rint(v*32767),-32768,32767).astype('<i2')
    s[0]=s[-1]=0
    return s

def jade_start(length=1.92,short=False):
    x=sound(length)
    if not short:
        # Signature: C#5—G#4—B4, then a warm E6-less luminous E/F# upper field.
        note(x,.018,73,1.03,'jade',.84,.017,.40,11)
        note(x,.248,68,1.14,'pearl',.88,.022,.42,12)
        note(x,.536,71,1.23,'jade',1.0,.024,.52,13)
        note(x,.523,64,1.26,'body',.47,.080,.64,14)
        note(x,.600,76,1.15,'silk',.23,.17,.54,15)
        note(x,.636,78,.94,'pearl',.12,.12,.38,16)
        note(x,.29,52,1.14,'body',.18,.11,.42,17)
    else:
        # Same motif recomposed to original 820-ms contract, no time stretch.
        note(x,.015,73,.48,'jade',.83,.014,.19,31)
        note(x,.165,68,.55,'pearl',.8,.018,.23,32)
        note(x,.357,71,.45,'jade',1.0,.017,.22,33)
        note(x,.343,64,.46,'body',.40,.05,.24,34)
        note(x,.395,76,.40,'silk',.20,.09,.20,35)
    return finalize(x,-25.3 if not short else -25.6,-11.8,.19 if not short else .12)

def stream_start():
    x=sound(1.78)
    # Light, quick four-bead gesture with an irregular cadence, G4—B4—A4—D5.
    note(x,.012,67,.72,'wood',.81,.012,.24,41)
    note(x,.154,71,.75,'jade',.80,.012,.29,42)
    note(x,.342,69,.83,'pearl',.78,.019,.32,43)
    note(x,.615,74,1.075,'jade',1.0,.023,.40,44)
    note(x,.59,55,1.06,'body',.40,.085,.59,45)
    note(x,.67,62,.95,'silk',.30,.14,.44,46)
    note(x,.67,81,.68,'pearl',.09,.10,.25,47)
    return finalize(x,-25.4,-12.0,.155)

def dawn_start():
    x=sound(2.10)
    # Broad low register & asynchronous layers: D#4—G#4—F#4—B4.
    note(x,.014,63,1.20,'pearl',.83,.032,.48,51)
    note(x,.202,68,1.25,'silk',.71,.090,.53,52)
    note(x,.452,66,1.15,'jade',.81,.030,.44,53)
    note(x,.773,71,1.25,'pearl',1.0,.028,.56,54)
    note(x,.46,52,1.48,'body',.29,.17,.75,55)
    note(x,.75,64,1.28,'silk',.29,.18,.60,56)
    note(x,.86,75,1.04,'pearl',.11,.10,.37,57)
    return finalize(x,-25.1,-11.8,.185)

def notify():
    x=sound(.390)
    # A short unobtrusive falling answer to the signature; separate onset pair.
    note(x,.006,73,.23,'jade',.72,.008,.10,61)
    note(x,.126,71,.252,'pearl',.95,.012,.115,62)
    return finalize(x,-27.0,-14.0,.09)

def warning():
    x=sound(.560)
    # Two firm pulses in lower midrange, falling then slightly unsettled color.
    note(x,.009,66,.255,'wood',1,.009,.11,71)
    note(x,.012,54,.21,'body',.20,.015,.10,72)
    note(x,.239,65,.309,'jade',.92,.012,.13,73)
    note(x,.253,59,.215,'wood',.19,.018,.078,74)
    return finalize(x,-26.1,-12.7,.065)

def volume():
    x=sound(.150)
    note(x,.003,68,.144,'wood',1,.008,.048,81)
    note(x,.012,80,.089,'jade',.09,.011,.025,82)
    return finalize(x,-31.4,-18.3,.035)

def test():
    x=sound(.860)
    # Audible two-register output test; deliberate space between notes.
    note(x,.013,64,.38,'pearl',.95,.026,.14,91)
    note(x,.32,71,.525,'jade',1.0,.018,.19,92)
    note(x,.445,76,.355,'silk',.18,.055,.11,93)
    return finalize(x,-27.5,-13.8,.12)

def write(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    with wave.open(str(path),'wb') as f:
        f.setparams((1,2,SR,0,'NONE','not compressed'));f.writeframes(data.tobytes())

def main():
    preview=ROOT/'preview'
    samples=[
        ('01-开机A-青岚',jade_start(),'启动候选A，首选：清澈陶瓷滴音、三音回响'),
        ('02-开机B-流光',stream_start(),'启动候选B：四颗轻盈光点，短促明快'),
        ('03-开机C-晨雾',dawn_start(),'启动候选C：温润、层层显现的和声'),
        ('04-普通通知',notify(),'notify.wav：普通通知'),
        ('05-重要警告',warning(),'warning.wav：重要警告，较低、双脉冲'),
        ('06-音量调节',volume(),'volume.wav：调节音量，短单音'),
        ('07-测试音频输出',test(),'test.wav：设置测试输出，双音区'),
        ('08-开机A-短版兼容',jade_start(.820,True),'login.wav：旧820ms兼容'),
    ]
    records=[]
    for name,data,desc in samples:
        p=preview/(name+'.wav');write(p,data)
        z=data.astype(float)/32768
        records.append(dict(filename=p.name,description=desc,duration_s=len(z)/SR,rms_dbfs=round(20*np.log10(np.sqrt(np.mean(z*z))),2),peak_dbfs=round(20*np.log10(np.max(np.abs(z))),2),bytes=p.stat().st_size,sha256=hashlib.sha256(p.read_bytes()).hexdigest()))
    # Two asset folders: long recommended and strict old contract, same real five filenames only.
    for folder,li in [('recommended-long-A',samples[0][1]),('strict-820ms',samples[-1][1])]:
        for n,d in [('login',li),('notify',samples[3][1]),('warning',samples[4][1]),('volume',samples[5][1]),('test',samples[6][1])]:
            write(ROOT/folder/'assets/sounds27'/(n+'.wav'),d)
    # Combined reel with exact labelled chapters and small spaced breaks.
    timeline=[]; chunks=[np.zeros(round(.25*SR),dtype='<i2')];at=.25
    for name,data,desc in samples:
        timeline.append(dict(title=name,start_s=round(at,3),end_s=round(at+len(data)/SR,3),description=desc))
        chunks.extend([data,np.zeros(round(.65*SR),dtype='<i2')])
        at+=len(data)/SR+.65
    write(ROOT/'Ming-OS-音效试听全辑.wav',np.concatenate(chunks))
    (ROOT/'试听时间轴.json').write_text(json.dumps(timeline,ensure_ascii=False,indent=2))
    (ROOT/'metrics.json').write_text(json.dumps(records,ensure_ascii=False,indent=2))
    # MP3 chapters labelled; timebase milliseconds. Original reel preserves designed levels.
    meta=';FFMETADATA1\ntitle=Ming OS 27.0.2 原创音效试听 · 青岚流光\n'
    for i,t in enumerate(timeline):
        end=timeline[i+1]['start_s'] if i+1<len(timeline) else at
        meta+=f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={round(t['start_s']*1000)}\nEND={round(end*1000)}\ntitle={t['title']}\n"
    (ROOT/'chapters.ffmeta').write_text(meta)
    subprocess.run(['ffmpeg','-v','error','-y','-i',str(ROOT/'Ming-OS-音效试听全辑.wav'),'-i',str(ROOT/'chapters.ffmeta'),'-map_metadata','1','-map_chapters','1','-codec:a','libmp3lame','-b:a','160k',str(ROOT/'Ming-OS-音效试听全辑.mp3')],check=True)
    print(json.dumps(records,ensure_ascii=False,indent=2))

if __name__=='__main__':main()

