"""Only the sealed image in this workflow can join the frozen old source."""
import importlib.util
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
PAIR = ROOT / "tools/qa/ostree2701/pair"


def module(name):
    spec = importlib.util.spec_from_file_location(name, PAIR / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def inputs(monkeypatch):
    for k, v in dict(CI_REF="refs/heads/codex/ming-os-27-0-2", CI_REPOSITORY="bzm2008/ming-os",
                     CI_SHA="a"*40, CI_RUN="53132345678", SEALED_MEDIA_HASH="b"*64,
                     SEALED_MEDIA_BYTES="1860415489").items():
        monkeypatch.setenv(k,v)
    pins = module("pins")
    monkeypatch.setitem(sys.modules, "pins", pins)
    return pins


def test_current_contract_does_not_consume_prior_request_or_allow_arbitrary_refs(inputs):
    targets = inputs.read_pins()
    assert inputs.PRIVATE and inputs.VERSIONS == {"old":"27.0.1","new":"27.0.2"}
    assert targets["old"] == ("52952548523", "5669ed59e2f33d0004cc076e3dfb1892e824be9c",
        "74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a", 1860415488)
    assert targets["new"] == ("53132345678", "a"*40, "b"*64, 1860415489)
    match = module("transport").ALLOW.fullmatch
    for item in ("27.0.1", "27.0.2"):
        assert match("refs/heads/ming/amd64/qa/"+item)
    for item in ("27.0.0","27.0.20","27.0.1/../27.0.2","stable"):
        assert not match("refs/heads/ming/amd64/qa/"+item)


@pytest.mark.parametrize("field,value", [
    ("CI_REPOSITORY","other/ming-os"), ("CI_REF","refs/heads/other"),
    ("CI_SHA","5669ed59e2f33d0004cc076e3dfb1892e824be9c"),
    ("CI_RUN","52952548523"), ("SEALED_MEDIA_HASH","0\n"), ("SEALED_MEDIA_BYTES","128")])
def test_foreign_input_fails_locally(inputs,monkeypatch,field,value):
    monkeypatch.setenv(field,value)
    with pytest.raises(ValueError):
        inputs.read_pins()


def test_media_never_uploaded_as_plaintext():
    workflow = (ROOT/".github/workflows/ming-2702-private.yml").read_text()
    assert 'openssl cms -encrypt -binary -stream' in workflow
    assert 'source_commit==$sha and .new.iso.iso_sha256==$digest' in workflow
    assert '--network none --read-only' in workflow
    assert 'secrets.' not in workflow and 'workflow_dispatch' not in workflow
    assert 'retention-days: 7' in workflow
    for line in workflow.splitlines():
        if 'runner.temp' in line:
            assert not line.rstrip().endswith(('.iso','.qcow2','.pem','/media/'))
