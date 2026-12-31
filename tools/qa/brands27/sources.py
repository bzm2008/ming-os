"""Public vendor entry points only. Never serialize grants or mirror an installer."""
import errno
import hashlib
import http.client
from html.parser import HTMLParser
import os
import socket
import ssl
import tempfile
import json
from pathlib import Path
import re
import subprocess
import time
import urllib.error
from urllib.parse import parse_qs, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

WORKBUDDY = "https://www.workbuddy.cn/v2/update?platform=workbuddy-linux-x64-deb"
WB_ROOT = "https://download.codebuddy.cn/"
WPS = ("https://wps-linux-personal.wpscdn.cn/wps/download/ep/Linux2023/30327/"
       "wps-office_12.1.2.30327.AK.preread.sw.Personal_873350_amd64.deb")
WEB = "https://linux.wps.cn/"
# Each tuple binds the page/selector, final public path, expected length,
# and when available the SHA-256 returned directly by the publisher.
MEITU_PAGE = "https://pc.meitu.com/ai-ps"
MEITU_OBJECTS = {
    "meitu-kylin": ("mtxx-x86_64-2.0.4.deb", 96557744),
    "meitu-uos": ("com.meitu.mtxx_2.0.4_x86_64.deb", 57915924),
    "meitu-fangde": ("zkfd_5.0_mtxx-x86_64-2.0.4.deb", 147390304),
}
# Static comparison of previously listed OEM packages only. These are not
# generic Ming OS sources, nor are they authorized for execution or bundling.
# Index and packaged-key consistency was checked in 52715577932, the public
# vendor key lacks an independent confirmation. Do not install the keyring.
OEM_INDEX = "aaae55420f8ffd30058e9891ff58a87d847dadc68bab3cd66cc33ee15000571a"
OEM_BASE = "https://archive2.kylinos.cn/deb/kylin/production/PART-V10-SP1/custom/partner/V10-SP1/"
OEM_OBJECTS = "https://archive2.kylinos.cn/DEB/KYLIN_DEB/"
OEM_REFERENCES = {
    "kylin-prior-feishu": ("bytedance-feishu-stable", "7.72.23-0", 354008304,
        "pool/main/deb/bytedance-feishu-stable/bytedance-feishu-stable_7.72.23-0_amd64.deb",
        "bb1a115e4fbcd2a6480febfa1662aed938099dc058267630e80ea6178cb92d2a"),
    "kylin-prior-baidunetdisk": ("baidunetdisk", "8.9.6", 271680556,
        "pool/main/deb/baidunetdisk/baidunetdisk_8.9.6_amd64.deb",
        "7e83a8a4b7e625ef8bfbed1f70e07e9da5feae65bebf01fe6d0e01f6b9e28cf6"),
    "kylin-prior-qq": ("linuxqq", "3.2.35-54395", 188289372,
        "pool/main/deb/linuxqq/linuxqq_3.2.35-54395_amd64.deb",
        "5ebec97782248b8bfe7def841c11a18db5f31e68da0ed604c0cb3a8a15e65bf9"),
    "kylin-prior-wechat": ("wechat", "4.1.13.23", 258268424,
        "pool/main/deb/wechat/wechat_4.1.13.23_amd64.deb",
        "42e7fe69c13b7fbf282df82c080eb318576bc7856d06292e0550da6e3446d54a"),
    "kylin-prior-workbuddy": ("workbuddy", "5.11.6", 416479704,
        "pool/main/deb/workbuddy/workbuddy_5.11.6_amd64.deb",
        "7112dfad506989003d3e19c78aa3fc10ff665c3abc5787f1078cfac7a41954d4"),
    "kylin-prior-meeting": ("wemeet", "3.26.10.400", 197317508,
        "pool/main/deb/wemeet/extra/1/wemeet_3.26.10.400_amd64.deb",
        "da663ae9c7cac7cf7b88b54f34a398b3a34abd36715231215b5b4062e4606ef5"),
}
STATIC = {
    **{key: (OEM_BASE + path, OEM_OBJECTS + path, size, None)
       for key, (_, _, size, path, _) in OEM_REFERENCES.items()},
    **{key: (MEITU_PAGE, "https://xiuxiupc-dl.meitudata.com/" + filename, size, None)
       for key, (filename, size) in MEITU_OBJECTS.items()},
    # Static discovery only. No redistribution or publisher signature claim.
    "tencent-docs": ("https://docs.qq.com/api/package/get?channel_id=30001&version_id=latest&package_name=TencentDocs-x64.deb",
                     "https://desktop-gz.docs.qq.com/Installer/30001/3.15.0/TencentDocs-x64.deb",387385044,None),
    "mailmaster": ("https://u.163.com/linuxds", "https://res.126.net/dl/client/linuxmail/dashi/mail.deb",
                   103549100,None),
    "wolai": ("", "https://cdn.wostatic.cn/dist/installers/wolai_1.3.5_amd64.deb",67446120,None),
    "wolai-previous": ("", "https://cdn.wostatic.cn/dist/installers/wolai_1.2.12_amd64.deb",63830268,None),
    "brave": ("", "https://brave-browser-apt-release.s3.brave.com/pool/main/b/brave-browser/brave-browser_1.101.68_amd64.deb",
              160326596,"b42cd44a50005c4bae9779ce6376051336722da3de0672fb5260d9c472a0cb25"),
    "brave-previous": ("", "https://brave-browser-apt-release.s3.brave.com/pool/main/b/brave-browser/brave-browser_1.101.67_amd64.deb",
                       160300520,"2c065f91a147dd2aedda38e45e29d485a11bbf1f50f41e64407b4f4075496a36"),
    "115life": ("", "https://down.115.com/client/115pc/lin/115Life_37.3.3.deb",83554944,None),
    "115life-previous": ("", "https://down.115.com/client/115pc/lin/115Life_37.3.2.deb",80812232,None),
    "dida": ("https://dida365.com/static/getApp/download?type=linux_deb_x64",
             "https://cdn.dida365.cn/download/linux/linux_deb_x64/dida-8.0.30-amd64.deb",99743774,None),
    "dida-previous": ("", "https://cdn.dida365.cn/download/linux/linux_deb_x64/dida-8.0.20-amd64.deb",99332550,None),
    "eudic": ("https://www.eudic.net/download/eudic.deb?v=26.11.4",
              "https://static.frdic.com/pkg/eudic.deb",264276708,None),
    "classin": ("https://www.classin.com/sysshare/custom/download_conf.json",
                "https://www.eeo.cn/download/client/classin_6.0.11.2387_amd64.deb",490006784,None),
    "workbuddy": (WORKBUDDY, WB_ROOT+"workbuddy/saas/linux-x64-deb/WorkBuddy-linux-x64-deb-5.11.8.45417984-2cb2a2cb.deb",
                  450449560, "916d1a8e08f33b0b6376d6fe99d30fe3e15ba680a03f7ebe50237ee8d7576a22"),
    "wps": (WEB, WPS, None, None),
    # Public download selector, Linux X64 DEB beta. The opaque field "hash"
    # is release metadata only. It is not a SHA-256 or package signature.
    "feishu": ("https://www.feishu.cn/api/package_info?platform=10",
               "https://lf26-ug-sign.feishucdn.com/ee-appcenter/3f2411ec/Feishu-linux_x64-8.4.23.deb",
               434777920, None),
    "uuyc": ("https://api.nrd.nie.163.com/api/v1/release/dl/8?channel=gwqd",
             "https://a56.gdl.netease.com/nrd-uuyc_4.53.0.8311-1_amd64.deb",54139980,None),
    "dingtalk": ("https://www.dingtalk.com/win/d/qd=linux_amd64",
                 "https://dtapp-pub.dingtalk.com/dingtalk-desktop/xc_dingtalk_update/linux_deb/Release/com.alibabainc.dingtalk_9.0.0.261201001_amd64.deb",
                 395944872,None),
    "youdao-note": ("https://artifact.lx.netease.com/download/ynote-electron/%E6%9C%89%E9%81%93%E4%BA%91%E7%AC%94%E8%AE%B0-web.deb",
                    "https://cowork-common-public-cdn.lx.netease.com/artifact%2F2026%2F11%2F04%2Fdf689d10.deb",202601094,None),
    "qqmusic": ("https://y.qq.com/download/download.js",
                "https://dldir.y.qq.com/ecosfile_plink/music_clntupate/linux/other/qqmusic_1.1.8_amd64.deb",75662164,None),
    "baidunetdisk": (None, "https://pkg-ant.baidu.com/issue/netdisk/LinuxGuanjia/8.11.2/baidunetdisk_8.11.2_amd64.deb",
                     265624332, None),
    "todesk": (None,"https://dl.todesk.com/linux/todesk-v5.2.5.0-amd64.deb",120383888,None),
    "todesk-previous": (None,"https://dl.todesk.com/linux/todesk-v5.2.4.0-amd64.deb",119875128,None),
    "qwenwork": (None,"https://assets.qwenwork.cn/release/latest/qwenworkcn-linux-amd64.deb",373091976,None),
    "codebuddy": (None, WB_ROOT+"aiide/linux-x64/WorkBuddyCode-linux-x64-5.1.0.46905490-03118aa3-cn.deb",253906952,None),
    "codebuddy-previous": (None, WB_ROOT+"aiide/linux-x64/CodeBuddy-linux-x64-5.0.1.46567464-a07a64fb-cn.deb",253797052,None),
}


# Two observed nodes of the same official Linux beta selector, with the
# same path. The project pin comes from the first full byte-for-byte review,
# not the selector's 32-digit metadata and not a publisher signature.
FEISHU_HOSTS = frozenset(("lf26-ug-sign.feishucdn.com","lf9-ug-sign.feishucdn.com","lf3-ug-sign.feishucdn.com", "lf6-ug-sign.feishucdn.com"))
REVIEWED = {
    **{key: item[4] for key, item in OEM_REFERENCES.items()},
    # Re-read the same public bytes as the first download-only receipts
    # from 52714434143. Never use these pins for automatic installation.
    "tencent-docs":"558c9dfebb6e09324c0360f6c27f73601e4176b8a8c00aa9b244d9d51912e584",
    "mailmaster":"97bab6171df06aeea24564551d853900a7c2bbffea53332d707dfc5d08064bfa",
    "meitu-kylin":"ba509dc102bed9a9a82dc31c06b3d5f4944148a10efb32d8b558b42ef0cd3d78",
    "meitu-uos":"573b232af036631a1714a40fe80948afc7fa42079af92f6af47c56115a7d9dd0",
    # Corroboration from the public wolai-bin source recipes, not the
    # publisher, and never authority to execute or add a repository.
    "wolai":"f8e4de9937e20c07b0ab7314c77d8c0024fb68c985e3b34d91924dc374ccfce8",
    "wolai-previous":"fa227fecf5dfa0bdf5e9e44fa05b7af951e57e5e3e4133ba90c459f53fbb571f",
    "feishu":"5212a8706d24c34fdf472850295a8e0d5a2f6843b46274905fbd896474bcbd46",
    "todesk":"4c3e81dec6c441ef7da5178a5a9d16b6e90067d36b55789b08b748b8fcd429b6",
    "todesk-previous":"c25419999601837b788dc9d8ce113e09633913abc9a7d707b5ce4fbb347bb2ff",
}


def require(condition, label):
    if not condition:
        raise ValueError(label)


def validate_url(value, expected, grant=False):
    require(isinstance(value, str) and re.fullmatch(r"[!-~]{1,4096}",value)
            and value.startswith("https://") and "#" not in value and "\\" not in value,
            "bad-url")
    parts=urlsplit(value)
    require(not parts.username and not parts.password and parts.port is None and
            (grant or "?" not in value) and parts._replace(query="").geturl()==expected,"source-changed")
    return value


class BoundRedirect(HTTPRedirectHandler):
    def __init__(self,entry,final):
        self.entry,self.final=entry,final

    def redirect_request(self,req,fp,code,msg,headers,newurl):
        require(self.entry != self.final and req.full_url==self.entry and req.get_method()=="GET",
                "redirect-denied")
        return Request(validate_url(newurl,self.final,True), headers={"User-Agent":"Ming-Store/1"})


def metadata(url):
    limit = 512*1024 if url == MEITU_PAGE else 128*1024
    request=Request(url, headers={"User-Agent":"Ming-Store/1"})
    with build_opener(BoundRedirect(url,url)).open(request,timeout=25) as remote:
        data=remote.read(limit+1)
        require(remote.status==200 and remote.geturl()==url and len(data)<=limit,"metadata")
        return data.decode("utf-8")


class _PublishedX86(HTMLParser):
    """Accept actual anchors only. Never execute the publisher's page or its scripts."""
    def __init__(self):
        super().__init__()
        self.objects = set()

    def handle_starttag(self, tag, attrs):
        urls = [value for key, value in attrs if key=="href" and value]
        if tag=="a" and len(urls)==1 and urls[0].startswith("https://xiuxiupc-dl.meitudata.com/") and "x86_64" in urls[0]:
            self.objects.add(urls[0])


def release(app, read=metadata):
    entry,expected,size,sha=STATIC[app]
    url=entry or expected
    if app in MEITU_OBJECTS:
        require(entry == MEITU_PAGE and sha is None, "identity")
        parser=_PublishedX86()
        parser.feed(read(entry))
        parser.close()
        require(parser.objects == {STATIC[k][1] for k in MEITU_OBJECTS}, "release-changed")
        url=validate_url(expected,expected)
    elif app=="classin":
        rows=json.loads(read(entry))
        require(type(rows) is list and 2<=len(rows)<=256 and all(type(r) is dict for r in rows),"metadata")
        def published(name):
            matches=[r for r in rows if r.get("confName")==name]
            require(len(matches)==1 and matches[0].get("type")=="1","metadata")
            return matches[0].get("confValue")
        require(published("eeocn_linux_amd64_version")=="6.0.11.2387","release-changed")
        url=validate_url(published("eeocn_linux_amd64"),expected)
    elif app=="workbuddy":
        doc=json.loads(read(entry))
        require(doc["version"]==doc["productVersion"]=="5.11.8.45417984" and doc["sha256hash"]==sha,
                "release-changed")
        url=validate_url(doc["url"],expected)
    elif app=="feishu":
        reply=json.loads(read(entry))
        require(type(reply.get("code")) is int and reply["code"]==0, "metadata")
        data=reply["data"]
        require(data.get("version_number")=="Linux-x64-deb@V8.4.23" and
                data.get("hash")=="4e52660e001fb4aaf1f6f53bce493342", "release-changed")
        host=urlsplit(data["download_link"]).netloc
        require(host in FEISHU_HOSTS,"source-changed")
        expected=urlsplit(expected)._replace(netloc=host).geturl()
        url=validate_url(data["download_link"],expected,True)
    elif app=="qqmusic":
        # Interpret only the public JSONP data. No evaluation of downloaded scripts.
        body=read(entry).strip()
        match=re.fullmatch(r"MusicJsonCallback\((\{.*\})\);?",body,re.S)
        require(match,"metadata")
        rows=[row for row in json.loads(match[1],strict=False)["data"] if row["Ftitle"]=="Linux"]
        require(len(rows)==1 and rows[0]["Fversion"].endswith("1.1.8"),"release-changed")
        url=rows[0]["Flink1"]
        # The official public control supplies this temporary redirect. Keep
        # it in memory and do not synthesize or modify any query parameters.
        if isinstance(url, str) and url.startswith("https://c.y.qq.com/"):
            validate_url(url,"https://c.y.qq.com/cgi-bin/file_redirect.fcg",True)
            params=parse_qs(urlsplit(url).query,keep_blank_values=True,strict_parsing=True,max_num_fields=3)
            require(set(params)=={"bid","file","sign"} and params["bid"]==["dldir"]
                    and params["file"]==[urlsplit(expected).path[1:]]
                    and len(params["sign"])==1 and 1<=len(params["sign"][0])<=512,
                    "source-changed")
        else:
            validate_url(url,expected,True)
    return url,expected,size,sha


def browser(dest):
    require(not dest.exists() and not dest.is_symlink(),"occupied")
    result=subprocess.run(["node",str(Path(__file__).with_name("official.cjs")),str(dest)],
                          stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=300)
    if result.returncode:
        # Only record our own fixed stage. Do not export vendor URLs,
        # temporary download parameters, Chrome errors or page text.
        stage=re.fullmatch(rb"official-browser-stop:(boundary|sandboxed-browser|official-page|download-dialog|exact-x64-deb|publisher-response|save-transfer)\n",result.stderr)
        if stage:
            print("wps official browser stage:", stage[1].decode(), flush=True)
    require(result.returncode==0 and result.stdout==b"official-browser-download\n","site-download")
    require(dest.is_file() and not dest.is_symlink() and 0<dest.stat().st_size<=950*1024**2,"size")


def transient_download(error):
    # Do not retry bad certificates, redirects, denied access or changed objects.
    if isinstance(error, urllib.error.HTTPError):
        return error.code in (408, 502, 503, 504)
    if isinstance(error, urllib.error.URLError):
        error = error.reason
    if isinstance(error, ssl.SSLCertVerificationError):
        return False
    if isinstance(error, (TimeoutError, ConnectionResetError, ConnectionAbortedError,
                          http.client.IncompleteRead, ssl.SSLEOFError)):
        return True
    if isinstance(error, socket.gaierror):
        return error.errno == socket.EAI_AGAIN
    return isinstance(error, OSError) and error.errno in (errno.ETIMEDOUT, errno.ECONNRESET)


def fetch_bound(url, expected, size, sha, dest, report, start):
    # One origin, one temporary grant, no log of either the request or its exception.
    # Publish only a complete object, atomically without replacing an existing path.
    require(not os.path.lexists(dest), "occupied")
    ua="Ming-Store/1 (X11; Linux x86_64)"
    for attempt in range(3):
        require(time.monotonic()-start < 380, "limit")
        report["download_attempts"]=attempt+1
        try:
            with tempfile.TemporaryDirectory(prefix="publisher-", dir=str(dest.parent)) as temp:
                partial=Path(temp)/"part"
                checksum=hashlib.sha256()
                with build_opener(BoundRedirect(url,expected)).open(
                        Request(url,headers={"User-Agent":ua}), timeout=45) as data:
                    validate_url(data.geturl(),expected,True)
                    report["response_status"]=data.status
                    length=data.headers.get("Content-Length","")
                    if length.isdigit() and len(length)<12:
                        report["declared_bytes"]=int(length)
                    require(data.status==200 and (not length or length==str(size)), "length")
                    with partial.open("xb") as stream:
                        for chunk in iter(lambda:data.read(256*1024), b""):
                            require(stream.tell()+len(chunk)<=size and time.monotonic()-start<380, "limit")
                            if stream.tell()==0:
                                require(chunk[:8]==b"!<arch>\n", "not-deb")
                            stream.write(chunk)
                            checksum.update(chunk)
                        require(stream.tell()==size, "length")
                require(not sha or checksum.hexdigest()==sha, "hash-mismatch")
                os.link(partial,dest)
            return
        except (OSError, http.client.IncompleteRead) as exc:
            if attempt>=2 or not transient_download(exc) or time.monotonic()-start>325:
                raise
            time.sleep(1 << attempt)


def acquire(app, dest, report):
    report["stage"]="metadata"
    if app in OEM_REFERENCES:
        require(os.getuid()!=0 and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
                and os.environ.get("GITHUB_REPOSITORY")=="bzm2008/ming-os"
                and os.environ.get("GITHUB_REF")=="refs/heads/codex/ming-os-27-release"
                and dest==Path(os.environ["RUNNER_TEMP"])/"packet/official.deb"
                and dest.parent.resolve(strict=True)==dest.parent, "identity")
        report.update(static_only=True,release_hold=True,store_direct_install=False,executed=False,
                      new_application_count=0,source_index_sha256=OEM_INDEX,verification_run=52715577932,
                      source_kind="other-distribution-reference",independently_trusted=False,
                      authorized_for_redistribution=False,update_verified=False)
    if app in ("tencent-docs","mailmaster"):
        report.update(static_only=True, release_hold=True, new_application_count=0,
                      store_direct_install=False, independent_signature_verified=False,
                      authorized_for_redistribution=False, update_verified=False)
    if app in MEITU_OBJECTS:
        report.update(static_only=True, release_hold=True, source_page=MEITU_PAGE, brand="meitu",
                      new_application_count=0, distribution_variant=app.split("-")[1],
                      independent_signature_verified=False, authorized_for_redistribution=False,
                      store_direct_install=False, disk_growth_tested=False, update_verified=False)
    url,expected,size,sha=release(app)
    start=time.monotonic()
    report.update(host=urlsplit(expected).hostname, publisher_sha256=sha,
                  primary_signature_verified=False, stage="download")
    if app=="wps":
        browser(dest)
    elif app=="baidunetdisk":
        import netdisk_public
        require((url,expected,size,sha)==(netdisk_public.ORIGIN,netdisk_public.ORIGIN,netdisk_public.SIZE,None),
                "identity")
        netdisk_public.retrieve(dest,report)
    else:
        fetch_bound(url,expected,size,sha or REVIEWED.get(app),dest,report,start)
    report["stage"]="integrity"
    with dest.open("rb") as stream:
        require(stream.read(8)==b"!<arch>\n","not-deb")
        stream.seek(0)
        actual=hashlib.file_digest(stream,"sha256").hexdigest()
    require(not sha or sha==actual,"hash-mismatch")
    if app in REVIEWED:
        require(REVIEWED[app]==actual,"hash-mismatch")
        report["project_pin_checked"]=True
    report.update(sha256=actual, bytes=dest.stat().st_size,seconds=round(time.monotonic()-start,2),
                  publisher_digest_checked=bool(sha),stage="downloaded",download_verified=True)
