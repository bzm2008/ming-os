"""Brand intake contains metadata only, never a trusted installation on its own."""
from pathlib import Path
import json
import runpy

import pytest

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT/"tools/qa/brands27"
src = runpy.run_path(str(FOLDER/"sources.py"))


def test_every_final_path_is_an_exact_https_deb():
    for name, (entry,url,size,checksum) in src["STATIC"].items():
        assert src["validate_url"](url,url) == url and url.endswith(".deb")
        if name != "wps":
            assert 8 < size < 950*1024**2
        for bad in (url+"?signature=x",url+"#foo",url+".other",url.replace("https:","http:"),
                    url.replace("https://","https://someone@"),url+"/..",url+"\n"):
            with pytest.raises(ValueError):
                src["validate_url"](bad,url)
        assert src["validate_url"](url+"?temporary=1",url,True).split("?")[0] == url


def test_workbuddy_requires_publisher_hash_and_full_build_number():
    source,url,size,checksum=src["STATIC"]["workbuddy"]
    obj=dict(url=url,version="5.11.8.45417984",productVersion="5.11.8.45417984",sha256hash=checksum)
    assert src["release"]("workbuddy",lambda _:json.dumps(obj))==(url,url,size,checksum)
    for diff in ({"url":"https://other.test/bin.deb"},{"sha256hash":""},{"productVersion":"6.0"}):
        with pytest.raises(ValueError):
            src["release"]("workbuddy",lambda _:json.dumps(dict(obj,**diff)))


def test_no_installer_upload_or_evaluation():
    w=(ROOT/".github/workflows/ming-27-brand-audit.yml").read_text()
    assert "path: $" + "{{ runner.temp }}/packet/report.json" in w
    assert "persist-credentials: false" in w and "--network none" in w
    assert "secrets." not in w and "sudo " not in w
    assert "--no-sandbox" not in (FOLDER/"official.cjs").read_text()
    assert "eval(" not in (FOLDER/"sources.py").read_text()


def test_feishu_uses_fresh_official_selector_and_fixed_object_not_a_saved_query():
    source,url,size,digest=src["STATIC"]["feishu"]
    assert "?" not in url and digest is None
    assert source=="https://www.feishu.cn/api/package_info?platform=10"
    data=dict(version_number="Linux-x64-deb@V8.4.23",hash="4e52660e001fb4aaf1f6f53bce493342",
              download_link=url+"?fixture=synthetic")
    def select(**changes):
        return src["release"]("feishu",lambda _:json.dumps(dict(code=0,data=dict(data,**changes))))
    assert select()==(data["download_link"],url,size,None)
    secondary = data["download_link"].replace("lf26-","lf9-")
    assert select(download_link=secondary)[1]==secondary.split("?")[0]
    third = data["download_link"].replace("lf26-","lf3-")
    assert select(download_link=third)==(third,third.split("?")[0],size,None)
    assert set(src["FEISHU_HOSTS"])=={"lf9-ug-sign.feishucdn.com","lf26-ug-sign.feishucdn.com","lf3-ug-sign.feishucdn.com", "lf6-ug-sign.feishucdn.com"}
    for change in (dict(hash="0"*32),dict(version_number="new"),
                   dict(download_link=secondary.replace("lf9-","lf8-")),
                   dict(download_link="https://another.test/sample.deb"),dict(download_link=url+".exe")):
        with pytest.raises(ValueError):
            select(**change)


def test_linux_client_real_selector_and_bound_redirect_only():
    _, dest, size, _ = src["STATIC"]["qqmusic"]
    expected = dest.split("dldir.y.qq.com/")[1]
    redirect = "https://c.y.qq.com/cgi-bin/file_redirect.fcg?bid=dldir&file="+expected+"&sign=synthetic"
    def pick(link):
        payload = json.dumps({"data":[dict(Ftitle="Linux",Fversion="最新版:1.1.8",Flink1=link)]})
        return src["release"]("qqmusic",lambda _: "MusicJsonCallback("+payload+");")
    assert pick(redirect) == (redirect,dest,size,None)
    assert pick(dest) == (dest,dest,size,None)
    for bad in (redirect.replace(".deb",".exe"),redirect+"&bid=dldir",redirect+"&evil=yes",
                redirect.replace("c.y.","other."),redirect.replace("https:","http:"),redirect+"#x",
                redirect.replace("sign=synthetic","sign="),redirect.replace("dldir","unknown",1),
                redirect.replace("file_redirect","other_redirect"),redirect.replace("file=", "file=../")):
        with pytest.raises(ValueError):
            pick(bad)
    import urllib.request
    gate = src["BoundRedirect"](redirect,dest)
    request = urllib.request.Request(redirect)
    assert gate.redirect_request(request,None,302,"",{},dest+"?example=1").full_url == dest+"?example=1"
    for bad in (dest.replace("dldir.","new."),dest.replace(".deb",".deb.evil"),redirect):
        with pytest.raises(ValueError):
            gate.redirect_request(request,None,302,"",{},bad)


def test_classin_public_selector_requires_current_linux_arch_and_original_download():
    home,url,size,signature=src["STATIC"]["classin"]
    assert home=="https://www.classin.com/sysshare/custom/download_conf.json"
    assert size==490006784 and signature is None
    version="6.0.11.2387"
    def select(link=url, target=version, extra=()):
        return src["release"]("classin",lambda _:json.dumps([
            dict(confName="eeocn_linux_amd64",confValue=link,type="1"),
            dict(confName="eeocn_linux_arm64",confValue=url,type="1"),
            dict(confName="eeocn_linux_amd64_version",confValue=target,type="1"),*extra]))
    with pytest.raises(ValueError):
        select(extra=[dict(confName="eeocn_linux_amd64",confValue=url,type="1")])
    with pytest.raises(ValueError):
        src["release"]("classin",lambda _: "{}")
    assert select()==(url,url,size,None)
    for link in (url.replace("amd64","arm64"),url+"?temp=1",url.replace("https","http"),
                 url.replace("www.eeo.cn","www.eeo.cn.invalid")):
        with pytest.raises(ValueError):
            select(link)
    with pytest.raises(ValueError):
        select(target="6.0.11.2388")


def test_transient_is_not_identity_or_policy():
    import errno
    import http.client
    import socket
    import ssl
    from urllib.error import URLError, HTTPError
    retry = src["transient_download"]
    assert retry(URLError(socket.gaierror(socket.EAI_AGAIN, "temporary")))
    assert retry(URLError(ConnectionResetError()))
    assert retry(URLError(ssl.SSLEOFError()))
    assert retry(http.client.IncompleteRead(b""))
    assert not retry(URLError(ssl.SSLCertVerificationError()))
    assert not retry(URLError(socket.gaierror(socket.EAI_NONAME, "absent")))
    assert not retry(OSError(errno.ENOSPC,"disk"))
    assert not retry(ValueError("hash-mismatch"))
    for code in (403,404,429,451,503):
        assert retry(HTTPError("https://invalid",code,"",{},None)) == (code==503)


def test_publisher_partial_restart_is_exact_and_never_overwrites(tmp_path, monkeypatch):
    import hashlib
    import io
    from types import SimpleNamespace
    action=src["fetch_bound"]
    url="https://example.org/object"
    payload=b"!<arch>\n"+b"Z"*80
    digest=hashlib.sha256(payload).hexdigest()
    report={}
    dest=tmp_path/"object"
    attempts=[]

    class Data(io.BytesIO):
        headers={"Content-Length":str(len(payload))}
        status=200
        def geturl(self):
            return url
        def read(self,n):
            if len(attempts)==1 and self.tell():
                raise ConnectionResetError()
            return super().read(n)
    def fetch(req,timeout):
        attempts.append(req.full_url)
        return Data(payload)
    clock=SimpleNamespace(monotonic=lambda:0,sleep=lambda _:None)
    monkeypatch.setitem(action.__globals__,"time",clock)
    monkeypatch.setitem(action.__globals__,"build_opener",lambda redirects:SimpleNamespace(open=fetch))
    action(url,url,len(payload),digest,dest,report,0)
    assert attempts==[url,url] and report["download_attempts"]==2
    assert list(tmp_path.iterdir())==[dest] and dest.read_bytes()==payload
    with pytest.raises(ValueError,match="occupied"):
        action(url,url,len(payload),digest,dest,report,0)
    with pytest.raises(ValueError,match="hash-mismatch"):
        action(url,url,len(payload),"a"*64,tmp_path/"second",report,0)
    assert len(attempts)==3 and list(tmp_path.iterdir())==[dest]


def test_meitu_distro_targets_are_one_held_brand_and_must_remain_on_the_official_page():
    targets=src["MEITU_OBJECTS"]
    assert set(targets)=={"meitu-uos","meitu-kylin","meitu-fangde"}
    links=[src["STATIC"][k][1] for k in targets]
    doc="".join('<a href="%s">Linux</a>' % item for item in links)
    for key in targets:
        page, url, expected, sha=src["STATIC"][key]
        assert page=="https://pc.meitu.com/ai-ps"
        assert sha is None and expected>50000000
        assert src["release"](key,lambda _:doc+doc)==(url,url,expected,None)
        for changed in (doc.replace(url,url+"?other"),doc.replace(url,""),doc.replace(url,url+".exe"),
                        doc.replace(url,url.replace("meitudata.com","meitudata.com.invalid")),
                        "<script>"+doc+"</script>", '<span data-href="'+url+'">X</span>'):
            with pytest.raises(ValueError):
                src["release"](key,lambda _:changed)


def test_office_and_mail_follow_only_the_single_official_object():
    from urllib.request import Request
    for key in ("tencent-docs", "mailmaster"):
        url, dest, length, sig=src["release"](key)
        assert url != dest and length in (387385044,103549100) and sig is None
        handler=src["BoundRedirect"](url,dest)
        request=Request(url,headers={"User-Agent":"Ming-Store/1"})
        target=handler.redirect_request(request,None,302,"",{},dest+"?fixture=once")
        assert target.full_url==dest+"?fixture=once"
        with pytest.raises(ValueError):
            handler.redirect_request(target,None,302,"",{},dest)
        with pytest.raises(ValueError):
            handler.redirect_request(request,None,302,"",{},dest.replace(".deb","-other.deb"))


def test_held_desktop_variants_pass_actual_inspection_guard_with_fixed_lengths(tmp_path,monkeypatch):
    import hashlib
    import sys
    import types
    import importlib.util
    spec=importlib.util.spec_from_file_location("held_probe",FOLDER/"probe.py")
    probe=importlib.util.module_from_spec(spec)
    with monkeypatch.context() as imports:
        imports.setattr(sys,"path",list(sys.path))
        imports.setitem(sys.modules,"sources",types.SimpleNamespace(
            STATIC=src["STATIC"],MEITU_OBJECTS=src["MEITU_OBJECTS"],OEM_REFERENCES=src["OEM_REFERENCES"]))
        spec.loader.exec_module(probe)
    obj=tmp_path/"sample.deb"
    obj.write_bytes(b"synthetic non-package")
    # No shell, unpack or execution. The guard around the real inspection
    # path runs against simulated dpkg-deb metadata for every fixed role.
    def control(args, **options):
        assert args[0]=="dpkg-deb" and args[-1]==str(obj)
        return b"test-app\t2.0.4\tamd64\tlibc6\t\t\t\t\t12"
    monkeypatch.setattr(probe.subprocess,"check_output",control)
    monkeypatch.setattr(probe,"check_tree",lambda *_: 512)
    for name in ("mailmaster","tencent-docs",*src["MEITU_OBJECTS"]):
        base=dict(app=name,brand="meitu" if name.startswith("meitu-") else name, metadata_read=False,
                  download_verified=True,sha256=hashlib.sha256(obj.read_bytes()).hexdigest(),installed=False,
                  static_only=True,release_hold=True,new_application_count=0,store_direct_install=False,
                  bytes=src["STATIC"][name][2])
        for changed in (dict(bytes=123),dict(release_hold=False),dict(store_direct_install=True),
                        dict(new_application_count=1),dict(static_only=False)):
            with pytest.raises(ValueError,match="identity"):
                probe.inspect(obj,dict(base,**changed))
        probe.inspect(obj,base)
        assert base["metadata_read"] and base["stage"]=="inspected" and not base["installed"]


def test_oem_reference_is_other_distribution_static_only(tmp_path,monkeypatch):
    import re
    from urllib.request import Request
    monkeypatch.delenv("RUNNER_ENVIRONMENT", raising=False)
    assert set(src["OEM_REFERENCES"]) == {"kylin-prior-"+k for k in
                ("qq","wechat","workbuddy","meeting","feishu","baidunetdisk")}
    assert src["OEM_REFERENCES"]["kylin-prior-feishu"][1:3] == ("7.72.23-0",354008304)
    assert src["OEM_REFERENCES"]["kylin-prior-baidunetdisk"][1:3] == ("8.9.6",271680556)
    for name, (package,version,length,path,digest) in src["OEM_REFERENCES"].items():
        url,target,size,signature=src["release"](name)
        assert name.startswith("kylin-prior-") and package and version and size==length
        assert not signature and re.fullmatch("[0-9a-f]{64}",digest) and src["REVIEWED"][name]==digest
        assert url==src["OEM_BASE"]+path and target==src["OEM_OBJECTS"]+path
        assert path.startswith("pool/main/deb/") and ".." not in path
        original=Request(url)
        guard=src["BoundRedirect"](url,target)
        assert guard.redirect_request(original,None,302,"",{},target).full_url==target
        with pytest.raises(ValueError):
            guard.redirect_request(original,None,302,"",{},target.replace("archive2.","other."))
        with pytest.raises(ValueError,match="identity"):
            src["acquire"](name,tmp_path/"official.deb",{})
    assert not (tmp_path/"official.deb").exists()


def test_oem_mode_buckets_do_not_conflate_group_with_global_writes():
    from pathlib import PurePosixPath
    import tarfile,sys
    from unittest.mock import patch
    with patch.object(sys,"path",sys.path.copy()),patch.dict(sys.modules):
        sys.modules.pop("sources",None)
        count=runpy.run_path(str(FOLDER/"probe.py"))["archive_modes"]
    record={"app":"kylin-prior-feishu"}
    for name,mode,user,group,kind in [
            ("opt/dir",0o775,0,0,tarfile.DIRTYPE),("opt/link",0o777,0,0,tarfile.SYMTYPE),
            ("opt/p.so.1",0o775,0,0,tarfile.REGTYPE),("opt/other",0o770,0,5,tarfile.REGTYPE),
            ("opt/chrome-sandbox",0o777,1000,5,tarfile.REGTYPE),("usr/q.desktop",0o666,0,0,tarfile.REGTYPE)]:
        info=tarfile.TarInfo(name)
        info.uid,info.gid,info.type,info.mode=user,group,kind,mode
        count(info,PurePosixPath(name),record)
    m=record["mode_classes"]
    assert [m[k] for k in ("executable_group_root","executable_other_group","executable_global_write",
          "nonroot_executable","writable_sandbox","writable_libraries","writable_desktop","symlink",
          "group_write_directories")] == [1]*9
    assert m["global_write_directories"]==0 and m["writable_launch_tree"]==4
    other=dict(app="wechat")
    count(info,PurePosixPath(name),other)
    assert "mode_classes" not in other
