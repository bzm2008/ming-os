"""One-shot clock integration on a marked networkless VM and its dummy interface.

The only time source is the isolated VM's monotonic clock and a synthetic
baseline. This script never contacts an external service or changes the host.
"""
import datetime
import json
import os
import re
from pathlib import Path
import socket
import struct
import subprocess
import threading
import time
import traceback

DMI=Path('/sys/class/dmi/id')
HELPER='/usr/local/sbin/ming-time-sync'
ADDRESS='192.0.2.123'
EPOCH=2208988800
RECORD=Path('/var/lib/ming-control-qa/time.json')


def validate(condition):
    if not condition:
        raise RuntimeError('clock QA check failed')


def command(*argv, timeout=18):
    return subprocess.check_output(argv,env={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin',
                                   'LC_ALL':'C.UTF-8'},timeout=timeout,
                                   stderr=subprocess.DEVNULL,universal_newlines=True).strip()


def status():
    return json.loads(command(HELPER,'status','--json'))


def timestamp(point):
    seconds=int(point)
    return struct.pack('!II',seconds+EPOCH,int((point-seconds)*(2**32)))


def serve(sock, now, done, seen):
    sock.settimeout(.25)
    while not done.is_set():
        try:
            message,peer=sock.recvfrom(512)
        except socket.timeout:
            continue
        if peer[0]!=ADDRESS or len(message)<48 or message[0]&7!=3:
            continue
        seen.append(True)
        instant=timestamp(now())
        reply=struct.pack('!BBBbII4s',0x24,2,5,-20,0,64,b'LOCL')
        sock.sendto(reply+instant+message[40:48]+instant+timestamp(now()),peer)


def main():
    validate(os.geteuid()==0 and (DMI/'sys_vendor').read_text().strip()=='QEMU'
             and (DMI/'product_name').read_text().strip()=='MingQAControls')
    build=json.loads(Path('/etc/ming-os-build.json').read_bytes())
    validate(build['profile']=='beta-candidate' and build['version']=='27.0.0-rc.3' and
             build['release_eligible'] is True and build['architecture']=='amd64'
             and re.fullmatch('[0-9a-f]{40}',build['source_commit'])
             and re.fullmatch('2700-rc3-'+build['source_commit'][:12]+r'-[0-9]{8}T[0-9]{6}Z',build['build_id'])
             and not Path('/run/live/medium').exists()
             and Path('/etc/ming-ota-slot').read_text().strip()=='A' and not RECORD.exists()
             and set(os.listdir('/sys/class/net'))=={'lo'})
    phase='initial'
    result={'passed':False}
    try:
        before=status()
        validate(before['automatic'] and before['network']=='offline' and not before['synchronized'])
        original=before['timezone']
        validate(original in ('Asia/Shanghai','UTC','Etc/UTC'))
        baseline=time.time()
        start=time.monotonic()
        now=lambda: baseline+(time.monotonic()-start)
        offline=time.monotonic()
        command(HELPER,'event')
        result['offline_ms']=int((time.monotonic()-offline)*1000)
        validate(result['offline_ms']<5000)
        phase='manual'
        command(HELPER,'off')
        command(HELPER,'event')
        validate(status()['state']=='manual')
        result['manual_persisted']=True
        target='UTC' if original=='Asia/Shanghai' else 'Asia/Shanghai'
        phase='timezone'
        command(HELPER,'zone',target)
        validate(status()['timezone']==target)
        time.tzset()
        phase='offset'
        manual=datetime.datetime.fromtimestamp(now()-90).strftime('%Y-%m-%d %H:%M:%S')
        command(HELPER,'set',target,manual)
        old=now()-time.time()
        result['initial_error_s']=round(old,3)
        validate(87<old<94)
        command(HELPER,'zone',original)
        validate(status()['timezone']==original)
        result['zone_round_trip']=True
        phase='enable'
        command(HELPER,'on')
        validate(status()['automatic'])
        phase='dummy'
        command('nmcli','connection','add','type','dummy','ifname','clocklab0','con-name','ming-clock-lab',
                'ipv4.method','manual','ipv4.addresses',ADDRESS+'/24','ipv6.method','disabled',
                'connection.autoconnect','no')
        connected=time.monotonic()
        command('nmcli','connection','up','ming-clock-lab',timeout=30)
        validate(set(os.listdir('/sys/class/net'))=={'lo','clocklab0'})
        phase='synchronise'
        done=threading.Event()
        seen=[]
        with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as sock:
            sock.bind((ADDRESS,123))
            thread=threading.Thread(target=serve,args=(sock,now,done,seen),daemon=True)
            thread.start()
            try:
                while time.monotonic()-connected<61:
                    sample=status()
                    result.update(received=len(seen),state=sample['state'],network=sample['network'],
                                  zone_unchanged=sample['timezone']==original,source_local=sample['source']==ADDRESS)
                    if sample['synchronized'] and seen:
                        break
                    time.sleep(.55)
                elapsed=time.monotonic()-connected
                error=abs(now()-time.time())
                result.update(seconds=round(elapsed,2),final_error_s=round(error,3))
                validate(sample['synchronized'] and result['source_local'] and result['zone_unchanged']
                         and 0<len(seen) and elapsed<=60 and error<=2)
                phase='last_sync'
                saved=Path('/var/lib/ming-time27/last-sync')
                for _ in range(25):
                    if saved.is_file() and int(saved.read_text())==sample['last_sync']:
                        break
                    time.sleep(.25)
                validate(saved.is_file() and int(saved.read_text())==sample['last_sync'])
                result['last_sync_saved']=True
                phase='resume_hook'
                command('/usr/lib/systemd/system-sleep/90-ming-time-sync','post','suspend')
                validate(status()['synchronized'])
                result['resume_hook']=True
                result['passed']=True
            finally:
                done.set()
                thread.join(timeout=2)
    except Exception as exc:
        result.update(failure=phase,exception=type(exc).__name__,
                      lines=[f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename==__file__])
    RECORD.write_text(json.dumps(result))
    with open('/dev/ttyS0','w') as serial:
        serial.write('MING_CONTROLS_CLOCK='+('passed' if result['passed'] else 'failed')+'\n')


if __name__=='__main__':
    main()
