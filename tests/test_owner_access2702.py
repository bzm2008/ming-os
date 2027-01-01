"""Synthetic receipts only. No local authentication commands or user data."""
import importlib.util
from pathlib import Path
import stat

import pytest

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / 'tools/iso27/owner'


def module(name):
    spec = importlib.util.spec_from_file_location('lab_' + name, DIR / (name + '.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.mark.parametrize("payload", [b"", b"DEFER-2702", b"DEFER-2702\n\n", b"1", b"CANCEL-2702\n",
                                      b"OWNER-2702\n123\npassword\npassword\n",
                                      b"OWNER-2702\n\npassword\npassw0rd\n"])
def test_no_implicit_skip(payload):
    m = module("owner")
    with pytest.raises(ValueError):
        m.decode_request(payload, "first")


def test_mode_binding():
    m = module("owner")
    assert m.decode_request(b"DEFER-2702\n","first") is None
    credential = b"OWNER-2702\n\none-test-only\none-test-only\n"
    assert m.decode_request(credential,"enroll") == (b"one-test-only", b"")
    for data in (b"DEFER-2702\n", credential):
        with pytest.raises(ValueError):
            m.decode_request(data,"recover")
    for mode in ("recover","enroll","missing","invalid"):
        assert m.decode_request(b"CANCEL-2702\n",mode) is None


def test_exact_first_enrollment_only():
    m = module("access")
    row = ["ming","!","22000","0","99999","7","","",""]
    assert m.deferred_record({},row)
    for other in ("", "*", "!!", "!$y$locked", "$6$" + "x"*54):
        with pytest.raises(ValueError):
            m.deferred_record({}, [row[0],other,*row[2:]])


def test_code_binds_owner_and_current_credential_and_is_single_use(tmp_path, monkeypatch):
    m = module('access')
    identity = dict(schema=1, uid=1000, gid=1000, inode=88, installation="a"*32)
    before = ["ming", "$y$"+"z"*70]
    key = b"3726"*10
    m.ETC = tmp_path
    m.FIRST, m.RECOVERY = tmp_path, tmp_path/"recovery-v1.json"
    m.current = lambda: (identity, before)
    real_dir, real_read = m.directory, m.locked_file
    m.directory = lambda p: real_dir(p, m.os.getuid())
    m.locked_file = lambda p: real_read(p, m.os.getuid())
    m.bind(key)
    row = m.json.loads(m.RECOVERY.read_bytes())
    assert key not in m.RECOVERY.read_bytes() and before[1].encode() not in m.RECOVERY.read_bytes()
    assert stat.S_IMODE(m.RECOVERY.stat().st_mode) == 0o600
    assert not m.valid(row, dict(identity, installation="b"*32), before, key)
    assert not m.valid(row, identity, ["ming","$y$"+"y"*70], key)
    assert not m.valid(row, identity, ["ming","!"], key)
    assert not m.consume(b"1234"*10) and m.RECOVERY.exists()
    assert m.consume(key) and not m.RECOVERY.exists()
    with pytest.raises(FileNotFoundError):
        m.consume(key)
    m.reconcile_use()
    assert m.RECOVERY.exists() and not m.spent().exists() and not m.intent().exists()
    assert m.consume(key)
    before[1] = "$y$"+"x"*70
    m.reconcile_use()
    assert not m.RECOVERY.exists() and not m.spent().exists() and not m.intent().exists()


def test_authentication_cannot_be_requested_by_a_remote_user_or_another_service(monkeypatch):
    m = module('access')
    m.normal_boot = lambda: True
    monkeypatch.setattr(m.os,'geteuid',lambda:0)
    m.directory = lambda p: None
    m.locked_file = lambda p, **kwargs: m.CONF
    m.deferred = lambda: True
    base = dict(PAM_SERVICE="ming-deferred", PAM_TYPE="auth", PAM_USER="ming", PAM_RHOST="", PAM_TTY=":0")
    for k, v in base.items():
        monkeypatch.setenv(k,v)
    m.authorize_local_seat()
    for field, value in (("PAM_SERVICE","sshd"),("PAM_SERVICE","sudo"),("PAM_SERVICE","polkit-1"),
                         ("PAM_USER","root"),("PAM_USER","guest"),("PAM_RHOST","remote"),("PAM_TYPE","account"),
                         ("PAM_TTY",""),("PAM_TTY","ssh"),("PAM_TTY","remote:0")):
        monkeypatch.setenv(field,value)
        with pytest.raises(ValueError):
            m.authorize_local_seat()
        monkeypatch.setenv(field,base[field])
    m.deferred = lambda: False
    with pytest.raises(ValueError):
        m.authorize_local_seat()


def test_pending_and_migrated_systems_cannot_activate_deferred_session(tmp_path):
    m = module("access")
    m.ETC = tmp_path
    m.DEFERRED = tmp_path/"owner-deferred.json"
    m.RECOVERY = tmp_path/"never"
    m.HOME = tmp_path/"home"
    m.DEFERRED.write_bytes(b"not-proof")
    m.current = lambda: ({}, ["ming","!"])
    for name in ("owner-pending.json", "account-migration.json"):
        p=tmp_path/name
        p.write_text("{}")
        with pytest.raises(ValueError):
            m.deferred()
        p.unlink()


def test_local_authority_uses_only_dedicated_service_and_existing_account():
    p = (DIR/"profile").read_text()
    assert "useradd --system" in p and "ming-recover" in p
    assert "pam_exec.so quiet /usr/libexec/ming-owner-access pam" in p
    assert "/etc/pam.d/common-" not in p
    for name in ("profile","owner.py","access.py","view.py"):
        text=(DIR/name).read_text()
        for forbidden in ("NOPASSWD","passwd -d", "sudo -n", "chpasswd -e", "http://", "https://"):
            assert forbidden not in text


@pytest.mark.parametrize("state", ["pending", "rollback_required", "other"])
def test_no_recovery_or_admission_during_slot_trial(tmp_path, state):
    m=module("access")
    m.HOME=tmp_path
    m.directory=lambda _:None
    folder=tmp_path/".ming-ota"
    folder.mkdir()
    tx=folder/"ab-transaction.json"
    tx.write_text(m.json.dumps({"status": state}))
    m.locked_file=lambda path:path.read_bytes()
    m.trusted_boot=lambda: pytest.fail("trial must skip optional console")
    m.process()


def test_resume_cleans_only_the_matching_unfinished_deferral(tmp_path):
    m=module("access")
    m.ETC=tmp_path
    m.DEFERRED=tmp_path/"owner-deferred.json"
    ident={"installation":"a"*32, "uid":1000}
    m.current=lambda:(ident,["ming","$y$"+"x"*70])
    m.sync=lambda _:None
    m.locked_file=lambda p:p.read_bytes()
    m.DEFERRED.write_bytes(m.encode(dict(owner=ident,kind="first-enrollment-only")))
    receipt=m.ETC/"owner-claimed.json"
    receipt.write_bytes(m.encode(dict(installation={"id":"b"*32})))
    with pytest.raises(ValueError):
        m.finish_interrupted()
    assert m.DEFERRED.is_file()
    receipt.write_bytes(m.encode(dict(installation={"id":ident["installation"]})))
    m.finish_interrupted()
    m.finish_interrupted()
    assert not m.DEFERRED.exists()
