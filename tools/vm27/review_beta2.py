"""Independent checks for the Beta 2 hardware and endurance evidence (stdlib only)."""
import argparse
import hashlib
import json
import math
import re
import struct
from pathlib import Path


def require(test, reason):
    if not test:
        raise ValueError(reason)


def unique(items):
    record = {}
    for key, value in items:
        require(key not in record, 'duplicate evidence field')
        record[key] = value
    return record


def read(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size < 2**23, 'missing ' + str(path))
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def picture(path, dims=(1280, 800)):
    with path.open('rb') as stream:
        head = stream.read(24)
    require(head[:8] == b'\x89PNG\r\n\x1a\n' and head[12:16] == b'IHDR'
            and struct.unpack('>II', head[16:24]) == tuple(dims) and path.stat().st_size > 8192,
            'incomplete display: ' + path.name)


def identity(folder, receipt):
    require(read(folder/'build.json') == receipt and (folder/'passed.txt').stat().st_size > 10, str(folder))


def boot(folder, name, firmware, memory, entry=None, net='none'):
    info = read(folder/(name+'-media.json'))
    require(info['firmware'] == firmware and info['memory_mib'] == memory
            and info['network'] == net and info['phase'] == name, 'wrong machine ' + name)
    drives = [{'name':'disposable.qcow2', 'type':'qcow2', 'readonly':False}]
    if entry:
        drives.append({'name':entry, 'type':'raw', 'readonly':True})
    require(sorted(info['drives'], key=lambda r:r['type']) == drives, 'wrong media ' + name)


def clean_shutdown(folder):
    events = read(folder/'shutdown-events.json')
    timing = read(folder/'shutdown-timing.json')
    require(any(e['event'] == 'SHUTDOWN' and e['data']['guest'] is True
                and e['data']['reason'] == 'guest-shutdown' for e in events), 'missing guest poweroff')
    require(timing['action']=='shutdown' and 0<timing['seconds']<=10 and not timing['slow'],
            'power-off budget')
    return timing['seconds']


def controls(folder, receipt, filename):
    identity(folder, receipt)
    boot(folder, 'live', 'bios', 4096, filename)
    for phase in ('installed', 'control-check'):
        boot(folder, phase, 'bios', 4096)
    proof = read(folder/'control-readback.json')
    t, a = proof['time'], proof['audio']
    require(t['passed'] and 87 <= abs(t['initial_error_s']) <= 93 and 0 <= t['offline_ms'] < 5000
            and t['network']=='online' and t['state']=='synced' and abs(t['final_error_s'])<=2
            and 0 < t['seconds']<=60 and t['received']>=1 and all(t[k] is True for k in
            ('manual_persisted','zone_round_trip','zone_unchanged','source_local','last_sync_saved','resume_hook')),
            'time source, manual mode or recovery')
    require(a['passed'] and all(a[k] is True for k in
            ('virtual_hda','backlight_missing','simulated_backlight','guard','restored_mute','toggle_confirmed',
             'pulse_restart','isolated_sinks_and_signal','initial_ok')), 'output devices')
    for level in (0,25,75):
        key = str(level)
        require(all(abs(a[part+key]-level)<=1 for part in ('hda_','after_','read_','stable_'))
                and all(a[part+key] is True for part in ('hda_ok_','ok_','same_'))
                and not a['muted_'+key], 'device level mismatch '+key)
    require(a['signal_mute']==a['signal_0']==0 and 0<a['signal_25']<a['signal_75']
            and a['ok_mute'] and a['same_mute'] and a['muted_mute']
            and abs(a['initial']-25)<=1 and a['initial']<a['up'] and abs(a['down']-25)<=1
            and 65<=a['panel_high']<=85 and 15<=a['panel_low']<=33, 'gain, mute, hotkeys or sliders')
    for screen in ('before','low','high','time','levels','energy'):
        picture(folder/('controls-'+screen+'.png'))
    return dict(time=t, audio=a, shutdown=clean_shutdown(folder))


def previous(folder, receipt):
    proof=read(folder/'report.json')
    require(proof['media']['beta2']=={k:receipt[k] for k in ('version','source_commit','build_id','iso_sha256')}
            and proof['media']['beta1']['iso_sha256']=='48e140e77444ecc43c2b6cdeab9bff9cb017c3cd7aed6c51d2e30be557cdc913'
            and proof['installed']['beta1_desktop'] is True and proof['passed'] is True, 'previous beta media')
    records=[proof[key] for key in ('pending','rejected','recovered','upgraded','persisted')]
    require([s['transaction'] for s in records] == [
        'pending','rollback_required','rolled_back','confirmed','confirmed']
        and [s['next'] for s in records]==['B','A',None,None,None]
        and [s['saved'] for s in records[1:]]==['A','A','B','B']
        and proof['upgraded']==proof['persisted']
        and len({s['document_sha256'] for s in records})==1
        and re.fullmatch(r'[a-f0-9]{64}',records[0]['document_sha256']), 'migration and test document')
    return proof


PROFILES = {'core2':('core2duo','std',False,False,False),
            'westmere':('Westmere','virtio',True,False,False),
            'sandy':('SandyBridge','qxl',True,True,False),
            'haswell':('Haswell-noTSX','std',True,True,True),
            'opteron':('Opteron_G3','std',False,False,False)}


def compat(folder, receipt, filename, profile):
    identity(folder, receipt)
    boot(folder, 'live', 'bios', 2048, filename)
    boot(folder, 'installed', 'bios', 2048)
    boot(folder, 'compat-hardware', 'bios', 2048, net='restricted')
    x=read(folder/'compat.json')
    require(x['cores']==2 and x['phase']=='done' and x['sse2'] and x['ime'] and x['private_dhcp']
            and x['frames_lower_bound']>=60 and x['browser_signal']==0 and x['first_boot_std']
            and (x['cpu_profile'],x['adapter'],x['sse4_2'],x['avx'],x['avx2'])==PROFILES[profile],
            'instruction mask or virtual display '+profile)
    require(read(folder/'input-proof.json')['converted']=='网络', 'missing IME input')
    for site in ('files','store','tea','recorder','papyrus','settings','search','menu'):
        picture(folder/('compat-'+site+'.png'))
    picture(folder/'compat-video.png',x['display'])
    return x


def graphics(folder,receipt,filename,firmware):
    identity(folder,receipt)
    boot(folder, 'graphics',firmware,2048,filename)
    x=read(folder/'graphics.json')
    require(x['firmware']==firmware and x['memory']==2048 and x['compatibility'] and x['live']
            and x['boot']=='grub' and x['gtk_renderer']=='cairo' and not x['disk_install'],
            'recovery entry '+firmware)
    for stage in ('installer','trial'):
        picture(folder/('graphics-'+stage+'.png'),x['size'])
    return x


def resume(folder, receipt, filename, firmware):
    identity(folder, receipt)
    boot(folder,'live',firmware,4096,filename)
    boot(folder,'installed',firmware,4096)
    stages=read(folder/'resume-stages.json')
    order=['installed','settings-open','sleep-request','suspended','wake-request','awake','locked',
           'unlock-once','restored','responsive','shutdown-start','guest-shutdown']
    require([s['stage'] for s in stages]==order and
            all(a['elapsed_ms']<b['elapsed_ms'] for a,b in zip(stages,stages[1:])), 'incomplete sleep')
    by={s['stage']:s for s in stages}
    require(by['installed']['firmware']==firmware and by['installed']['kernel_diagnostics'] is False
            and by['installed']['chipset']==('pc' if firmware=='bios' else 'q35'),
            'diagnostic or mismatched guest')
    require(by['suspended']['qmp']==by['wake-request']['qmp']=='suspended'
            and by['installed']['qmp']==by['sleep-request']['qmp']==by['awake']['qmp']=='running'
            and by['wake-request']['elapsed_ms']-by['suspended']['elapsed_ms']>=1990
            and by['restored']['content_delta']<1.5 and by['responsive']['content_delta']>2,
            'suspend, session continuity or stale display')
    for name in ('before','locked','ready','restored','responsive'):
        picture(folder/('resume-'+name+'.png'))
    return {'stages':stages,'shutdown':clean_shutdown(folder)}


def standby(folder, receipt, filename):
    identity(folder,receipt)
    boot(folder,'live','bios',4096,filename)
    boot(folder,'installed','bios',4096)
    states=read(folder/'resume-stages.json')
    expected=['installed','settings-open','sleep-request','kernel-pre','wake-input','kernel-post',
              'locked','unlock-once','restored','responsive','shutdown-start','guest-shutdown']
    require([s['stage'] for s in states]==expected and states[0]['chipset']=='q35'
            and not states[0]['kernel_diagnostics'] and states[3]['selected'] is True
            and states[4]['method']=='power' and states[4]['vm_state']=='running'
            and states[4]['elapsed_ms']-states[3]['elapsed_ms']>=6900
            and all(a['elapsed_ms']<b['elapsed_ms'] for a,b in zip(states,states[1:]))
            and states[8]['content_delta']<1.5 and states[9]['content_delta']>2,
            'Q35 standby timeline')
    check=read(folder/'resume-idle.json')
    require(check['profile']=='installed' and check['successes']==1 and check['failures']==0
            and all(check[k] is True for k in ('supported','entry','exit'))
            and 6.5<=check['elapsed_s']<=45, 'Q35 kernel counters')
    for name in ('before','locked','ready','restored','responsive'):
        picture(folder/('resume-'+name+'.png'))
    return dict(kernel=check,stages=states,shutdown=clean_shutdown(folder))


def endurance(folder, receipt, filename, mode):
    identity(folder,receipt)
    boot(folder,'live','bios',2048,filename)
    boot(folder,'installed','bios',2048)
    boot(folder,'performance','bios',2048)
    x=read(folder/'performance-summary.json')
    rounds=100 if mode=='hour' else 5
    require(all(x[k]==receipt[k] for k in ('source_commit','iso_sha256','build_id'))
            and x['mode']==mode and x['passed'] and x['completed_rounds']==rounds
            and x['elapsed_s']>=rounds*36 and x['largest_input_gap_s']<=40
            and x['switches']==(68 if mode=='hour' else 4), 'mixed-load observation')
    if mode=='limited':
        require(x['disk_limit']=={'bytes_per_second':41943040,'operations_per_second':300}, 'disk limits')
    require(all(n>=0 for n in x['disk_activity'].values()) and x['disk_activity']['rd_bytes']>0,
            'disk counters')
    for key in ('first_shutdown','final_shutdown'):
        require(x[key]['guest_shutdown'] and x[key]['within_10s'] and 0<x[key]['seconds']<=10, key)
    sample=x['resources']
    require(sample['session_continuous'] and not sample['growth_alerts'] and sample['interval_ms']==3000
            and sample['duration_ms'] >= rounds*36000-6000 and sample['samples'] >= rounds*11,
            'process or sample continuity')
    for item, threshold in sample['growth_limits'].items():
        v=sample[item]
        require(abs(v['last_p20']-v['first_p20']-v['delta'])<=.025 and v['delta']<=threshold,
                'resource growth '+item)
    for item in ('candidate','menu','search','files','settings'):
        result=x['latency'][item]
        pairs=result['frame_intervals_ms']
        times=sorted(b for a,b in pairs)
        require(result['first_ms']>0 and len(times)==result['n']>0 and
                all(0<=a<=b for a,b in pairs) and result['p50_ms']==times[math.ceil(.5*len(times))-1]
                and result['p95_ms']==times[math.ceil(.95*len(times))-1] and result['max_ms']==times[-1],
                'incorrect timing summary '+item)
        if mode=='hour':
            require(len(times)>=30, 'insufficient warm measurements for '+item)
        if item!='menu':
            threshold={'candidate':50,'search':350,'settings':700,'files':700}[item]
            require(result['target_ms']==threshold and result['seen_by_target']==sum(t<=threshold for t in times)
                    and result['unresolved_at_target']==sum(a<=threshold<b for a,b in pairs), 'timing budget')
    return x


def review(path,iso):
    receipt=read(path/'media/build.json')
    require(receipt['version']=='27.0.0-beta.2' and receipt['architecture']=='amd64'
            and receipt['release_eligible'] is False and receipt['profile']=='vm-test'
            and receipt['iso_size']==iso.stat().st_size and receipt['iso_sha256']==sha(iso),
            'wrong VM test image')
    cases=path/'cases'
    name='ming-os-27.0.0-beta.2-amd64.iso'
    result=dict(iso_sha256=receipt['iso_sha256'], source_commit=receipt['source_commit'],
                controls=controls(cases/'controls',receipt,name), previous=previous(cases/'previous',receipt))
    result['profiles']={p:compat(cases/'compat'/p,receipt,name,p) for p in PROFILES}
    result['recovery']={f:graphics(cases/'graphics'/f,receipt,name,f) for f in ('bios','uefi')}
    result['resume']={f:resume(cases/'resume'/f,receipt,name,f) for f in ('bios','uefi')}
    result['standby_q35']=standby(cases/'idle',receipt,name)
    result['endurance']={k:endurance(cases/k,receipt,name,k) for k in ('limited','hour')}
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('folder',type=Path)
    parser.add_argument('iso',type=Path)
    args=parser.parse_args()
    print(json.dumps(review(args.folder,args.iso),ensure_ascii=False,indent=2))
