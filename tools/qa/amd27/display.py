"""Bounded display capability check. No OS image, guest disks, network or user data."""
import subprocess, json, time, os
from pathlib import Path
from PIL import Image

assert __debug__ and os.geteuid()!=0 and os.environ['DISPLAY'].startswith(':')
assert os.environ['GDK_BACKEND']=='x11' and os.environ['LIBGL_ALWAYS_SOFTWARE']=='1'
report_root=Path('/report')
assert (report_root.is_dir() and report_root.stat().st_uid==os.geteuid()
        and set(x.name for x in report_root.iterdir())<={'control.json'}
        and not Path('/dev/kvm').exists() and not Path('/media/build.json').exists())
result=dict(guest_installed=False,iso=False,disks=0,network=False,production=False,steps=[])
def note(phase):
    result['steps'].append(phase)
    Path('/report/display.json').write_text(json.dumps(result,indent=2))
    print(phase,flush=True)
note('display-ready')
renderer=subprocess.check_output(['glxinfo','-B'],timeout=12,stderr=subprocess.DEVNULL).lower()
assert b'llvmpipe' in renderer
note('host-llvmpipe')
cmd=['qemu-system-x86_64','-no-user-config','-machine','q35,accel=tcg','-cpu','Opteron_G4-v1,svm=off,fma4=off,xop=off,xsaveopt=on',
     '-smp','2','-m','384','-nic','none','-serial','none','-nodefaults','-no-reboot','-vga','none',
     '-display',('sdl,gl=on,full-screen=on,window-close=off' if os.environ.get('MING_GL_ISOLATED')=='1'
                 else 'gtk,gl=on,show-menubar=off,zoom-to-fit=off'),'-device','virtio-vga-gl,id=minglivegpu,xres=1280,yres=800',
     '-monitor','none','-qmp','stdio']
p=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE)
def q(command,**args):
    p.stdin.write(json.dumps({'execute':command,'arguments':args}).encode()+b'\n')
    p.stdin.flush()
    for _ in range(20):
        reply=json.loads(p.stdout.readline())
        assert 'error' not in reply
        if 'return' in reply:return reply['return']
    raise RuntimeError
try:
    assert 'QMP' in json.loads(p.stdout.readline())
    q('qmp_capabilities')
    assert q('query-kvm')['enabled'] is False and not any(d.get('inserted') for d in q('query-block'))
    assert [x['type'] for x in q('qom-list',path='/machine/peripheral') if x['name']=='minglivegpu']==['child<virtio-vga-gl>']
    note('emulated-gpu-confirmed')
    for _ in range(24):
        time.sleep(.75)
        q('screendump',filename='/tmp/firmware.ppm')
        with Image.open('/tmp/firmware.ppm') as im:
            if max(im.size)>=640 and im.convert('L').getextrema()[1]>80:
                result['frame']=im.size
                break
    assert 'frame' in result
    note('firmware-frame')
    if os.environ.get('MING_GL_ISOLATED')=='1':
        import sys
        sys.path.insert(0,'/console')
        from isolated_display import read_window, ready_window
        ready_window(p)
        for _ in range(15):
            frame=read_window(p)
            if frame is not None and frame.convert('L').getextrema()[1]>80:
                result['isolated_display']=frame.size
                break
            time.sleep(.4)
        assert result.get('isolated_display')==(1280,800)
        note('isolated-window')
finally:
    p.terminate()
    try:p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait(timeout=3)
note('preflight-complete')
