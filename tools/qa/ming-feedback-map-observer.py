from Xlib import X, display
from PIL import Image
from pathlib import Path
import time,sys,hashlib
out=Path(sys.argv[1]); d=display.Display(); root=d.screen().root
root.change_attributes(event_mask=X.SubstructureNotifyMask)
d.sync()
(out/'observer.ready').touch()
deadline=time.monotonic()+11
old=None; previous=None; n=0
while time.monotonic()<deadline:
    t=time.monotonic()
    while d.pending_events():
        e=d.next_event()
        if e.type in (X.MapNotify,X.UnmapNotify):
            print(f'event\t{time.monotonic():.7f}\t{e.type}\t{e.window.id:#x}\t{getattr(e,"override_redirect",None)}',flush=True)
    raw=root.get_image(480,72,320,76,X.ZPixmap,0xffffffff).data
    end=time.monotonic()
    h=hashlib.sha256(raw).hexdigest()
    pix=tuple(raw[(38*320+160)*4:(38*320+160)*4+3][::-1])
    print(f'roi\t{t:.7f}\t{end:.7f}\t{h}\t{pix}',flush=True)
    if h!=old and (n<16 or pix==(0,0,0)):
        im=Image.frombytes('RGB',(320,76),raw,'raw','BGRX')
        im.save(out/f'roi-{n:03d}-{t:.7f}.png')
        n+=1
    old=h
    time.sleep(max(0.,.015-(time.monotonic()-t)))
