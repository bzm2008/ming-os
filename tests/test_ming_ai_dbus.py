import importlib.machinery
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOADER = importlib.machinery.SourceFileLoader("ming_ai", str(ROOT / "system/ming-ai/ming-ai"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
AI = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(AI)


class Response:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps({"choices": [{"message": {"content": "mock reply"}}]}).encode()


def test_chat_uses_configured_key_and_returns_response(tmp_path):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"siliconflow": {"key": "test-key"}}))
    seen = {}

    def opener(request, timeout):
        seen["authorization"] = request.get_header("Authorization")
        seen["payload"] = json.loads(request.data)
        return Response()

    service = AI.MingAI(str(config), quota_limit=2, opener=opener)
    assert service.chat("hello", {}) == "mock reply"
    assert seen["authorization"] == "Bearer test-key"
    assert seen["payload"]["model"] == AI.DEFAULT_MODEL
    assert service.quota() == (1, 2)
    assert service.status() == (True, "")


def test_chat_reports_offline_and_quota(tmp_path):
    config = tmp_path / "config.json"
    config.write_text('{"siliconflow":"key"}')
    service = AI.MingAI(str(config), quota_limit=1,
                        opener=lambda *args, **kwargs: (_ for _ in ()).throw(OSError("offline")))
    try:
        service.chat("hello", {})
    except RuntimeError as error:
        assert "网络不可用" in str(error)
    assert service.status()[0] is False


def test_key_resolution_prefers_environment(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    config.write_text('{"siliconflow":{"key":"config-key"}}')
    monkeypatch.setenv("MING_SILICONFLOW_KEY", "environment-key")
    assert AI.MingAI(str(config))._api_key() == "environment-key"


def test_key_resolution_reads_private_secrets_file(tmp_path, monkeypatch):
    home = tmp_path / "home"
    secrets = home / ".config/ming/secrets.env"
    secrets.parent.mkdir(parents=True)
    secrets.write_text("MING_SILICONFLOW_KEY=secrets-key\n")
    secrets.chmod(0o600)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("MING_SILICONFLOW_KEY", raising=False)
    assert AI.MingAI(str(tmp_path / "missing.json"))._api_key() == "secrets-key"


def test_key_resolution_reads_config_key(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"siliconflow": {"key": "config-key"}}))
    monkeypatch.delenv("MING_SILICONFLOW_KEY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    assert AI.MingAI(str(config))._api_key() == "config-key"


def test_unresolved_key_reference_has_actionable_error(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"siliconflow": {"key_ref": "siliconflow"}}))
    monkeypatch.delenv("MING_SILICONFLOW_KEY", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    try:
        AI.MingAI(str(config))._api_key()
    except RuntimeError as error:
        assert "key_ref" in str(error)
        assert "secrets.env" in str(error)
    else:
        raise AssertionError("unresolved key_ref must fail explicitly")


def test_dbus_contract_is_declared():
    source = (ROOT / "system/ming-ai/ming-ai").read_text()
    assert 'in_signature="sa{sv}"' in source
    assert 'out_signature="bs"' in source
