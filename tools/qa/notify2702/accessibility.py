"""Read only the exposed action metadata of our disposable GTK fixture."""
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
    assert os.environ["GTK_A11Y"] == "atspi" and which in ("bell","action")
    assert Path("/proc",str(parent),"cmdline").read_bytes().split(b"\0")[2].endswith(b"notify2702/session.py")
    spec=importlib.util.spec_from_file_location("installed_probe",Path(__file__).with_name("installed.py"))
    probe=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    bus=dbus.SessionBus()
    assert probe.owner(bus, bus.get_name_owner("org.freedesktop.Notifications")) == parent
    spi=dbus.bus.BusConnection(bus.get_object("org.a11y.Bus","/org/a11y/bus",introspect=False).GetAddress(
            dbus_interface="org.a11y.Bus", timeout=2))
    for attempt in range(6):
        try:
            button=probe.select(spi,parent,which=="bell","确认提醒")
            break
        except (RuntimeError,dbus.DBusException):
            if attempt==5:raise
            time.sleep(.22)
    actions=button.GetActions(timeout=2)
    assert len(actions)<20
    record=dict(frame=which,actions=[str(a[0])[:50] for a in actions],
                canonical=[str(button.GetName(i,timeout=2))[:50] for i in range(len(actions))])
    print(json.dumps(record,ensure_ascii=False),flush=True)
    Path("/frames",which+"-a11y.json").write_text(json.dumps(record,ensure_ascii=False,indent=2))


if __name__=="__main__":
    inspect(sys.argv[1],int(sys.argv[2]))
