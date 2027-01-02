"""Private channel contract. All accounts, bytes and application callbacks are local fixtures."""
import asyncio
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
from unittest.mock import patch
import pytest

ROOT=Path(__file__).resolve().parents[1]
FOLDER=ROOT/"system/ming-ai"
with patch.object(sys, "path", [str(FOLDER)]+sys.path):
    pytest.importorskip("aiohttp")
    import ming_beta as b
    import ming_beta_manifest as m
    from ming_sca import BetaKeys, SecretTool
client=runpy.run_path(str(ROOT/"apps/ming-updates/beta.py"))
SHA="a"*64
RELEASE="27.0.0-rc.3"
CURRENT="27.0.0-rc.2"


def manifest():
    return {"schema":"ming.update.discovery.v1","channel":"beta","prerelease":True,"architecture":"amd64",
            "capability":m.CAPABILITY,"update_type":"major","delivery":"iso","ready":True,"has_update":True,
            "available":True,"build_id":"2700-rc3-0123456789ab-20261227T000000Z","version":RELEASE,
            "min_version":"26.4.5-preview.1","filename":"ming-os-27.0.0-rc.3-amd64.iso",
            "checksum":SHA,"size":1024**3,"download_url":m.ORIGIN+m.BASE+"/objects/"+SHA}


@pytest.mark.parametrize("bad",("27.0.0","27.0.0-rc.3","27.0.0-rc.5","26.0","27.00.0-rc.4",
                                  "27.0.0-rc.2%0d","27.0.0-rc.03","27.0.0-alpha.1",None))
def test_version_floor_no_downgrade_and_strict_syntax(bad):
    with pytest.raises(m.Error):
        m.ReleasePolicy().verify(json.dumps(manifest()).encode(),bad)


def test_version_order_agrees_with_service():
    order=["26.4.5","27.0.0-preview.2","27.0.0-beta.1","27.0.0-rc.1","27.0.0-rc.10","27.0.0","27.0.1"]
    assert sorted(reversed(order),key=m.version_key)==order
    assert m.version_key("27.0")==m.version_key("27.0.0.0")


@pytest.mark.parametrize("field,value",[("channel","preview"),("prerelease",1),("size",True),("ready",False),
    ("has_update",0),("delivery","patch"),("min_version",RELEASE),("architecture","arm64"),("build_id","../other"),
    ("filename","ming-os-local-fixture-do-not-install.iso"),("patch_script_url","file:///tmp/stage"),
    ("download_url","https://sca-hub.cn@other.example/objects/"+SHA),
    ("download_url",m.ORIGIN+m.BASE+"/objects/"+SHA+"?public=1"),
    ("download_url","https://ming.sca-hub.cn"+m.BASE+"/objects/"+SHA)])
def test_invalid_fields_rejected_before_signature(field,value):
    doc=manifest()
    doc[field]=value
    policy=m.ReleasePolicy()
    with patch.object(policy,"signature",side_effect=AssertionError("must reject metadata first")):
        with pytest.raises(m.Error):
            policy.verify(json.dumps(doc).encode(),CURRENT)


def test_signature_is_required_and_duplicate_keys_fail():
    with pytest.raises(m.Error):
        m.ReleasePolicy().verify(json.dumps(manifest()).encode(),CURRENT)
    for raw in (b'{"size":1,"size":1}', b'{"size":Infinity}', b'{"size":NaN}', b'[]', b'null'):
        with pytest.raises(m.Error):
            m.parse(raw)


def test_only_one_secret_type_and_one_origin(monkeypatch):
    monkeypatch.setenv("MING_BETA_URL","https://another.example")
    monkeypatch.setenv("MING_OTA_PUBLIC_KEY","/tmp/another")
    assert set(BetaKeys.attributes)!=set(SecretTool.attributes)
    assert m.ReleasePolicy.origin=="https://sca-hub.cn"
    assert m.ReleasePolicy.key==Path("/etc/ming-update/ota-release.minisign.pub")
    for bad in ("core.sca.jwt","x"*42,"x"*44,"a"*42+"\n","a"*43+"\n"):
        with pytest.raises(m.Error):
            b.credential(bad)


def test_verified_readback_rejects_tamper_and_length():
    blob=b"no installer"
    expected={"checksum":hashlib.sha256(blob).hexdigest(),"size":len(blob)}
    m.matches(io.BytesIO(blob),expected)
    for bad in (b"no installez",blob[:-1],blob+b"!",b""):
        with pytest.raises(m.Error):
            m.matches(io.BytesIO(bad),expected)


def test_cache_rejects_links_and_retains_unrelated_files(tmp_path):
    folder=m.cache_root(tmp_path,os.getuid(),True)
    unrelated=folder/"normal-user-document"
    unrelated.write_text("unrelated")
    service=b.BetaChannel(None,None)
    service.home=tmp_path
    for name in ["paired","image.part","image.iso","release.json","incoming.json"]:
        b.put(folder,name,b"1\n")
    assert service.enrolled()
    service.purge(marker=True)
    assert list(folder.iterdir())==[unrelated]
    (folder/"image.part").symlink_to(unrelated)
    with pytest.raises(m.Error):
        service.purge()
    assert unrelated.read_text()=="unrelated"


def test_no_device_rejects_discovery_or_content_request(tmp_path):
    chan=b.BetaChannel(None,None)
    chan.home=tmp_path
    for action,params in (("check",{}),("fetch",{"checksum":SHA}),("confirm",{"checksum":SHA}),
                          ("fetch",{"url":"http://127.0.0.1"}),("cancel",{"token":"fake"})):
        with pytest.raises(m.Error):
            asyncio.run(chan.run(action,params,None))


def test_update_panel_never_stages_a_partial_or_unconfirmed_image():
    stage=client["stage"]
    def fail(*_args,**_kwargs):
        raise AssertionError("must not invoke any installer")
    offer=dict(status="available",version=RELEASE,ready=True,size=1024**3,downloaded=1024**3,checksum=SHA)
    for updates in ({"downloaded":42},{"ready":False},{"size":32},{"version":"27.0.0"},{"checksum":".."}):
        with pytest.raises(client["Problem"]):
            stage(dict(offer,**updates),api=fail,spawn=fail)
    with pytest.raises(client["Problem"]):
        stage(offer,api=lambda *_:dict(status="current"),spawn=fail)


def test_confirmation_is_repeated_after_local_authorization():
    checks=[]
    class Process:
        def __init__(self,argv,**kw):
            assert argv==["/usr/bin/pkexec","--disable-internal-agent","/usr/local/sbin/ming-beta-stage",SHA]
            self.stdin=io.BytesIO()
            self.stdout=io.BytesIO(b"RECHECK\nSTAGED\n")
        def __enter__(self):return self
        def __exit__(self,*_): pass
        def wait(self):return 0
    def confirm(action,digest):
        checks.append((action,digest))
        return {"status":"confirmed","checksum":digest}
    offer=dict(status="available",version=RELEASE,ready=True,size=1024**3,downloaded=1024**3,checksum=SHA)
    assert client["stage"](offer,api=confirm,spawn=Process)=={"status":"staged"}
    assert checks==[("confirm",SHA)]*2
    replies=iter((dict(status="confirmed",checksum=SHA),dict(status="blocked")))
    with pytest.raises(client["Problem"]):
        client["stage"](offer,api=lambda *_:next(replies),spawn=Process)


def test_beta_checks_the_embedded_release_flag_before_any_writable_slot(tmp_path):
    import shutil
    import subprocess
    if not shutil.which("jq"):
        pytest.skip("requires jq")
    helper=(FOLDER/"ming-beta-stage").read_text()
    assert '"--require-beta-release","--iso"' in helper
    source=(ROOT/"assets/ming-ota-ab-stage.sh").read_text()
    gate=source.index('if [[ "$REQUIRE_BETA_RELEASE" == true ]]')
    assert source.index('mount -t squashfs -o loop,ro,nosuid,nodev,noexec') < gate < source.index("mount -o rw,")
    expression=source.split("jq -e --arg version",1)[1].split("'",2)[1]
    record={"source_commit":"a"*40,"version":RELEASE,"architecture":"amd64",
            "build_id":manifest()["build_id"],"profile":"beta","release_eligible":True}
    def accepts(changes):
        obj=dict(record,**changes)
        return subprocess.run(["jq","-e","--arg","version",RELEASE,"--arg","build",record["build_id"],expression],
            input=json.dumps(obj).encode(),stdout=subprocess.DEVNULL,check=False).returncode==0
    assert accepts({})
    for changes in ({"release_eligible":False},{"profile":"vm-test"},{"version":CURRENT},
                    {"source_commit":"unknown"},{"build_id":"other"},{"architecture":"arm64"}):
        assert not accepts(changes)
