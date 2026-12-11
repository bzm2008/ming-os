import importlib.machinery
import importlib.util
import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LOADER = importlib.machinery.SourceFileLoader("ming_sentinel", str(ROOT / "system/ming-sentinel/ming-sentinel"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
SENTINEL = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(SENTINEL)


def test_policy_scopes_and_modified_arguments(tmp_path):
    service = SENTINEL.Sentinel(str(tmp_path / "sentinel.db"),
                                approver=lambda operation, details: ("task", {"path": "/approved"}))
    approved, args = service.request("file.write", {"path": "/original"})
    assert approved and args == {"path": "/approved"}
    assert service.request("file.write", {}) == (True, {})
    assert service.set_policy("forever", "bash.exec", "deny")
    assert service.request("bash.exec", {}) == (False, {})
    assert not service.set_policy("invalid", "x", "allow")


def test_deny_by_default_when_prompt_is_unavailable(tmp_path):
    service = SENTINEL.Sentinel(str(tmp_path / "sentinel.db"),
                                approver=lambda operation, details: ("deny", {}))
    assert service.request("file.delete", {"path": "/important"}) == (False, {})


def test_approval_timeout_is_distinct_from_denial(tmp_path, monkeypatch):
    service = SENTINEL.Sentinel(str(tmp_path / "sentinel.db"))

    def time_out(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setitem(sys.modules, "gi", None)
    monkeypatch.setattr(SENTINEL.subprocess, "run", time_out)
    assert service.request("create_app", {"name": "demo"}) == (False, {"status": "timeout"})
    assert SENTINEL.read_audit(tmp_path / "sentinel.db", 1)[0]["decision"] == "deny"


def test_dbus_contract_is_declared():
    source = (ROOT / "system/ming-sentinel/ming-sentinel").read_text()
    assert 'in_signature="sa{sv}"' in source
    assert 'out_signature="ba{sv}"' in source


@pytest.mark.parametrize(("operation", "payload", "expected"), [
    ("file.write", {"path": "/doc", "content": "明"},
     {"目标路径": "/doc", "内容字节数": "3", "SHA-256 前 16 位": hashlib.sha256("明".encode()).hexdigest()[:16]}),
    ("file.write.binary", {"content": b"\x00\xff"},
     {"目标路径": "未提供", "内容字节数": "2", "SHA-256 前 16 位": hashlib.sha256(b"\x00\xff").hexdigest()[:16]}),
    ("file.write", {"bytes": 0, "sha256": "AB" * 32},
     {"目标路径": "未提供", "内容字节数": "0", "SHA-256 前 16 位": "ab" * 8}),
    ("file.delete.recursive", {"path": "/folder", "is_directory": True, "entry_count": 3},
     {"目标路径": "/folder", "是否目录": "是", "条目数": "3"}),
    ("file.delete", {"path": "/doc", "is_directory": False},
     {"目标路径": "/doc", "是否目录": "否", "条目数": "未提供"}),
    ("bash.exec", {"command": "printf '%s\\n' '一 二'", "cwd": "/work"},
     {"命令原文": "printf '%s\\n' '一 二'", "工作目录 (cwd)": "/work"}),
    ("command.run", {"command": "echo ok"}, {"命令原文": "echo ok", "工作目录 (cwd)": "未提供"}),
    ("net.request", {"domain": "example.com", "sni": "example.net", "body": b"payload"},
     {"域名": "example.com", "SNI": "example.net", "是否含请求体": "是"}),
    ("net.request", {"has_body": False}, {"域名": "未提供", "SNI": "未提供", "是否含请求体": "否"}),
    ("net.request", {}, {"域名": "未提供", "SNI": "未提供", "是否含请求体": "未提供"}),
    ("create_app", {"args": '{"name":"家庭记账本","template":"basic"}'}, {"小程序名称": "家庭记账本"}),
    ("edit_app", {"args": '{"app_id":"family-ledger-1","bytes":2000}'}, {"小程序 ID": "family-ledger-1"}),
    ("preview_app", {"args": "{"}, {"小程序 ID": "未提供"}),
    ("document.create", {"args": '{"title":"项目进展","kind":"xlsx"}'},
     {"文档名称": "项目进展", "文件格式": "Excel (.xlsx)"}),
    ("file.write", {"path": [], "bytes": -1, "sha256": {}},
     {"目标路径": "未提供", "内容字节数": "未提供", "SHA-256 前 16 位": "未提供"}),
    ("app.custom", {"path": "/doc"}, {}),
])
def test_approval_fields(operation, payload, expected):
    assert dict(SENTINEL.approval_fields(operation, payload)) == expected


def test_audit_policy_changes_and_approval_decisions(tmp_path):
    db_path = tmp_path / "sentinel.db"
    service = SENTINEL.Sentinel(db_path, approver=lambda operation, details: ("deny", None))
    assert service.set_policy("forever", "file.write", "allow", actor="uid=1000")
    assert service.request("file.write", {"content": b"secret bytes"}) == (True, {})
    assert service.request("file.delete", {"path": "/private"}) == (False, {})
    rows = SENTINEL.read_audit(db_path, 3)
    assert len(rows) == 3
    assert set(rows[0]) == {"ts", "operation", "decision", "scope", "actor", "details_digest"}
    assert [(row["operation"], row["decision"], row["scope"], row["actor"]) for row in rows] == [
        ("file.delete", "deny", "unknown", "unknown"),
        ("file.write", "allow", "forever", "unknown"),
        ("file.write", "policy_change", "forever", "uid=1000"),
    ]
    assert rows[0]["details_digest"] == hashlib.sha256(b'{"path":"/private"}').hexdigest()
    assert rows[0]["ts"] > 0
    assert b"secret bytes" not in db_path.read_bytes()
    assert b"/private" not in db_path.read_bytes()


def test_audit_tracks_modified_arguments_and_keeps_exact_result(tmp_path):
    db_path = tmp_path / "sentinel.db"
    edited = {"path": "/approved", "options": [True, {"mode": 2}]}
    service = SENTINEL.Sentinel(db_path, approver=lambda operation, details: ("timed", edited))
    assert service.request("file.write", {"path": "/original"}) == (True, edited)
    assert service.request("file.write", {"path": "/approved"}) == (True, {})
    rows = SENTINEL.read_audit(db_path, 10)
    assert [(row["decision"], row["scope"]) for row in rows] == [("allow", "timed"), ("modified", "timed")]


def test_audit_cli_limits_rows_and_leaves_legacy_database_untouched(tmp_path):
    db_path = tmp_path / ".config/ming/sentinel.db"

    def query():
        result = subprocess.run(
            [sys.executable, LOADER.path, "--audit", "--limit", "1"],
            env={"HOME": str(tmp_path)}, check=True, capture_output=True, text=True,
        )
        return json.loads(result.stdout)

    assert query() == []
    assert not db_path.exists()
    db_path.parent.mkdir(parents=True)
    with sqlite3.connect(db_path) as database:
        database.execute("CREATE TABLE policies (scope TEXT NOT NULL, operation TEXT NOT NULL, action TEXT NOT NULL, expires REAL, PRIMARY KEY(scope, operation))")
        database.execute("INSERT INTO policies VALUES ('forever', 'file.delete', 'deny', NULL)")
    original = db_path.read_bytes()
    assert query() == []
    assert db_path.read_bytes() == original
    service = SENTINEL.Sentinel(db_path)
    assert service.set_policy("once", "file.write", "allow")
    assert service.request("file.delete", {}) == (False, {})
    rows = query()
    assert rows == SENTINEL.read_audit(db_path, 1)
    assert len(rows) == 1 and rows[0]["decision"] == "deny"


@pytest.mark.parametrize(("until", "now", "active"), [(None, 100, False), (120, 119.9, True), (120, 120, False)])
def test_snooze_expiration(until, now, active):
    assert SENTINEL.snooze_is_active(until, now) is active


def test_snooze_persists_and_prompts_again_on_expiry(tmp_path, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(SENTINEL.time, "time", lambda: clock[0])
    db_path = tmp_path / "sentinel.db"
    calls = []

    def approver(operation, details):
        calls.append((operation, details))
        return ("snooze" if len(calls) == 1 else "once"), None

    details = {"path": "/private", "snooze_seconds": 20}
    service = SENTINEL.Sentinel(db_path, approver=approver)
    assert service.request("file.write", details, actor="uid=1000") == (False, {"snoozed_until": 120})
    row, = SENTINEL.list_snoozed(db_path)
    assert row == {"id": row["id"], "operation": "file.write",
                   "args_digest": hashlib.sha256(b'{"path":"/private"}').hexdigest(),
                   "snoozed_until": 120, "created_at": 100.0}
    service = SENTINEL.Sentinel(db_path, approver=approver)
    assert service.request("file.write", {"path": "/private", "snooze_seconds": 30}) == (False, {"snoozed_until": 120})
    assert len(calls) == 1
    assert service.request("file.write", {"path": "/another"}) == (True, {})
    assert len(calls) == 2
    clock[0] = 120
    assert SENTINEL.list_snoozed(db_path) == []
    assert service.request("file.write", details) == (True, {})
    assert calls[-1] == ("file.write", details) and len(calls) == 3
    assert not SENTINEL.unsnooze(db_path, row["id"])
    audit = SENTINEL.read_audit(db_path, 10)
    assert [event["decision"] for event in audit] == ["allow", "allow", "snooze", "snooze"]
    assert audit[-1]["actor"] == "uid=1000"
    assert b"/private" not in db_path.read_bytes()


def test_snooze_cli_lists_and_revokes(tmp_path):
    db_path = tmp_path / ".config/ming/sentinel.db"

    def cli(*args):
        return subprocess.run([sys.executable, LOADER.path, *args], env={"HOME": str(tmp_path)},
                              capture_output=True, text=True)

    assert json.loads(cli("--snoozed").stdout) == []
    assert not db_path.exists()
    service = SENTINEL.Sentinel(db_path, approver=lambda operation, details: ("snooze", None))
    assert service.request("file.write", {"snooze_seconds": 60})[0] is False
    event, = json.loads(cli("--snoozed").stdout)
    assert cli("--unsnooze", str(event["id"])).returncode == 0
    assert json.loads(cli("--snoozed").stdout) == []
    assert cli("--unsnooze", str(event["id"])).returncode == 1
    assert SENTINEL.read_audit(db_path, 1)[0]["decision"] == "snooze"


@pytest.mark.parametrize("details", [{}, {"snooze_seconds": 0}, {"snooze_seconds": True}, {"snooze_seconds": "30"}])
def test_snooze_requires_a_positive_integer_duration(tmp_path, details):
    db_path = tmp_path / "sentinel.db"
    service = SENTINEL.Sentinel(db_path, approver=lambda operation, details: ("snooze", None))
    assert service.request("file.write", details) == (False, {})
    assert SENTINEL.list_snoozed(db_path) == []
