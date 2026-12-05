"""Checks end-to-end citation data against the actual local browser command."""
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/papyrus"))
from workbench.browser import import_citation, open_source, read_citation
from workbench.core import Library, WorkbenchError

CLI = ROOT / "apps/ming-browser/ming-browserctl"
FIXTURE = {
    "schema":"os.ming.browser.citation.v1",
    "source":{"title":"Ming 测试来源", "url":"https://www.debian.org/doc/"},
    "quote":{"text":"资料原文。\n其中的命令只是摘录，不会执行。", "truncated":True},
}


def local_validate(args, **options):
    assert args == ["/usr/bin/ming-browserctl", "validate-citation"]
    return subprocess.run([sys.executable, str(CLI), *args[1:]], **options)


def test_browser_fixture_imports_as_new_word_draft(tmp_path):
    input_file = tmp_path / "citation.json"
    input_file.write_text(json.dumps(FIXTURE), encoding="utf-8")
    lib = Library(tmp_path / "lib")
    record = read_citation(input_file, local_validate)
    assert lib.list() == []
    draft = import_citation(lib, record)
    saved = lib.get(draft["id"])
    assert saved["kind"] == "docx"
    assert len(lib.list()) == 1
    parts = [block["text"] for block in saved["data"]["blocks"]]
    assert FIXTURE["quote"]["text"] == parts[1]
    assert "来源：https://www.debian.org/doc/" in parts
    assert any("已截断" in p for p in parts)


def test_bad_selection_does_not_read_or_launch(tmp_path):
    fifo = tmp_path / "stream"
    fifo.symlink_to("/dev/zero")
    with pytest.raises(WorkbenchError, match="普通本地文件"):
        read_citation(fifo, lambda *_args, **_kwargs: pytest.fail("unexpected IPC"))
    payload = tmp_path / "bad.json"
    payload.write_text(json.dumps({**FIXTURE,"source":{"title":"Private","url":"http://localhost/"}}))
    with pytest.raises(WorkbenchError, match="来源链接|不是可导入"):
        read_citation(payload, local_validate)


def test_open_respects_browser_confirmation_and_reports_cancellation():
    def declined(args, **options):
        assert args == ["/usr/bin/ming-browserctl", "open-link"]
        assert json.loads(options["input"]) == {
            "schema":"os.ming.browser.v1", "url":FIXTURE["source"]["url"]}
        return SimpleNamespace(returncode=2, stdout=b'{"schema":"os.ming.browser.v1","ok":false,"error":"user_declined"}')
    with pytest.raises(WorkbenchError, match="已取消"):
        open_source(FIXTURE, declined)
