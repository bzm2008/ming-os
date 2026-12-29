"""Signed-in user access decisions, without a real bus, sandbox or media."""
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ASSETS = Path(__file__).resolve().parents[1] / "assets"
sys.path.insert(0, str(ASSETS))
import ming_permissions27 as access
import ming_portal27 as portal
sys.path.pop(0)


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path.resolve() / "config"))


def record():
    return {key: access.rule(access.read(), "ming-recorder", key) for key in ("screen", "microphone")}


def test_denial_and_in_flight_revocation():
    one = access.authorize("ming-recorder", record(), "once")
    assert one.active()
    assert record()["screen"]["decision"] == "ask"
    access.set_access("ming-recorder", "microphone", "deny")
    assert not one.active()
    assert not access.authorize("ming-recorder", record(), "allow")
    access.set_access("ming-recorder", "microphone", "ask")
    assert not one.active()
    both = access.authorize("ming-recorder", record(), "allow")
    assert both.active() and access.authorize("ming-recorder", record(), "existing").active()
    access.clear_events()
    assert not access.read()["events"] and both.active()
    access.set_access("ming-recorder", "screen", "ask")
    assert not both.active()


def test_simultaneous_dialog_and_settings_never_restore_an_old_grant():
    pending = record()
    access.set_access("ming-recorder", "screen", "deny")
    with pytest.raises(ValueError):
        access.authorize("ming-recorder", pending, "allow")
    with pytest.raises(ValueError):
        access.set_access("not-enrolled", "listen", "allow")
    with pytest.raises(ValueError):
        access.set_access("ming-share", "camera", "allow")
    assert record()["screen"]["decision"] == "deny"


def test_permission_history_is_bounded_and_contains_no_user_paths():
    for _ in range(access.LIMIT + 3):
        access.log_change("org.ming.Reader", "file", "revoke")
    records = access.read()["events"]
    assert len(records) == access.LIMIT
    assert all(item[1:] == ["org.ming.Reader", "file", "revoke"] for item in records)
    with pytest.raises(ValueError):
        access.log_change("/home/example", "file", "revoke")


def test_unreadable_or_linked_rules_do_not_enable_capture(tmp_path):
    grant = access.authorize("ming-recorder", record(), "once")
    path = tmp_path / "config/ming/permissions/access.json"
    assert path.stat().st_mode & 0o777 == 0o600
    path.write_text('{"schema":2}')
    assert not grant.active()
    path.unlink()
    path.symlink_to(tmp_path / "other")
    with pytest.raises(OSError):
        access.set_access("ming-recorder", "screen", "allow")
    assert not (tmp_path / "other").exists()


def test_flatpak_restricts_one_app_and_one_declared_folder(monkeypatch):
    key = "org.ming.Example"
    info = {"network": True, "folders": {"xdg-documents:ro", "xdg-download"}}
    calls = []

    def invoke(*args):
        calls.append(args)
        if args[0] == "list":
            return key + "\tExample\n"
        if args[0] == "info":
            return ("[Context]\nshared=" + ("network;" if info["network"] else "") +
                    "ipc;\nfilesystems=" + ";".join(info["folders"]) + ";\n")
        assert args[0:2] == ("override", "--user") and args[-1] == key
        if args[2] == "--unshare=network":
            info["network"] = False
        elif args[2] == "--nofilesystem=xdg-documents":
            info["folders"].remove("xdg-documents:ro")
        else:
            pytest.fail("unexpected override")
    monkeypatch.setattr(portal, "flatpak", invoke)
    portal.set_static(key, "network", False)
    portal.revoke_folder(key, "xdg-documents")
    assert not info["network"] and info["folders"] == {"xdg-download"}
    with pytest.raises(ValueError):
        portal.set_static("--system", "network", True)
    with pytest.raises(ValueError):
        portal.set_static("org.ming.Missing", "network", True)
    with pytest.raises(ValueError):
        portal.revoke_folder(key, "/")
    assert sum(args[0] == "override" for args in calls) == 2


def test_static_changes_must_be_confirmed_by_merged_permission_readback(monkeypatch):
    monkeypatch.setattr(portal, "applications", lambda: {"org.ming.Example": "Example"})
    monkeypatch.setattr(portal, "flatpak", lambda *_: "[Context]\nshared=network;")
    with pytest.raises(ValueError):
        portal.set_static("org.ming.Example", "network", False)
    assert access.read()["events"] == []


def test_once_is_not_reusable_and_missing_rule_cannot_keep_a_session_alive(tmp_path):
    grant = access.authorize("ming-recorder", record(), "once")
    assert grant.active()
    assert all(r["generation"] and r["decision"] == "ask" for r in record().values())
    with pytest.raises(ValueError):
        access.authorize("ming-recorder", record(), "existing")
    (tmp_path / "config/ming/permissions/access.json").unlink()
    assert not grant.active()


def test_old_settings_dialog_cannot_replace_a_more_recent_refusal():
    access.set_access("ming-recorder", "screen", "deny")
    previous = record()["screen"]
    access.set_access("ming-recorder", "screen", "ask")
    access.set_access("ming-recorder", "screen", "deny")
    with pytest.raises(ValueError):
        access.set_access("ming-recorder", "screen", "allow", previous=previous)
    assert record()["screen"]["decision"] == "deny"


def test_open_center_can_stop_but_not_expand_a_subsequent_one_time_grant():
    previous = record()
    grant = access.authorize("ming-recorder", previous, "once")
    with pytest.raises(ValueError):
        access.set_access("ming-recorder", "screen", "allow", previous=previous["screen"])
    assert grant.active()
    access.set_access("ming-recorder", "screen", "deny", previous=previous["screen"])
    assert not grant.active() and record()["screen"]["decision"] == "deny"
    access.set_access("ming-recorder", "microphone", "allow")
    with pytest.raises(ValueError):
        access.set_access("ming-recorder", "microphone", "deny", previous=previous["microphone"])


def test_mixed_request_denial_preserves_existing_grant():
    access.set_access("ming-recorder", "screen", "allow")
    previous = record()["screen"]
    assert access.authorize("ming-recorder", record(), "deny") is None
    assert record()["screen"] == previous and record()["microphone"]["decision"] == "deny"
    grant = access.authorize("ming-recorder", {"screen": previous}, "existing")
    assert grant.active()


def test_do_not_replace_changed_external_static_grants(monkeypatch):
    previous = {"shared": (), "filesystems": ("xdg-documents:ro",)}
    monkeypatch.setattr(portal, "effective", lambda _: dict(previous, filesystems=("xdg-documents",)))
    monkeypatch.setattr(portal, "flatpak", lambda *_: pytest.fail("unexpected override"))
    with pytest.raises(ValueError):
        portal.set_static("org.ming.Reader", "network", True, previous=previous)
    with pytest.raises(ValueError):
        portal.revoke_folder("org.ming.Reader", "xdg-documents", previous=previous)


@pytest.mark.parametrize("key,values,decision", [
    ("camera", (), "reset"), ("camera", ("yes",), "allow"), ("camera", ("no",), "deny"),
    ("notifications", ("no", "metadata"), None), ("background", ("ask",), "ask"),
    ("location", ("NONE", "0"), "deny"), ("location", ("STREET", "123"), "allow"),
    ("location", ("CITY",), None), ("location", ("STREET", "later"), None),
    ("location", ("yes",), None), ("location", ("unknown", "0"), None),
])
def test_portal_records_do_not_default_unknown_values(key, values, decision):
    assert portal.portal_decision(key, values) == decision


def test_stale_unknown_and_unavailable_portal_grants_are_preserved(monkeypatch):
    monkeypatch.setitem(sys.modules, "dbus", SimpleNamespace())
    monkeypatch.setattr(portal, "require_app", lambda app: None)
    store = portal.Portal.__new__(portal.Portal)
    store.available = lambda: {"camera"}
    store.get = lambda *_: ("no",)
    with pytest.raises(ValueError):
        store.change("org.ming.Reader", "camera", "allow", previous=())
    with pytest.raises(ValueError):
        store.change("org.ming.Reader", "background", "allow", previous=("no",))
    store.get = lambda *_: ("future",)
    with pytest.raises(ValueError):
        store.change("org.ming.Reader", "camera", "ask", previous=("future",))
    assert access.read()["events"] == []


def test_revoke_document_only_after_exact_identity_and_permissions(monkeypatch):
    monkeypatch.setattr(portal, "require_app", lambda app: None)
    app = "org.ming.Reader"
    grants = {app: ["read", "write"], "org.ming.Other": ["read"]}
    path = b"/fixture/sample\0"

    class Documents:
        def List(self, key, **kwargs):
            return {"doc": path} if key in grants else {}

        def Info(self, doc, **kwargs):
            return path, grants

        def RevokePermissions(self, doc, key, permissions, **kwargs):
            assert doc == "doc" and permissions == grants[key]
            del grants[key]

    store = portal.Portal.__new__(portal.Portal)
    store._documents = Documents
    with pytest.raises(ValueError):
        store.revoke(app, "doc", "/fixture/replaced")
    assert app in grants
    store.revoke(app, "doc", "/fixture/sample")
    assert grants == {"org.ming.Other": ["read"]}
    assert access.read()["events"][-1][1:] == [app, "file", "revoke"]
