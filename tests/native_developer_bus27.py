"""Drive actual D-Bus marshalling with disposable fake auth and session only.

Run only as a test user in a new private bus. Never run a host action.
"""
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace

assert (sys.platform == "linux" and os.getuid() != 0 and
        os.environ.get("MING_TEST_PRIVATE_BUS") == "yes" and
        os.environ.get("DBUS_SESSION_BUS_ADDRESS", "").startswith("unix:path=/tmp/"))
from gi.repository import Gio, GLib
from test_developer_broker27 import broker, SESSION, LOCAL

V = GLib.Variant
new_connection = lambda: Gio.DBusConnection.new_for_address_sync(
    os.environ["DBUS_SESSION_BUS_ADDRESS"],
    Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
    None, None)
system, client, auth = new_connection(), new_connection(), new_connection()
service = broker.Broker(system, GLib.MainLoop())
authxml = Gio.DBusNodeInfo.new_for_xml("""<node><interface name="org.freedesktop.PolicyKit1.Authority">
 <method name="CheckAuthorization">
  <arg direction="in" type="(sa{sv})"/><arg direction="in" type="s"/><arg direction="in" type="a{ss}"/>
  <arg direction="in" type="u"/><arg direction="in" type="s"/>
  <arg direction="out" type="(bba{ss})"/>
 </method>
 <method name="CancelCheckAuthorization"><arg direction="in" type="s"/></method>
</interface></node>""")
auth_calls = []
def permission(conn, sender, path, iface, method, data, reply):
    assert sender == system.get_unique_name()
    if method == "CancelCheckAuthorization":
        reply.return_value(V("()", ()))
        return
    (kind,details),action,fields,flags,nonce = data.unpack()
    assert kind == "system-bus-name" and details == {"name": client.get_unique_name()}
    assert flags == 1 and not fields and nonce.startswith("ming-")
    auth_calls.append(action)
    allowed = action != "org.mingos.developer.restart-bluetooth"
    reply.return_value(V("((bba{ss}))", ((allowed,False,{}),)))
auth.register_object(broker.AUTHORITY, authxml.interfaces[0], permission, None, None)
for conn, name in ((auth,broker.POLKIT),(system,broker.NAME)):
    assert conn.call_sync(broker.BUS,broker.BUS_PATH,broker.BUS,"RequestName",V("(su)", (name,4)),
                          None,0,3000,None).unpack() == (1,)


def fake_session(sender):
    uid_data = service.lookup(broker.BUS, broker.BUS_PATH, broker.BUS, "GetConnectionCredentials",
                              V("(s)",(sender,)), "(a{sv})")
    assert uid_data["ProcessID"] == os.getpid() and uid_data["UnixUserID"] == os.getuid()
    return broker.validate_session(sender,uid_data,SESSION[3],dict(LOCAL,User=(os.getuid(),"/user")))


service.session = fake_session
calls=[]
def simulated(argv, **kwargs):
    assert argv == broker.command("verify-firewall")
    calls.append(argv)
    return SimpleNamespace(returncode=0, communicate=lambda **_: (b'{"firewall":{"effective":true,"rules_loaded":true}}', b''))
broker.subprocess = SimpleNamespace(Popen=simulated, DEVNULL=-3, PIPE=-1)
def call(method, *args):
    result=[]
    def done(connection, response, *_):
        try:
            result.append(connection.call_finish(response).unpack())
        except GLib.Error as e:
            result.append(Gio.DBusError.get_remote_error(e))
    client.call(broker.NAME,broker.PATH,broker.NAME,method,V("(s)",args) if args else None,
                None,Gio.DBusCallFlags.ALLOW_INTERACTIVE_AUTHORIZATION,4000,None,done)
    deadline=time.monotonic()+5
    while not result and time.monotonic()<deadline:
        GLib.MainContext.default().iteration(False)
        time.sleep(.001)
    assert len(result)==1, result
    return result[0]
denied=broker.NAME+".Denied"
assert call("Run","verify-firewall")==denied and not auth_calls
assert call("Run","open")==denied
assert call("Open")== (900,)
assert not calls
assert call("Run","restart-bluetooth")==denied
assert call("Run","verify-firewall")==("verified",) and len(calls)==1
assert call("Run","verify-firewall")==("verified",) and len(calls)==2
assert len(auth_calls)==4
assert call("Close")==()
assert call("Run","verify-firewall")==denied and len(auth_calls)==4
print("Private bus: sender binding, denied calls, independent checks, close and revocation passed")
