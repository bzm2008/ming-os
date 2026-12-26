"""Inspect only synthetic Firefox geometry in our disconnected, disposable CI VM.

The boot hook is installed on the test disk after shutdown, never on the ISO.
No page title, arbitrary command line, address, text input or user content leaves it.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

MARKER='/usr/lib/ming-os/display-observation.py'
LOG='/home/mingtester/.cache/ming-guest-display.jsonl'
UNIT='''[Desktop Entry]
Name=Isolated display observation
Type=Application
OnlyShowIn=Ming;
Exec=/usr/bin/python3 -IB /usr/lib/ming-os/display-observation.py
'''


def prepare(vm):
    from update_fixture import appliance
    assert vm.interaction_check and os.environ['CI']=='true'
    with appliance(vm,False) as (g,build):
        assert not g.exists(MARKER) and not g.exists(LOG)
        g.write(MARKER,Path(__file__).read_bytes())
        g.write('/etc/xdg/autostart/ming-qa-window.desktop',UNIT.encode())


def collect(vm):
    from update_fixture import appliance
    if vm.proc.poll() is None:
        vm.call('system_powerdown')
        vm.proc.wait(timeout=125)
    with appliance(vm,True) as (g,_):
        if not g.is_file(LOG):
            raise RuntimeError('missing display observations')
        assert g.realpath(LOG)==LOG and g.filesize(LOG)<131072
        records=[json.loads(s) for s in g.read_file(LOG).splitlines()]
        assert len(records)<=110
        (vm.out/'interaction-diagnostics.json').write_text(json.dumps(records,indent=2))


def cmd(*args):
    p=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                     env=dict(os.environ, LC_ALL='C', LANGUAGE='C'),timeout=3,universal_newlines=True,
                     errors='replace')
    return p.stdout


def ints(text):
    return [int(x) for x in re.findall(r'(?<![0-9A-Za-z_])-?\d+',text)][:12]


def geometry(xid):
    data=cmd('xwininfo','-id',xid,'-tree','-stats')
    parent=re.search(r'Parent window id: (0x[a-f0-9]+)',data)
    result={}
    for name,tag in [('Absolute upper-left X','x'),('Absolute upper-left Y','y'),
                     ('Relative upper-left X','rx'),('Relative upper-left Y','ry'),
                     ('Width','w'),('Height','h'),('Depth','d'),('Border width','border')]:
        match=re.search(name+r':\s+(-?\d+)',data)
        if match:
            result[tag]=int(match[1])
    result['override']='Override Redirect State: yes' in data
    result['visible']='Map State: IsViewable' in data
    if parent:
        result['parent']=parent[1]
    return result


def preview(xid):
    sys.path.insert(0,'/usr/lib/ming-os')
    from ming_shell import x11, window_preview
    lib=x11._load_xlib()
    display=lib.XOpenDisplay(None)
    if not display:
        return {}
    try:
        reader=window_preview.WindowPreview(lib,display)
        result=reader.read(int(xid,16),(180,120))
        if result:
            w,h,data=result
            # Aggregate synthetic, local start-page pixels only.
            return dict(w=w,h=h,mean=round(sum(data)/len(data),1),
                        bottom=round(sum(data[-3*w:])/(3*w),1))
        return {}
    finally:
        lib.XCloseDisplay(display)


def record():
    root=cmd('xprop','-root','_NET_ACTIVE_WINDOW','_NET_CLIENT_LIST_STACKING','_NET_WORKAREA')
    active=re.search(r'_NET_ACTIVE_WINDOW[^\n]+?(0x[a-f0-9]+)',root)
    if not active or active[1]=='0x0':
        return {}
    xid=active[1]
    props=cmd('xprop','-id',xid,'WM_CLASS','_NET_WM_STATE','_NET_FRAME_EXTENTS',
              'WM_NORMAL_HINTS','WM_TRANSIENT_FOR')
    if 'firefox' not in props.lower():
        return {}
    result=dict(active=xid,client=geometry(xid),stack=re.findall(r'0x[a-f0-9]+',root)[:22],
                fullscreen='_NET_WM_STATE_FULLSCREEN' in props,focused='_NET_WM_STATE_FOCUSED' in props,
                maximized='_NET_WM_STATE_MAXIMIZED' in props)
    for label,raw in [('workarea',root),('hints',props)]:
        result[label]=ints(raw)
    parent=result['client'].get('parent')
    if parent and parent!='0x0':
        result['parent']=geometry(parent)
    lines=cmd('xwininfo','-root','-children').splitlines()
    children=[]
    for line in lines:
        match=re.match(r'\s*(0x[0-9a-f]+) .*?\s+(\d+)x(\d+)([+-]\d+)([+-]\d+)',line)
        if match and int(match[2])*int(match[3])>=3500:
            flag='firefox' if 'firefox' in line.lower() else 'shell' if 'ming-shell' in line.lower() else 'other'
            children.append([match[1],flag,*map(int,match.groups()[1:])])
    result['children']=children[:18]
    try:
        result['app_pixmap']=preview(xid)
    except Exception:
        result['app_pixmap']=None
    return result


def main():
    if (os.getuid()<1000 or os.getenv('HOME')!='/home/mingtester'
        or Path('/sys/class/dmi/id/product_name').read_text().strip()!='MingQADisplay'
        or Path('/sys/class/dmi/id/sys_vendor').read_text().strip()!='QEMU'
        or Path('/run/live/medium').exists() or set(os.listdir('/sys/class/net'))!={'lo'}
        or json.loads(Path('/etc/ming-os-build.json').read_text())['release_eligible'] is not False):
        return
    os.umask(0o077)
    start=time.monotonic()
    with open(LOG,'x') as fp:
        for _ in range(100):
            try:
                sample=record()
            except Exception as exc:
                sample={'error':type(exc).__name__}
            if sample:
                sample['elapsed']=round(time.monotonic()-start,1)
                fp.write(json.dumps(sample)+'\n')
                fp.flush()
            time.sleep(.60)


if __name__=='__main__':
    main()
