"""Exercise layout and selection in an Xvfb container with no installation path."""
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import subprocess
import sys
import time

import gi
gi.require_version('Gtk','4.0')
gi.require_version('Adw','1')
gi.require_version('GdkX11','4.0')
from gi.repository import Adw,Gtk,Gdk,GLib,GdkX11


def require(value, message):
    if not value:
        raise RuntimeError(message)


def settle(seconds=.4):
    stop=time.monotonic()+seconds
    while time.monotonic()<stop:
        GLib.MainContext.default().iteration(False)
        time.sleep(.003)


def widgets(parent):
    yield parent
    item=parent.get_first_child()
    while item:
        yield from widgets(item)
        item=item.get_next_sibling()


def label(widget):
    return ' '.join(w.get_text() for w in widgets(widget) if isinstance(w,Gtk.Label))


def geom(widget,parent):
    ok,bounds=widget.compute_bounds(parent)
    require(ok,'widget geometry unavailable')
    return [round(x) for x in (bounds.get_x(),bounds.get_y(),bounds.get_width(),bounds.get_height())]


def main():
    require(sys.flags.isolated and Path('/.dockerenv').is_file() and os.getuid()==os.geteuid()!=0
            and pwd.getpwuid(os.getuid()).pw_name=='mingpreview' and os.getenv('MING_PRIVATE_PREVIEW')=='1'
            and Path.home()==Path('/home/mingpreview') and not Path('/usr/local/sbin/ming-live-install').exists()
            and not Path('/usr/bin/calamares').exists() and not Path('/usr/bin/pkexec').exists(),
            'private visual preview only')
    ns=runpy.run_path(str(Path(__file__).resolve().parents[2]/'assets/ming_install27.py'))
    Adw.init()
    app=Adw.Application(application_id='os.ming.InstallPreview')
    app.register(None)
    screen=Gdk.Display.get_default().get_monitors().get_item(0).get_geometry()
    root=Path.home()/'proof'
    name=f'{screen.width}x{screen.height}'
    original_hook=sys.excepthook
    problems=[]
    def on_error(kind,value,tb):
        problems.append(kind.__name__)
        original_hook(kind,value,tb)
    sys.excepthook=on_error
    ns['activate'](app)
    settle(1)
    window=app.get_active_window()
    require(window and window.get_mapped(),'window missing')
    def shot(suffix):
        subprocess.run(['scrot',str(root/(name+'-'+suffix+'.png'))],timeout=5,check=True)
    shot('welcome')
    xid=window.get_surface().get_xid()
    info=subprocess.check_output(['xdotool','getwindowgeometry','--shell',str(xid)],
                                 timeout=5,universal_newlines=True)
    g={k:int(v) for k,v in re.findall(r'^(X|Y|WIDTH|HEIGHT)=(-?\d+)$',info,re.M)}
    checks=[w for w in widgets(window) if isinstance(w,Gtk.CheckButton)]
    buttons=[w for w in widgets(window) if isinstance(w,Gtk.Button)]
    next_button,=[w for w in buttons if '选择安装位置' in label(w)]
    trial,=[w for w in buttons if '继续试用' in label(w)]
    require(len(checks)==2 and not any(w.get_active() for w in checks)
            and not next_button.get_sensitive() and trial.get_sensitive(),'unsafe default')
    report=dict(name=name,window=g,choices=[geom(w,window) for w in checks],
                accept=geom(next_button,window),trial=geom(trial,window),safe_default=True)
    disks, = [w for w in widgets(window) if isinstance(w, Gtk.MenuButton)
              and w.get_label() == '查看磁盘']
    report['disk_control'] = geom(disks, window)
    disks.popup()
    settle(.5)
    require('无法读取磁盘信息' in label(disks.get_popover()), 'unexpected inventory without tools')
    shot('disk-unavailable')
    disks.popdown()
    settle(.25)
    require(not any(item.get_active() for item in checks) and not next_button.get_sensitive(),
            'reading the disk list must never select a target')
    checks[0].set_active(True)
    settle()
    require(checks[0].get_active() and not checks[1].get_active() and next_button.get_sensitive(),'choice A')
    shot('preserve')
    checks[1].set_active(True)
    settle()
    require(checks[1].get_active() and not checks[0].get_active() and next_button.get_sensitive(),'choice B')
    shot('erase')
    report.update(exclusive=True,backend_invoked=False,errors=problems)
    (root/(name+'.json')).write_text(json.dumps(report,indent=2))
    print('Installer',report,flush=True)
    require(not problems,'GTK callbacks')
    require(0<=g['X']<=screen.width-g['WIDTH'] and 0<=g['Y']<=screen.height-g['HEIGHT'],'outside display')
    require(abs(2*g['X']+g['WIDTH']-screen.width)<16,'not centered on display')
    if screen.width>=980:
        for x,y,width,height in report['choices']+[report['accept'],report['trial']]:
            require(x>=0 and y>=0 and x+width<=g['WIDTH']+1 and y+height<=g['HEIGHT']+1,
                    'unreachable control')
    if name=='1280x800':
        # Run the same read-only identification as the physical-size virtual
        # machine checks, without a dispatcher or installation binary.
        from PIL import Image
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'vm27'))
        from installer_view import location,mode
        for stage,target in [('welcome','empty'),('preserve','preserve'),('erase','clean')]:
            with Image.open(root/(name+'-'+stage+'.png')) as frame:
                im=frame.convert('RGB')
                if stage=='welcome':
                    origin=location(im)
                require(mode(im,origin)==target,'wizard readback '+stage)
        report['identified']=True
        (root/(name+'.json')).write_text(json.dumps(report,indent=2))
    # Close the trial only. Never start an installer, even in the preview.
    trial.emit('clicked')
    settle()
    require(not window.get_visible(),'trial did not close view')


if __name__=='__main__':
    main()
