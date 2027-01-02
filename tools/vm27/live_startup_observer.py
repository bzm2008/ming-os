"""Classify an explicit launcher failure on a blank RC2 test VM before any user form."""
import hashlib
import json
from pathlib import Path
import re
import time

from installer_view import mode
from interaction_gui import move
from performance_beta2 import frame
from update_fixture import identity, require
from update_gui import ocr

# Only non-interactive regions from the two *failed*, empty live installations.
ERROR = '698db506a8bad8c342f2efa4ae0e96fc251d2dda70d8b9807b8da102de2a64c9'
NEXT = '8ddd838f43eea839876e7e59ff9a32221151d4e49ded6e22353bd9bf75ab466e'
TERMINAL = '2c7d795fbc5a1a6420d7804f097d4454bae76a5d4ed0f7bf865242c57f7674b3'


def matches(image, rect, expected):
    return hashlib.sha256(image.crop(rect).convert('RGB').tobytes()).hexdigest() == expected


def failure_origin(image):
    # The live wizard can be centered in the screen or above the Dock
    # strut. Require both original pixel signatures and the same selected
    # card; never use these points on an unknown or shifted page.
    if image.size!=(1280,800):
        return None
    found=[]
    for x,y in ((170,96),(170,58)):
        if (matches(image,(x+277,y+485,x+523,y+509),ERROR) and
                matches(image,(x+764,y+529,x+900,y+566),NEXT) and mode(image,(x,y))=='clean'):
            found.append((x,y))
    return found[0] if len(found)==1 else None


def failed(image):
    return failure_origin(image) is not None


def diagnostic(vm, state):
    # A failure is terminal. Never advance the installation from here.
    # Check only the disposable Live user's own readable installer output.
    # No sudo, privilege challenge, keyboard automation of a password field,
    # credential, terminal screenshot, log line or guest-controlled string.
    state['terminal_checked'] = False
    if not matches(frame(vm),(718,738,750,770),TERMINAL):
        return
    vm.click(734,754)
    end=time.monotonic()+35
    while time.monotonic()<end:
        time.sleep(1)
        current=frame(vm)
        text=ocr(current,(12,8,1268,710),'eng',11,2).lower()
        if ('minglive' in text and 'password' not in text and not failed(current)):
            break
    else:
        return
    state['terminal_checked']=True
    names={'/':'slash',' ':'spc','-':'minus','.':'dot'}
    for character in 'tail /run/ming-installer/calamares.log':
        vm.key(names.get(character,character))
    vm.key('ret')
    time.sleep(3)
    current=frame(vm)
    observed=' '.join(ocr(current,(24,34,1256,695),lang,6,2).lower() for lang in ('eng','chi_sim+eng'))
    keys={'permission':r'permissiondenied|权限不够|权限不足|拒绝访问','missing':r'nosuchfile|没有那个文件|没有那个|不存在',
          'display':r'display|xcb|qt.qpa','module':r'module|plugin|模块|插件','configuration':r'config|配置|yaml',
          'assertion':r'assert|fatal|exception','partition':r'partition|parted|分区','storage':r'device|disk|磁盘',
          'runtime':r'core|fault|signal|illegal|instruction|段错误|致命|非法指令','timeout':r'timedout|timeout|超时',
          'policy':r'polkit|pkexec','qt':r'qt[0-9]|qml','library':r'library|sharedobject','init':r'initializ|starting|loading',
          'warning':r'warn|警告','error':r'error|错误','backend':r'kpmcore|libparted|udisks'}
    state['classifications']=[k for k,regex in keys.items() if re.search(regex,observed)]


def observe(vm):
    if getattr(vm,'compat_check',None) not in ('amd-fx','amd-piledriver'):
        return
    build=identity(vm)
    media=json.loads((vm.out/'live-media.json').read_text())
    wizard=json.loads((vm.out/'wizard.json').read_text())
    require(build['version'] in ('27.0.0-rc.3', '27.0.0') and media['phase']=='live'
            and media['network']=='none' and vm.disk==vm.work/'disposable.qcow2'
            and vm.work.parent==Path('/tmp') and len(media['drives'])==2
            and [d['name'] for d in media['drives'] if not d['readonly']]==['disposable.qcow2']
            and wizard['chosen']=='clean' and wizard['default']=='empty' and wizard['blank_disk_only']
            and not (vm.out/'account.png').exists(), 'unexpected Live observation')
    move(vm,1211,681)
    state={'build_id':build['build_id'],'profile':vm.compat_check,'explicit_failure':False,'retried':False}
    result=vm.out/'compat-live-startup.json'
    def note():
        result.write_text(json.dumps(state,indent=2))
    # A slow Calamares launch need not trigger any further action.
    for attempt in range(2):
        end=time.monotonic()+64
        while time.monotonic()<end:
            time.sleep(2)
            im=frame(vm)
            point=failure_origin(im)
            if point:
                time.sleep(1)
                if failure_origin(frame(vm))==point:
                    require(list(point)==wizard['origin'],'unexpected change of wizard origin')
                    state['confirmed_origin']=list(point)
                    im.save(vm.out/('compat-failed-mode-'+str(attempt)+'.png'))
                    break
            elif '/dev/vda' in ocr(im,(80,54,1196,688),'eng',11,1):
                note()
                return
        else:
            note()
            return
        state['explicit_failure']=True
        note()
        if not attempt:
            time.sleep(18)
            if failure_origin(frame(vm))!=point:
                return
            # This is the non-destructive "Choose installation location"
            # action on the same wizard. No target has been confirmed.
            state['retried']=True
            note()
            vm.click(point[0]+828,point[1]+548)
            move(vm,1211,681)
        else:
            state['second_failure']=True
            note()
            try:
                diagnostic(vm,state)
            finally:
                note()
            raise RuntimeError('Live installer exited twice before a destination was selected')
