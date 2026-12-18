#!/usr/bin/env python3
"""Disposable QA only: observe X11 events and allowed launch metadata, no settings."""
import ctypes as c, json, os, pathlib, select, sys, time
L=c.CDLL("libX11.so.6"); P=c.c_void_p; W=c.c_ulong; I=c.c_int; U=c.c_uint
def fn(name,ret,*args):
    f=getattr(L,name); f.restype=ret; f.argtypes=args; return f
open_d=fn("XOpenDisplay",P,c.c_char_p); d=open_d(None)
if not d: raise SystemExit("QA TRACE: X11 unavailable")
root=fn("XDefaultRootWindow",W,P)(d)
if fn("XScreenCount",I,P)(d)!=1: raise SystemExit("QA TRACE: expected one screen")
xselect=fn("XSelectInput",I,P,W,c.c_long); pending=fn("XPending",I,P); event=fn("XNextEvent",I,P,P)
geom=fn("XGetGeometry",I,P,W,c.POINTER(W),c.POINTER(I),c.POINTER(I),c.POINTER(U),c.POINTER(U),c.POINTER(U),c.POINTER(U))
ptr=fn("XQueryPointer",I,P,W,c.POINTER(W),c.POINTER(W),c.POINTER(I),c.POINTER(I),c.POINTER(I),c.POINTER(I),c.POINTER(U))
atom=fn("XInternAtom",W,P,c.c_char_p,I); owner=fn("XGetSelectionOwner",W,P,W)
fd=fn("XConnectionNumber",I,P)(d); sync=fn("XSync",I,P,I)
class Event(c.Structure):
    _fields_=[("type",I),("serial",W),("send_event",I),("display",P),("event",W),("window",W),("flag",I)]
class WindowClass(c.Structure):
    _fields_=[("res_name",P),("res_class",P)]
get_class=fn("XGetClassHint",I,P,W,c.POINTER(WindowClass)); free=fn("XFree",I,P)
class XErr(c.Structure):
    _fields_=[("type",I),("display",P),("resourceid",W),("serial",W),("error_code",c.c_ubyte),("request_code",c.c_ubyte),("minor_code",c.c_ubyte)]
ErrHandler=c.CFUNCTYPE(I,P,c.POINTER(XErr))
@ErrHandler
def on_error(_disp,_error):
    return 0 # stale XID must not terminate only the bounded QA recorder
fn("XSetErrorHandler",P,ErrHandler)(on_error)
os.umask(0o077)
trace=pathlib.Path.home()/".cache"/"ming-map-qa.jsonl"
trace.parent.mkdir(parents=True,exist_ok=True)
if trace.exists(): raise SystemExit("QA TRACE: trace already exists")
def emit(kind,**vals):
    print(json.dumps(dict(kind=kind,t_ns=time.monotonic_ns(),epoch_ns=time.time_ns(),**vals)),file=log,flush=True)
    os.fsync(log.fileno())
if os.fork():
    for _ in range(60):
        if trace.is_file() and trace.stat().st_size:
            print("MING TRACE READY",flush=True);sys.exit(0)
        time.sleep(.05)
    raise SystemExit("QA TRACE: recorder did not initialize")
os.setsid()
null=os.open(os.devnull,os.O_RDWR)
for n in (0,1,2): os.dup2(null,n)
log=trace.open("x",encoding="utf-8")
xselect(d,root,1<<19);sync(d,0)
comp=owner(d,atom(d,b"_NET_WM_CM_S0",0))
emit("ready",root=hex(root),compositor=bool(comp),uid=os.getuid())
buf=(c.c_long*24)()
button=False
deadline=time.monotonic()+120
while time.monotonic()<deadline:
    while pending(d):
        event(d,c.byref(buf)); ev=Event.from_buffer(buf)
        if ev.type not in (18,19,21):continue
        rw=W(); x=I(); y=I(); w=U(); h=U(); bw=U(); depth=U()
        ok=geom(d,ev.window,c.byref(rw),c.byref(x),c.byref(y),c.byref(w),c.byref(h),c.byref(bw),c.byref(depth))
        allowed_class=None
        if ok:
            wc=WindowClass()
            if get_class(d,ev.window,c.byref(wc)):
                fields=[c.string_at(p).decode("utf-8","replace") for p in (wc.res_name,wc.res_class) if p]
                if any("ming" in v.lower() or "store" in v.lower() for v in fields):
                    allowed_class=fields
                for p in (wc.res_name,wc.res_class):
                    if p: free(p)
        emit({18:"unmap",19:"map",21:"reparent"}[ev.type],xid=hex(ev.window),override=bool(ev.flag) if ev.type in (18,19) else None,geo=[x.value,y.value,w.value,h.value,depth.value] if ok else None,app_class=allowed_class)
    rr=W();child=W();x=I();y=I();wx=I();wy=I();mask=U()
    if ptr(d,root,c.byref(rr),c.byref(child),c.byref(x),c.byref(y),c.byref(wx),c.byref(wy),c.byref(mask)):
        current=bool(mask.value & (1<<8))
        if current!=button:
            button=current;emit("button1",down=button,x=x.value,y=y.value)
    select.select([fd],[],[],.005)
emit("finished")
