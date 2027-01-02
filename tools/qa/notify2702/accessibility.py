"""Exercise localized controls in the disposable GTK fixture, never on a real desktop."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import time


def inspect(which, parent):
    import dbus
    assert os.geteuid()!=0 and Path("/.dockerenv").exists() and os.getppid()==parent
    assert os.environ["MING_DISPOSABLE_X11"] == os.environ["MING_ATSPI_PROBE"] == "1"
    assert os.environ["GTK_A11Y"] == "atspi" and which in ("bell","action","dnd")
    assert Path("/proc",str(parent),"cmdline").read_bytes().split(b"\0")[2].endswith(b"notify2702/session.py")
    spec=importlib.util.spec_from_file_location("installed_probe",Path(__file__).with_name("installed.py"))
    probe=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    bus=dbus.SessionBus()
    assert probe.owner(bus, bus.get_name_owner("org.freedesktop.Notifications")) == parent
    spi=dbus.bus.BusConnection(bus.get_object("org.a11y.Bus","/org/a11y/bus",introspect=False).GetAddress(
            dbus_interface="org.a11y.Bus", timeout=2))
    if which == "dnd":
        from Xlib import X
        from Xlib.display import Display
        import runpy
        cls = runpy.run_path(str(Path(__file__).with_name("policy_installed.py")))["Desktop"]
        # Reuse the actual control lookup only. The full installed-session
        # guard and lock tests must never run against this component harness.
        control = object.__new__(cls)
        control.spi,control.pid,control.dbus,control.X = spi,parent,dbus,X
        control.display, control.audit = Display(), []
        try:
            for old,new in (("已关闭","已开启"),("已开启","已关闭")):
                control.toggle_dnd(old,new)
                Path("/frames/dnd-a11y.json").write_text(json.dumps(control.audit,indent=2))
        except Exception:
            print('accessible GTK buttons',[(r,n[:50],d[:50]) for _,r,n,d in control.nodes()
                  if r in ('button','push button','toggle button')],flush=True)
            raise
        finally:
            control.display.close()
        return
    for attempt in range(6):
        try:
            button=probe.select(spi,parent,which=="bell","确认提醒")
            break
        except (RuntimeError,dbus.DBusException):
            if attempt==5:raise
            time.sleep(.22)
    action=dbus.Interface(button,"org.a11y.atspi.Action")
    actions=action.GetActions(timeout=2)
    assert len(actions)<20
    record=dict(frame=which,actions=[str(a[0])[:50] for a in actions],
                canonical=[str(action.GetName(i,timeout=2))[:50] for i in range(len(actions))])
    record["press"]=[]
    probe.press(button,parent,record["press"])
    print(json.dumps(record,ensure_ascii=False),flush=True)
    Path("/frames",which+"-a11y.json").write_text(json.dumps(record,ensure_ascii=False,indent=2))


if __name__=="__main__":
    inspect(sys.argv[1],int(sys.argv[2]))
