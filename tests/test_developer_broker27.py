"""No live session required. Do not contact the real system bus or execute services."""
import importlib.util
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT/"assets/developer27"
spec = importlib.util.spec_from_file_location("broker", SOURCE/"broker.py")
broker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(broker)

SESSION = (":1.60", 1077, 773, broker.MANAGER + "/session/c2")
CREDS = dict(UnixUserID=1077, ProcessID=773)
LOCAL = dict(Active=True, LockedHint=False, Remote=False, State="active", Type="x11",
             User=(1077, "/user"), Seat=("seat0", "/seat"), Class="user")


@pytest.mark.parametrize("change", [
    {"Active": False}, {"LockedHint": True}, {"Remote": True}, {"State": "closing"},
    {"Type": "tty"}, {"User": (1034,"/user")}, {"Class": "manager"}, {"Seat": ("", "/")},
    {"LockedHint": 0}, {"Active": 1},
])
def test_accept_only_active_local_unlocked_desktop(change):
    assert broker.validate_session(SESSION[0], CREDS, SESSION[3], LOCAL) == SESSION
    with pytest.raises(PermissionError):
        broker.validate_session(SESSION[0], CREDS, SESSION[3], dict(LOCAL, **change))


def test_ui_flags_do_not_grant_root_or_replay_decisions():
    timer = [42]
    gate = broker.Gate(lambda: timer[0])
    for action in broker.ACTIONS:
        with pytest.raises(PermissionError):
            gate.request(SESSION, action)
    token = gate.request(SESSION, "open")
    with pytest.raises(PermissionError):
        gate.resolve(SESSION, token, False)
    assert not gate.active(SESSION)
    token = gate.request(SESSION, "open")
    gate.resolve(SESSION, token, True)
    for action in broker.ACTIONS:
        nonce = gate.request(SESSION, action)
        with pytest.raises(PermissionError):
            gate.resolve(SESSION, token, True)
        assert gate.resolve(SESSION, nonce, True) == action
        with pytest.raises(PermissionError):
            gate.resolve(SESSION, nonce, True)
    for action in ("restart", "print", "shell", "--help", "restart-print\n", "../../bin/sh", ""):
        with pytest.raises(PermissionError):
            gate.request(SESSION, action)
        with pytest.raises(PermissionError):
            broker.command(action)
    pending = gate.request(SESSION, "restart-print")
    timer[0] += 76
    assert gate.expired() == {SESSION[0]}
    with pytest.raises(PermissionError):
        gate.resolve(SESSION, pending, True)
    timer[0] += 900
    assert not gate.active(SESSION)


@pytest.mark.parametrize("field,value", [(0,":1.62"), (1,1450), (2,813), (3,"/session/c9")])
def test_reject_changed_bus_uid_pid_or_session(field, value):
    peer = list(SESSION)
    peer[field] = value
    gate = broker.Gate(lambda: 10)
    req = gate.request(SESSION,"open")
    with pytest.raises(PermissionError):
        gate.resolve(tuple(peer), req, True)
    assert not gate.opened


@pytest.mark.parametrize("signal", ["Lock", "SessionRemoved", "PrepareForSleep",
                                    "PropertiesChanged", "NameOwnerChanged", "Close"])
def test_lock_disconnect_and_close_invalidate_late_polkit_answer(signal):
    from types import SimpleNamespace
    obj = broker.Broker.__new__(broker.Broker)
    obj.gate = broker.Gate(lambda: 10)
    obj.gate.resolve(SESSION, obj.gate.request(SESSION, "open"), True)
    nonce = obj.gate.request(SESSION, "restart-print")
    cancellations, signals = [], []
    obj.conn = SimpleNamespace(call=lambda *a:cancellations.append(a),
                               emit_signal=lambda *a:signals.append(a))
    obj.V = lambda _s,v: v
    obj.gio = SimpleNamespace(DBusCallFlags=SimpleNamespace(NONE=0))
    args = {"Lock": (), "SessionRemoved": ("c2",SESSION[3]), "PrepareForSleep": (True,),
            "PropertiesChanged": (broker.LOGIN+".Session", {"LockedHint":True}, []),
            "NameOwnerChanged": (SESSION[0], SESSION[0], "")}
    if signal == "Close":
        obj.revoke(SESSION[0],"closed")
    else:
        obj.changed(None,None,SESSION[3],None,signal,SimpleNamespace(unpack=lambda:args[signal]))
    assert not obj.gate.active(SESSION) and not obj.gate.pending
    assert len(cancellations)==len(signals)==1 and cancellations[0][3]=="CancelCheckAuthorization"
    with pytest.raises(PermissionError):
        obj.gate.resolve(SESSION, nonce, True)


def test_only_fixed_actions_are_exposed_and_authorized_individually():
    policy = ET.parse(SOURCE/"org.mingos.developer.policy").getroot()
    actions = {}
    for action in policy.findall("action"):
        assert action.attrib["id"].startswith("org.mingos.developer.")
        name = action.attrib["id"][len("org.mingos.developer."): ]
        assert action.findtext("defaults/allow_inactive") == "no"
        assert action.findtext("defaults/allow_any") == "no"
        actions[name] = action.findtext("defaults/allow_active")
    assert actions == dict({"open":"auth_self"}, **dict.fromkeys(broker.ACTIONS, "auth_admin"))
    assert "Keep" not in broker.XML
    assert [m.attrib["name"] for m in ET.fromstring(broker.XML).findall("interface/method")] == ["Open","Close","Run"]
    assert broker.command("verify-firewall") == ("/usr/local/sbin/ming-security-control","status","--json")
    for op, unit in (("restart-bluetooth","bluetooth.service"), ("restart-print","cups.service")):
        assert broker.command(op) == ("/usr/bin/systemctl","--no-ask-password","try-restart",unit)
    assert all(p.get("user") == "root" for p in ET.parse(SOURCE/"org.mingos.Developer1.conf").getroot().findall("policy")
               if any(a.get("own") for a in p.findall("allow")))
    src = (ROOT/"desktop/session/src/main.c").read_text()
    for val in ("true","false"):
        assert "ming_logind_locked_hint(g_power.logind, "+val+")" in src
