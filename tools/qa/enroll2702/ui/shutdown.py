"""Test a real FD handoff on a private, process-local test bus only."""
import os
import socket
from pathlib import Path
import sys
import time


def test():
    assert os.getuid() != 0 and os.getuid()==os.geteuid() and Path('/.dockerenv').is_file()
    assert [i for _,i in socket.if_nameindex()]==['lo'] and not Path('/run/dbus/system_bus_socket').exists()
    assert not os.environ.get('DBUS_SYSTEM_BUS_ADDRESS') and not os.getenv("DISPLAY")
    address = os.environ["DBUS_SESSION_BUS_ADDRESS"]
    assert address.startswith(("unix:path=/tmp/","unix:abstract=/tmp/"))
    os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = address
    sys.path.insert(0, "/code/desktop/shell")
    from gi.repository import Gio,GLib
    from ming_shell.shutdown_delay import ShutdownDelay, SERVICE, PATH, INTERFACE
    info=Gio.DBusNodeInfo.new_for_xml('''<node><interface name="org.freedesktop.login1.Manager">
          <method name="Inhibit"><arg type="s" direction="in"/><arg type="s" direction="in"/>
          <arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="h" direction="out"/></method>
          <signal name="PrepareForShutdown"><arg type="b"/></signal>
          </interface></node>''').interfaces[0]
    ctx=GLib.MainContext.default()
    def wait(until):
        end=time.monotonic()+4
        while not until():
            assert time.monotonic()<end
            if not ctx.iteration(False):
                time.sleep(.005)
    bus=Gio.bus_get_sync(Gio.BusType.SESSION,None)
    assert bus.call_sync('org.freedesktop.DBus','/org/freedesktop/DBus','org.freedesktop.DBus',
        'RequestName',GLib.Variant('(su)',(SERVICE,4)),GLib.VariantType.new('(u)'),
        Gio.DBusCallFlags.NONE,2000,None).unpack()==(1,)
    r,w=os.pipe2(os.O_CLOEXEC|os.O_NONBLOCK)
    def inhibit(c,peer,path,iface,method,params,call):
        assert path==PATH and iface==INTERFACE and method=="Inhibit"
        what,_,_,how=params.unpack()
        assert what=="shutdown" and how=="delay"
        handles=Gio.UnixFDList.new()
        which=handles.append(w)
        os.close(w)
        call.return_value_with_unix_fd_list(GLib.Variant("(h)",(which,)),handles)
    registered=bus.register_object(PATH,info,inhibit,None,None)
    calls=[]
    class App:
        def quit(self):
            calls.append('quit')
    guard=ShutdownDelay(App(),Gio,GLib,lambda _:None,calls.append)
    guard.start()
    wait(lambda:'delay-acquired' in calls)
    for state in (False,True):
        bus.emit_signal(None,PATH,INTERFACE,"PrepareForShutdown",GLib.Variant("(b)",(state,)))
        bus.flush_sync(None)
        if state:
            wait(lambda:'quit' in calls)
        else:
            deadline=time.monotonic()+.3
            wait(lambda:time.monotonic()>=deadline)
            assert "quit" not in calls
    assert calls==["delay-acquired","delay-prepare","quit"]
    try:
        os.read(r,1)
        raise AssertionError("inhibitor released before application exit")
    except BlockingIOError:
        pass
    guard.close()
    def closed():
        try:
            return os.read(r,1)==b''
        except BlockingIOError:
            return False
    wait(closed)
    os.close(r)
    bus.unregister_object(registered)
    print('PASS private Gio Unix FD, cancel, prepare, application exit and timely release')


if __name__ == '__main__':
    test()
