import importlib.machinery
import importlib.util
from pathlib import Path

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


def test_dbus_contract_is_declared():
    source = (ROOT / "system/ming-sentinel/ming-sentinel").read_text()
    assert 'in_signature="sa{sv}"' in source
    assert 'out_signature="ba{sv}"' in source
