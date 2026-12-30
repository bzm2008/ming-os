"""Observe the QEMU client on its own private Xvfb during accelerated scanout."""
import json
import os
from pathlib import Path
import re
import stat
import time

from PIL import Image


def require(value, reason):
    if not value:
        raise RuntimeError(reason)


def permitted_output(work, filename, phase=None):
    dest = Path(filename)
    if dest.parent == work and dest.name in ('frame.ppm', 'performance.ppm', 'check.ppm', 'interaction.ppm', 'observed.ppm'):
        require(not dest.is_symlink() and dest.resolve() == dest and
                (not dest.exists() or (dest.stat().st_uid == os.geteuid() and
                 stat.S_ISREG(dest.stat().st_mode) and dest.stat().st_nlink == 1)), 'unsafe frame location')
        return dest
    prefix = '/proc/'+str(os.getpid())+'/fd/'
    require(str(dest).startswith(prefix) and str(dest)[len(prefix):].isdecimal(), 'unexpected virtual scanout')
    fd = int(str(dest)[len(prefix):])
    info = os.fstat(fd)
    # With VirGL, QMP can have no software surface. Keep login observations
    # in the caller's fresh anonymous buffer, never in a frame artifact.
    target = os.readlink(dest)
    allowed = target in ('/memfd:fixture-selection (deleted)', '/memfd:fixture-review (deleted)')
    if target == '/memfd:owner-preinput (deleted)':
        allowed = (phase in ('installed', 'compat-hardware') and info.st_size == 0
                   and not os.get_inheritable(fd))
    require(allowed and stat.S_ISREG(info.st_mode) and info.st_nlink == 0 and info.st_uid == os.geteuid(),
            'unrecognized volatile fixture')
    return dest


def read_window(child):
    # Never use a forwarded X server. This module is only staged in a
    # networkless, unprivileged container with its own fresh Xauthority.
    from Xlib import X, Xatom, display, error
    uid = os.geteuid()
    require(uid != 0 and Path('/.dockerenv').is_file()
            and re.fullmatch(':[0-9]{1,5}', os.environ.get('DISPLAY',''))
            and os.environ.get('GDK_BACKEND') == 'x11' and os.environ.get('LIBGL_ALWAYS_SOFTWARE') == '1'
            and os.environ.get('SDL_VIDEODRIVER')=='x11' and os.environ.get('MING_GL_ISOLATED') == '1', 'display is not isolated')
    process = Path('/proc', str(child.pid))
    require(child.poll() is None and process.stat().st_uid == uid
            and (process/'exe').resolve().name == 'qemu-system-x86_64'
            and 'virtio-vga-gl,id=minglivegpu,xres=1280,yres=800' in child.args,
            'unrelated virtual machine')
    conn = display.Display()
    try:
        screen = conn.screen()
        root = screen.root
        require((screen.width_in_pixels,screen.height_in_pixels,screen.root_depth)==(1280,800,24),
                'unexpected Xvfb screen')
        matches = []
        for item in root.query_tree().children:
            try:
                if item.get_attributes().map_state!=X.IsViewable:
                    continue
                geo = item.get_geometry()
                if geo.width<360 or geo.height<130:
                    continue
                actor=item.get_full_property(conn.intern_atom('_NET_WM_PID'),Xatom.CARDINAL)
                require(actor and list(actor.value)==[child.pid], 'foreign window on isolated screen')
                at=root.translate_coords(item,0,0)
                matches.append((item,at.x,at.y,geo.width,geo.height))
            except error.BadWindow:
                continue
        if len(matches)!=1:
            return None
        item,x,y,w,h=matches[0]
        # No WM is running on this private Xvfb. Prevent the dynamic
        # virtio display from following transient firmware sizes.
        # Resize the actual QEMU client, never scale captured pixels.
        if (x,y,w,h)!=(0,0,1280,800):
            item.configure(x=0,y=0,width=1280,height=800,border_width=0)
            conn.sync()
            return None
        # Read only the unscaled client, including the actual front buffer.
        # Guest input paths separately enforce display size and UI identity.
        capture=root.get_image(x,y,w,h,X.ZPixmap,0xffffffff)
        require(capture is not None and len(capture.data)==4*w*h and child.poll() is None,
                'guest frame not available')
        return Image.frombytes('RGB',(w,h),capture.data,'raw','BGRX')
    finally:
        conn.close()


def ready_window(child):
    end=time.monotonic()+12
    consecutive=0
    while time.monotonic()<end:
        visible=read_window(child)
        if visible is not None and visible.size==(1280,800):
            consecutive+=1
            if consecutive>=2:
                return
        else:
            consecutive=0
        time.sleep(.24)
    raise RuntimeError('QEMU client did not retain 1280x800 geometry')


def present(vm, filename):
    phase=getattr(vm,'virgl_phase',None)
    require(phase in ('live','installed','compat-hardware') and vm.compat_check in ('amd-fx','amd-piledriver')
            and vm.work.parent==Path('/tmp') and vm.work.resolve()==vm.work
            and vm.disk==vm.work/'disposable.qcow2' and os.environ.get('GITHUB_ACTIONS')=='true',
            'unexpected isolated scanout state')
    dest=permitted_output(vm.work,filename,phase)
    deadline=time.monotonic()+12
    while time.monotonic()<deadline:
        image=read_window(vm.proc)
        if image is not None:
            image.save(dest,format='PPM')
            witness=vm.out/('compat-'+phase+'-scanout.json')
            if not witness.exists() or image.size==(1280,800):
                witness.write_text(json.dumps(dict(phase=phase,window_owner_checked=True,isolated_xvfb=True,
                                      visible_client=list(image.size),emulated_gpu=True)))
            return {}
        time.sleep(.15)
    raise RuntimeError('no unique active QEMU display in the isolated X server')
