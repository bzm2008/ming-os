"""Playback visibility versus decoder progress. Only offline generated testsrc2."""
import hashlib
import json
from pathlib import Path
import subprocess

from PIL import Image, ImageChops

SOURCE='/usr/lib/ming-os/compat-bars.mp4'
CONTROL='/home/mingtester/.cache/compat-guest-generated.mp4'
SCENES=('compat-video','compat-motion-a','compat-motion-b')
SAMPLE_MS=(320,1520,2680)
GUEST_SAMPLE_RECEIPT='/home/mingtester/.cache/compat-video-samples.json'
CANVAS_COLORS=((255,0,0),(0,255,0),(255,255,0),(0,0,255),(255,0,255),(0,255,255))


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
    size=None
    for name in SCENES:
        path=Path(ROOT)/(name+'.png')
        stamps[path.name]=hashlib.sha256(path.read_bytes()).hexdigest()
        with Image.open(path) as im:
            require(im.size in ((1280,800),(1024,768)) and im.format=='PNG'
                    and (size is None or im.size==size))
            size=im.size
            # Same interior playback area in both actual browser geometries.
            box=(308,267,972,613) if size==(1280,800) else (244,236,780,586)
            images.append(im.convert('RGB').crop(box))
    return dict(sequence(images),sha256=stamps)


def file_sample(path, positions=('0.32','1.52','2.68'), limit=8*1024**2, sample_prefix=None):
    require(path.is_file() and not path.is_symlink() and 32<path.stat().st_size<limit)
    # Use the host's portable decoder, short fixed media input and no network.
    frames=[]
    sample_digests={}
    for index, sec in enumerate(positions):
        data=subprocess.check_output(['ffmpeg','-nostdin','-v','error','-cpuflags','0','-threads','1',
            '-protocol_whitelist','file,pipe','-f','mov','-ss',sec,'-i',str(path),'-an','-frames:v','1',
            '-vf','scale=160:90','-pix_fmt','rgb24','-f','rawvideo','pipe:1'],
            timeout=20,stderr=subprocess.DEVNULL)
        require(len(data)==160*90*3)
        frame=Image.frombytes('RGB',(160,90),data)
        frames.append(frame)
        if sample_prefix is not None:
            sample=sample_prefix.with_name(sample_prefix.name+f'-{index}.png')
            # These are the exact portable-decoded samples used for metrics.
            # Only generated test clips reach this QA evidence path.
            with sample.open('xb') as output:
                frame.save(output,format='PNG')
            sample_digests[sample.name]=hashlib.sha256(sample.read_bytes()).hexdigest()
    result=dict(sequence(frames),bytes=path.stat().st_size,sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    if sample_prefix is not None:
        result['sample_sha256']=sample_digests
    return result


def make_reference(vm,g):
    require(vm.compat_check in ('amd-piledriver','amd-fx') and vm.work.parent==Path('/tmp')
            and not g.exists(SOURCE) and not g.is_symlink(SOURCE) and not g.exists(CONTROL)
            and not g.is_symlink(CONTROL))
    clip=vm.work/'reference-testsrc2.mp4'
    require(not clip.exists())
    subprocess.run(['ffmpeg','-nostdin','-v','error','-f','lavfi','-i','testsrc2=size=1280x720:rate=25',
        '-frames:v','100','-an','-c:v','libx264','-x264-params','asm=0','-preset','ultrafast','-threads','2',
        '-pix_fmt','yuv420p','-movflags','faststart',str(clip)],check=True,timeout=45)
    observation=file_sample(clip,sample_prefix=vm.out/'compat-reference-sample')
    require(observation['passed'])
    g.upload(str(clip),SOURCE)
    g.chmod(0o444,SOURCE)
    require(g.filesize(SOURCE)==observation['bytes'] and g.checksum('sha256',SOURCE)==observation['sha256'])
    (vm.out/'compat-reference.json').write_text(json.dumps(observation,indent=2))


def fixed_sample_protocol(vm,g,row):
    host=json.loads((vm.out/'compat-video-observation.json').read_bytes())
    require(g.is_file(GUEST_SAMPLE_RECEIPT) and not g.is_symlink(GUEST_SAMPLE_RECEIPT)
            and 0<g.filesize(GUEST_SAMPLE_RECEIPT)<2048)
    guest=json.loads(g.read_file(GUEST_SAMPLE_RECEIPT))
    require(host.get('method')==guest.get('method')=='paused-presented-fixed-times'
            and len(host.get('samples',[]))==len(guest.get('samples',[]))==3)
    continuous,warmup=guest['continuous'],guest['warmup']
    for measurement in (continuous,warmup):
        require(set(measurement)=={'callbacks','wall_elapsed_ms','media_clock_advance_ms','presented_frame_delta','loops'}
                and all(type(value) is int for value in measurement.values())
                and measurement['callbacks']>=70 and measurement['wall_elapsed_ms']>0
                and measurement['media_clock_advance_ms']>=(measurement['callbacks']-1)*40-120
                and measurement['presented_frame_delta']>=measurement['callbacks']-1 and measurement['loops']>=0)
    require(all(warmup[key]>=continuous[key] for key in continuous) and warmup['callbacks']==row['frames_lower_bound'])
    playing=host['continuous']
    require(playing['scene']=='compat-playing.png' and playing['marker']=='MING_CPU_VIDEO_PLAYING'
            and playing['sha256']==hashlib.sha256((vm.out/'compat-playing.png').read_bytes()).hexdigest())
    marker,capture,ack=(playing[key] for key in ('marker_elapsed_ms','capture_elapsed_ms','ack_elapsed_ms'))
    require(all(type(value) is int for value in (marker,capture,ack)) and 0<=marker<=capture<=ack
            and capture-marker<=30000 and ack-capture<=30000)
    with Image.open(vm.out/'compat-playing.png') as source:
        require(source.size in ((1280,800),(1024,768)) and source.format=='PNG')
        box=(308,267,972,613) if source.size==(1280,800) else (244,236,780,586)
        continuous_screen=signature(source.convert('RGB').crop(box))
    require(continuous_screen['colorful'])
    previous=ack
    for index,(requested,scene,observed,shown) in enumerate(zip(SAMPLE_MS,SCENES,host['samples'],guest['samples'])):
        require(observed['index']==shown['index']==index and observed['requested_ms']==shown['requested_ms']==requested
                and type(shown['media_ms']) is int and abs(shown['media_ms']-requested)<=80
                and type(shown['playback_callbacks']) is int and shown['playback_callbacks']>=60
                and shown['playback_callbacks']>=row.get('frames_lower_bound',0)
                and observed['marker']==f'MING_CPU_VIDEO_SAMPLE_{index}' and observed['scene']==scene+'.png')
        marker,capture,ack=(observed[key] for key in ('marker_elapsed_ms','capture_elapsed_ms','ack_elapsed_ms'))
        require(all(type(value) is int for value in (marker,capture,ack)) and previous<=marker<=capture<=ack
                and capture-marker<=30000 and ack-capture<=30000)
        previous=ack
        require(observed['sha256']==hashlib.sha256((vm.out/(scene+'.png')).read_bytes()).hexdigest())
    return dict(passed=True,host=host,guest=guest,continuous_screen=continuous_screen)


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
    fixed=(vm.out/'compat-video-observation.json').is_file()
    if fixed:
        try:
            result['sample_protocol']=fixed_sample_protocol(vm,g,row)
        except (OSError,ValueError,TypeError,KeyError,RuntimeError) as error:
            result['sample_protocol']=dict(passed=False,error_type=type(error).__name__)
    result['passed']=bool((not fixed or result['sample_protocol']['passed']) and result['screen'] and result['screen']['passed'] and row.get('independent_clip')
                          and row.get('reference_color_portable') and row.get('frames_lower_bound',0)>=60)
    (vm.out/'compat-color.json').write_text(json.dumps(result,indent=2))
    return result['passed']


RECORDER_ROOT='/home/mingtester/.cache/compat-recorder'
PRODUCT='/usr/local/lib/ming-os/ming-recorder'
MODULES=('main.py','lib/capture.py','lib/encoder.py','lib/timeline.py')


def media_info(path):
    raw=subprocess.check_output(['ffprobe','-v','error','-protocol_whitelist','file',
        '-f','mov','-show_entries','stream=codec_type,codec_name,width,height,nb_frames,duration',
        '-of','json',str(path)],timeout=20,stderr=subprocess.DEVNULL)
    streams=json.loads(raw)['streams']
    videos=[stream for stream in streams if stream['codec_type']=='video']
    audio=[stream for stream in streams if stream['codec_type']=='audio']
    require(len(videos)==1 and len(audio)+1==len(streams) and len(audio)<=1)
    stream=videos[0]
    require(stream['codec_name']=='h264')
    seconds=float(stream['duration'])
    count=int(stream['nb_frames'])
    width,height=int(stream['width']),int(stream['height'])
    require(2.5<=seconds<=60 and 8<=count<=1800 and 320<=width<=1280 and 240<=height<=800)
    return dict(codec=stream['codec_name'], width=width, height=height,
                seconds=seconds, frames=count, audio_tracks=len(audio))


def recorder_file(vm,g,guest_path,filename,expected,sample_name):
    require(g.is_file(guest_path) and not g.is_symlink(guest_path)
            and 32<g.filesize(guest_path)<32*1024**2
            and g.checksum('sha256',guest_path)==expected)
    clip=vm.work/filename
    require(not clip.exists())
    g.download(guest_path,str(clip))
    info=media_info(clip)
    samples=tuple(f'{info["seconds"]*fraction:.3f}' for fraction in (.18,.46,.74))
    proof=file_sample(clip,positions=samples,limit=32*1024**2,
                      sample_prefix=vm.out/f'compat-{sample_name}-sample')
    require(proof['sha256']==expected)
    return dict(proof, stream=info, positions_seconds=samples)


def canvas_bands(image):
    rgb=image.convert('RGB')
    readings=[]
    for y in (rgb.height//8,7*rgb.height//8):
        for index,expected in enumerate(CANVAS_COLORS):
            x=rgb.width*(2*index+1)//(2*len(CANVAS_COLORS))
            actual=rgb.getpixel((x,y))
            readings.append(all(abs(a-b)<=12 for a,b in zip(actual,expected)))
    return dict(observations=len(readings),matches=sum(readings),passed=all(readings))


def export_diagnostic(vm,g):
    """Export a bounded enum-only trace, never commands, paths or error text."""
    from compat_recorder_guest import TRACE_FUNCTIONS,EXCEPTION_TYPES,ERROR_LABELS
    path=RECORDER_ROOT+'/export-observation.json'
    require(g.is_file(path) and not g.is_symlink(path) and 0<g.filesize(path)<256*1024)
    trace=json.loads(g.read_file(path))
    error_codes={label for label,_ in ERROR_LABELS}|{'other-product-error'}
    outcomes={'running','confirmed','product-error','worker-still-active-timeout','busy-rejected',
              'format-rejected','confirmed-output-missing','completion-unobserved'}
    states={'exporting','confirmed','product-error','busy-rejected','format-rejected','other'}
    stages={'output-packet-count','source-audio-probe','output-video-stats','other-probe',
            'segment-0','segment-1','concat','encoder-probe','other-encoder'}
    require(set(trace)=={'version','outcome','samples','warning_codes','trace_errors','truncated','synthetic','budget_seconds'}
            and trace['version']==1 and trace['outcome'] in outcomes and trace['synthetic'] is True
            and trace['budget_seconds']==315 and type(trace['truncated']) is bool
            and 0<len(trace['samples'])<=128 and len(trace['warning_codes'])<=16
            and all(code in error_codes for code in trace['warning_codes']) and len(trace['trace_errors'])<=32)
    def location(item,exception=False):
        fields={'module','function','line'}|({'exception_type','error_code'} if exception else set())
        require(set(item)==fields and item['module'] in TRACE_FUNCTIONS
                and item['function'] in TRACE_FUNCTIONS[item['module']] and type(item['line']) is int
                and 0<item['line']<=10000)
        if exception:
            require(item['exception_type'] in EXCEPTION_TYPES|{'other'} and item['error_code'] in error_codes)
    for item in trace['trace_errors']:
        location(item,True)
    previous=-1
    for sample in trace['samples']:
        require(set(sample)=={'elapsed_ms','ui','exporting','modal_windows','workers','children','files'}
                and type(sample['elapsed_ms']) is int and previous<=sample['elapsed_ms']<=350000
                and sample['ui'] in states and type(sample['exporting']) is bool
                and type(sample['modal_windows']) is int and 0<=sample['modal_windows']<=8
                and len(sample['workers'])<=16 and len(sample['children'])<=16)
        previous=sample['elapsed_ms']
        for item in sample['workers']:
            location(item)
        for child in sample['children']:
            require(set(child)=={'stage','state','cpu_ticks'} and child['stage'] in stages
                    and child['state'] in ('R','S','D','Z','T','I','other')
                    and type(child['cpu_ticks']) is int and 0<=child['cpu_ticks']<=10**9)
        files=sample['files']
        require(set(files)=={'destination','staging_dirs','temporary_outputs','segment0','segment1','manifest','temporary'}
                and all(type(files[key]) is int and 0<=files[key]<=8 for key in ('staging_dirs','temporary_outputs')))
        for key in ('destination','segment0','segment1','manifest','temporary'):
            item=files[key]
            require(set(item)=={'state','bytes'} and item['state'] in ('missing','empty','regular','unsafe')
                    and type(item['bytes']) is int and 0<=item['bytes']<=128*1024**2)
    (vm.out/'compat-recorder-export-observation.json').write_text(json.dumps(trace,indent=2))
    return dict(outcome=trace['outcome'],observations=len(trace['samples']),warning_codes=trace['warning_codes'],
                trace_errors=trace['trace_errors'],truncated=trace['truncated'],last=trace['samples'][-1])


def observe_recording(vm,g,row):
    """Always preserve completed synthetic recording evidence, even if export fails."""
    evidence=dict(passed=False,gate='guest-receipt')
    output=vm.out/'compat-recorder.json'
    try:
        try:
            evidence['export_observation']=export_diagnostic(vm,g)
        except (OSError,ValueError,TypeError,KeyError,RuntimeError):
            evidence['export_observation_error']='missing-or-invalid'
        path=RECORDER_ROOT+'/report.json'
        require(g.is_file(path) and not g.is_symlink(path) and 32<g.filesize(path)<4096)
        report=json.loads(g.read_file(path))
        evidence['guest']=report
        build=json.loads((vm.out/'build.json').read_bytes())
        require(report.get('synthetic') is True and report.get('real_guest_screen') is True
                and report.get('build_id')==build['build_id'])
        # These are safe generated frames from the private X11 test. Preserve
        # available independent diagnostics before requiring overall success.
        screen_path=vm.out/'compat-recorder-screen.png'
        if screen_path.is_file():
            with Image.open(screen_path) as image:
                require(list(image.size)==report['display'] and image.format=='PNG')
                screen=image.convert('RGB')
            evidence['screen']=dict(signature(screen),sha256=hashlib.sha256(screen_path.read_bytes()).hexdigest())
            evidence['canvas_bands']=canvas_bands(screen)
        for name in ('export','export-failed'):
            screen_path=vm.out/f'compat-recorder-{name}.png'
            if screen_path.is_file():
                with Image.open(screen_path) as image:
                    require(list(image.size)==report['display'] and image.format=='PNG')
                evidence[name.replace('-','_')+'_screen_sha256']=hashlib.sha256(screen_path.read_bytes()).hexdigest()
        if report.get('source')=='actual guest X11 ximagesrc' and report.get('canvas_method')=='minimized-recorder-verified-root-pixels':
            for name in ('recording','export'):
                stamp=report.get(name+'_sha256','')
                if isinstance(stamp,str) and len(stamp)==64 and all(c in '0123456789abcdef' for c in stamp):
                    try:
                        evidence[name]=recorder_file(vm,g,RECORDER_ROOT+'/'+name+'.mp4','actual-'+name+'.mp4',stamp,name)
                    except (OSError,ValueError,TypeError,KeyError,RuntimeError,subprocess.SubprocessError) as error:
                        evidence[name+'_readback_error']=type(error).__name__
        require(report.get('passed') is True and report.get('source')=='actual guest X11 ximagesrc'
                and report.get('quality')=='light' and report.get('audio')=='none' and report.get('one_shot') is True
                and report.get('step')=='complete' and report.get('original_preserved') is True
                and report.get('ui_export_confirmed') is True and report.get('export_outcome')=='confirmed'
                and report.get('selector_misses')==1 and report.get('encoder_selection') in ('native','portable')
                and report.get('canvas_changes',0)>=12 and row.get('recorder_exit_code')==0
                and report.get('canvas_method')=='minimized-recorder-verified-root-pixels'
                and report.get('verified_canvas_changes')==report['canvas_changes']
                and type(report.get('canvas_start_delay_ms')) is int and 0<=report['canvas_start_delay_ms']<=3500
                and type(report.get('canvas_dwell_ms')) is int and 24000<=report['canvas_dwell_ms']<=35000)
        evidence['gate']='export-completion'
        observed=evidence['export_observation']
        require(observed['outcome']=='confirmed' and observed['truncated'] is False and not observed['warning_codes']
                and observed['last']['exporting'] is False and observed['last']['ui']=='confirmed'
                and observed['last']['files']['destination']['state']=='regular')
        evidence['gate']='installed-source'
        require(set(report['installed_modules'])==set(MODULES))
        for name,digest in report['installed_modules'].items():
            module=PRODUCT+'/'+name
            require(g.is_file(module) and not g.is_symlink(module) and g.checksum('sha256',module)==digest)
        evidence['gate']='timeline-ranges'
        sources=report['timeline_ranges']
        require(len(sources)==2 and all(len(pair)==2 and all(type(value) is int for value in pair) for pair in sources)
                and sources[0][0]>=0 and sources[0][1]<sources[1][0]
                and all(end-start==45 for start,end in sources) and report['timeline_frames']==90
                and sources[0][0]/30*1000>=report['canvas_start_delay_ms']+500
                and sources[0][0]%2==1 and sources[1][0]%2==0 and report['timeline_start_parity']==['odd','even'])
        evidence['gate']='actual-canvas-and-export-screen'
        require(evidence['screen']['colorful'] and evidence['canvas_bands']['passed']
                and evidence['export_screen_sha256']!=evidence['screen']['sha256'])
        evidence['gate']='decoded-motion-and-format'
        recording,export=evidence['recording'],evidence['export']
        require(recording['stream']['seconds']>=6 and recording['stream']['audio_tracks']==0
                and float(recording['positions_seconds'][0])*1000>=report['canvas_start_delay_ms']+500
                and export['stream']['frames']==90 and export['stream']['width']==1280 and export['stream']['height']==720
                and recording['passed'] and export['passed'] and recording['sha256']!=export['sha256'])
        evidence.update(passed=True,gate='complete')
    except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
        evidence['error_type']=type(error).__name__
    output.write_text(json.dumps(evidence,indent=2))
    return evidence['passed']
