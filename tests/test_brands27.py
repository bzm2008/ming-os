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
    assert set(src["FEISHU_HOSTS"])=={"lf9-ug-sign.feishucdn.com","lf26-ug-sign.feishucdn.com"}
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
