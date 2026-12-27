import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from unittest.mock import Mock
import pytest

ROOT = Path(__file__).resolve().parents[3]
BROWSER = ROOT / "apps/ming-browser"
RECORD = {"schema": "os.ming.browser.citation.v1",
          "source": {"title": "选区测试", "url": "https://example.com/trail"},
          "quote": {"text": "合成段落", "truncated": False}}


def test_native_handoff_never_puts_content_in_arguments_or_environment(monkeypatch, tmp_path):
    host = runpy.run_path(str(BROWSER / "native-host/ming-browser-host"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("MING_SCA_SESSION_KEY", "fictional")
    if not hasattr(os, "memfd_create"):
        def anonymous(*args):
            with tempfile.TemporaryFile() as f:
                return os.dup(f.fileno())
        monkeypatch.setattr(os, "memfd_create", anonymous, raising=False)
        monkeypatch.setattr(os, "MFD_CLOEXEC", 1, raising=False)
    calls = []

    def validate(command, **kw):
        assert command == ["/usr/bin/ming-browserctl", "validate-citation"]
        return subprocess.run([sys.executable, str(BROWSER / "ming-browserctl"), command[1]], **kw)

    def launch(command, **kw):
        calls.append(command)
        assert command == ["/usr/bin/ming-tea", "--ming-citation-stdin"]
        assert "MING_SCA_SESSION_KEY" not in kw["env"] and "合成段落" not in str(kw["env"])
        assert json.loads(kw["stdin"].read()) == RECORD

    request = {"type": "prepare-citation", "record": RECORD}
    assert host["prepare_citation"](request,launch,validate)["ok"] is True
    assert not host["prepare_citation"]({**request, "argv":["write"]},launch,validate)["ok"]
    assert not host["prepare_citation"]({**request, "record":{**RECORD,"extra":"x"}},launch,validate)["ok"]
    assert len(calls) == 1
    assert not list(tmp_path.iterdir())


def test_render_is_memory_only_and_rejects_paths(tmp_path):
    from docx import Document
    import base64
    import hashlib
    command = [sys.executable,"-B","-m","workbench","render-docx"]
    doc = {"kind":"docx","title":"临时文档","data":{"blocks":[{"style":"paragraph","text":"选区 A\n出处 B"}]}}
    def render(payload):
        return subprocess.run(command, cwd=ROOT/"apps/papyrus", input=json.dumps(payload).encode(), timeout=10,
                              stdout=subprocess.PIPE, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"})
    result = json.loads(render(doc).stdout)["result"]
    binary = base64.b64decode(result["content"])
    assert result["sha256"] == hashlib.sha256(binary).hexdigest()
    assert Document(io.BytesIO(binary)).paragraphs[-1].text == "选区 A\n出处 B"
    assert render({**doc,"path":str(tmp_path/"invalid.docx")}).returncode == 1
    assert not list(tmp_path.iterdir())
