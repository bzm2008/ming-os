"""Login state is a UI hint only. Non-positive evidence never enables a shade."""
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


state = load("login27_status", "assets/ming-login-state27.py")
control = load("control27", "assets/ming-account-control.py")
with patch.object(sys, "path", [str(ROOT / "desktop/oobe")] + sys.path):
    welcome = load("welcome27", "desktop/oobe/ming_oobe.py")

STATUS = "visitor NP 2026-12-01 0 99999 7 -1\n"
AGING = """Last password change : Dec 01, 2026
Password expires : never
Password inactive : never
Account expires : never
"""
GROUPS = ["visitor", "audio", "video"]


@pytest.mark.parametrize("code,expected", [("P","password"), ("L","locked"), ("LK","locked"),
                                              ("NP","empty"), ("UN","unavailable"), ("","unavailable")])
def test_only_exact_empty(code, expected):
    assert state.classify("visitor", STATUS.replace("NP", code), GROUPS, AGING) == expected


def test_refuse_ambiguous_or_privileged():
    for group in state.ADMIN_GROUPS:
        assert state.classify("visitor", STATUS, GROUPS+[group], AGING) == "unavailable"
    for aging in ("", AGING + "Account expires : never\n", AGING.replace("never", "Dec 01, 2026"),
                  AGING.replace("Dec 01, 2026","password must be changed")):
        assert state.classify("visitor", STATUS, GROUPS, aging) != "empty"
    for status in (STATUS + STATUS, STATUS.replace("visitor", "other"), "visitor NP", STATUS.replace("99999", "?")):
        assert state.classify("visitor", status, GROUPS, AGING) == "unavailable"


def test_first_setup_cannot_infer_passwordless_from_progress():
    for result in (b"empty", b"NP\n", b"unknown\n", b"password\nempty\n", b"locked\n"):
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, result)):
            assert welcome.login_protection() == "unavailable"
    for cause in (OSError(), subprocess.TimeoutExpired(["state"], timeout=3)):
        with patch.object(subprocess, "run", side_effect=cause):
            assert welcome.login_protection() == "unavailable"
    for status in ("password","empty"):
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, (status+"\n").encode())):
            assert welcome.login_protection() == status


@pytest.mark.parametrize("version,expected", [("26.4.5-preview.1",True), ("27.0.0-rc.2",False),
                                            ("26garbage",False), ("",False)])
def test_legacy_action_is_confined(tmp_path, version, expected):
    path = tmp_path/"ming-release"
    assert not control.legacy_release(path)
    path.write_text('NAME="Ming OS"\nVERSION_ID="'+version+'"\n')
    assert control.legacy_release(path) is expected


@pytest.mark.parametrize("action,secret", [("migrate-skipped",""),("clear-password",""),("set-password","1234567"),
    ("set-password","a"*512),("set-password","abcd:abcd"),("set-password","x\x00"*6)])
def test_denied_operations_never_invoke_mutation(action,secret):
    with patch.object(control.os,"geteuid",return_value=0,create=True), \
         patch.object(control,"caller_may_change",return_value=True), \
         patch.object(control,"legacy_release",return_value=False), \
         patch.object(control,"clear_password") as clear, patch.object(control,"migrate_skipped") as migration, \
         patch.object(control,"set_password") as change:
        output = io.StringIO()
        assert control.main([action,"--user","visitor"],stdin=io.StringIO(secret),stdout=output) == 2
        assert json.loads(output.getvalue())["ok"] is False
        assert not (clear.called or migration.called or change.called)


def test_login_precondition_before_any_partition_job():
    import runpy
    from types import SimpleNamespace
    allow=runpy.run_path("tools/iso27/login-preflight.py")["allowed"]
    seen=[]
    def verify(user,auto):
        info={"username":user,"autoLoginUser":auto}
        def read(key):
            seen.append(key)
            return info.get(key)
        return allow(SimpleNamespace(value=read))
    assert verify("local",None)
    for name in ("root","",None,"nobody","minglive","/unsafe","-help"):
        assert not verify(name,None)
    assert not verify("local","local")
    assert sorted(set(seen))==["autoLoginUser","username"]
    conf=(ROOT/"tools/iso27/calamares-config").read_text()
    assert "- exec:\n  - ming-login-preflight@ming-login\n  - partition" in conf
    assert "qproperty-enabled: false" in conf and "qproperty-checkable: false" in conf
    assert "minLength: 8" in conf and "doAutologin: false" in conf


def test_ephemeral_installer_has_no_unusable_idle_password_gate():
    import re
    import json
    source=(ROOT/"tools/iso27/live-init").read_text()
    raw,=re.findall(r"""'([{}].+)' >/home/minglive/\.config/ming/settings.json""",source)
    options=json.loads(raw)
    assert options["session"]["lock_timeout"]==0
    assert options["power"]["idle_suspend"]==0
    assert "boot=live" in source and "passwd -S minglive" in source and "passwd -d" not in source
    assert "/etc/skel" not in source
    assert "minglive" in (ROOT/"tools/iso27/target").read_text()
    assert "s.lock_after = 300u" in (ROOT/"desktop/session/src/session-idle.c").read_text()
