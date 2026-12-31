"""Recheck two immutable vendor releases. No package action or approval."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import ssl
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent/"desktop-pairs27"), str(HERE.parent/"daily27")]
import pins_source
from catalog import require
from review import check_license

REPOS = {"markflowy":"drl990114/MarkFlowy", "thoughts":"wanglin2/mind-map"}
STAGES = ("old","new")
BRANCH = "refs/heads/codex/ming-os-27-0-1"


def read(path):
    def unique(pairs):
        require(len(dict(pairs))==len(pairs),"duplicate-key")
        return dict(pairs)
    require(path.is_file() and path.resolve()==path and 0<path.stat().st_size<256*1024,"invalid-json")
    return json.loads(path.read_bytes(),object_pairs_hook=unique)


def pins(app, payload=None):
    data = read(HERE/"deb-pins.json") if payload is None else payload
    require(set(data)==set(REPOS) and app in REPOS,"application")
    pair = data[app]
    repo = REPOS[app]
    require(set(pair)=={"repository",*STAGES} and pair["repository"]==repo,"wrong-upstream")
    versions=[]
    for stage in STAGES:
        r=pair[stage]
        require(set(r)==set("tag version published_at release_id asset_id url name bytes sha256 commit license_name license_spdx license_sha256 license_bytes".split()),"keys")
        require(re.fullmatch(r"\d{1,6}(?:\.\d{1,6}){2}",r["version"])
                and r["tag"] in (r["version"],"v"+r["version"])
                and all(type(r[k]) is int and 0<r[k]<2**60 for k in ("release_id","asset_id","bytes","license_bytes"))
                and r["bytes"]<=512*1024**2 and r["license_bytes"]<=512*1024
                and all(re.fullmatch("[a-f0-9]{64}",r[k]) for k in ("sha256","license_sha256"))
                and re.fullmatch("[a-f0-9]{40}",r["commit"])
                and r["license_name"] in ("LICENSE","LICENSE.md","LICENSE.txt","COPYING")
                and r["license_spdx"] in ("MIT","Apache-2.0","AGPL-3.0","GPL-3.0")
                and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]{2,151}(?:amd64|x86_64)\.deb",r["name"])
                and r["url"]=="https://github.com/"+repo+"/releases/download/"+r["tag"]+"/"+r["name"],
                "unapproved-source")
        versions.append(tuple(map(int,r["version"].split("."))))
    require(versions[0]<versions[1] and all(pair["old"][k]!=pair["new"][k]
            for k in ("asset_id","release_id","sha256","commit")),"not-two-releases")
    return pair


def selection():
    value=read(HERE/"request.json")
    require(set(value)=={"apps","attempt"} and isinstance(value["apps"],list)
            and 1<=len(value["apps"])<=6 and len(value["apps"])==len(set(value["apps"]))
            and type(value["attempt"]) is int and 1<=value["attempt"]<=99,"request")
    for app in value["apps"]:
        pins(app)
    return value["apps"]


def github(repo, path):
    # The read-only job token is scoped to GitHub's API; never follow a redirect.
    require(repo in REPOS.values() and re.fullmatch(r"(?:releases/\d+|commits/v?\d+\.\d+\.\d+)",path),"api")
    with_token=os.environ.get("GH_TOKEN")
    require(with_token and with_token.isascii() and with_token.isprintable(),"api-environment")
    conn=http.client.HTTPSConnection("api.github.com",timeout=18,context=ssl.create_default_context())
    try:
        conn.request("GET","/repos/"+repo+"/"+path,headers={"Accept":"application/vnd.github+json",
                     "User-Agent":"Ming-Store-pair-review","Authorization":"Bearer "+with_token})
        reply=conn.getresponse()
        require(reply.status==200 and not reply.getheader("Location"),"metadata-http")
        raw=reply.read(4*1024**2+1)
        require(len(raw)<=4*1024**2,"metadata-size")
        return json.loads(raw)
    finally:
        conn.close()


def verify_release(repo,pin,release,commit):
    require(commit["sha"]==pin["commit"] and release["id"]==pin["release_id"]
            and release["draft"] is release["prerelease"] is False
            and release["tag_name"]==pin["tag"] and release["published_at"]==pin["published_at"]
            and release["html_url"]=="https://github.com/"+repo+"/releases/tag/"+pin["tag"],"release-mismatch")
    asset,=[a for a in release["assets"] if a["id"]==pin["asset_id"] or a["name"]==pin["name"]]
    require(asset["id"]==pin["asset_id"] and asset["name"]==pin["name"] and asset["state"]=="uploaded"
            and asset["browser_download_url"]==pin["url"] and asset["size"]==pin["bytes"]
            and asset.get("digest")=="sha256:"+pin["sha256"],"asset-mismatch")


def metadata(pair):
    for stage in STAGES:
        pin,repo=pair[stage],pair["repository"]
        verify_release(repo,pin,github(repo,"releases/"+str(pin["release_id"])),github(repo,"commits/"+pin["tag"]))


def retrieve(pair,folder):
    require(not any("TOKEN" in var or "SECRET" in var or "PASSWORD" in var for var in os.environ)
            and folder.is_dir() and not list(folder.iterdir()) and folder.stat().st_uid==os.getuid()
            and folder.resolve()==folder and not folder.stat().st_mode & 0o077,"download-context")
    for stage in STAGES:
        pin=pair[stage]
        root="https://raw.githubusercontent.com/"+pair["repository"]+"/"
        # Re-read the same license from both the release tag and exact commit.
        for ref in (pin["commit"],pin["tag"]):
            check_license(pin,pins_source.small(root+ref+"/"+pin["license_name"],512*1024))
    for stage in STAGES:
        pin=pair[stage]
        path=folder/(stage+".deb")
        with pins_source.open_url(pin["url"],github=True) as stream, path.open("xb") as out:
            require(stream.getheader("Content-Length")==str(pin["bytes"]),"download-length")
            started=time.monotonic()
            digest=hashlib.sha256()
            remaining=pin["bytes"]
            while remaining:
                data=stream.read(min(remaining,256*1024))
                require(data and time.monotonic()-started<340,"short-download")
                if remaining==pin["bytes"]:
                    require(data.startswith(b"!<arch>\n"),"not-deb")
                out.write(data)
                digest.update(data)
                remaining-=len(data)
            require(not stream.read(1) and digest.hexdigest()==pin["sha256"],"download-integrity")


def inspect(pair,app):
    import socket
    import archive_review
    import pins_inspect
    require(Path("/.dockerenv").is_file() and socket.if_nameindex()==[(1,"lo")] and not Path("/dev/snd").exists(),"isolated")
    result={}
    for stage in STAGES:
        pin=pair[stage]
        path=Path("/packets")/(stage+".deb")
        audit=archive_review.inspect_archive(pins_inspect,path,pin)
        fields=archive_review.package_identity(pins_inspect,path)
        result[stage]=dict(pin=pin,fields=fields,inventory=audit)
    return dict(schema="ming.ecology.pair.v1",app=app,repo=pair["repository"],commit=os.environ["GITHUB_SHA"],
                static_only=True,installed=False,launched=False,upgraded=False,uninstalled=False,
                independent_signature=False,release_approved=False,new_application_count=0,versions=result)


def main():
    require(sys.platform=="linux" and sys.flags.isolated and __debug__ and os.geteuid()==os.getuid()!=0
            and re.fullmatch("[a-f0-9]{40}",os.environ["GITHUB_SHA"]),"private-runner")
    mode=sys.argv[1]
    if mode=="select":
        print("matrix="+json.dumps(selection(),separators=(",",":")))
        return
    app=sys.argv[2]
    require(app in selection(),"not-selected")
    pair=pins(app)
    if mode=="inspect":
        print(json.dumps(inspect(pair,app),sort_keys=True,indent=2))
        return
    require(os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and os.environ.get("GITHUB_ACTIONS")=="true"
            and os.environ.get("GITHUB_REPOSITORY")=="bzm2008/ming-os"
            and os.environ.get("GITHUB_REF")==BRANCH,"ci-only")
    if mode=="metadata":
        metadata(pair)
    elif mode=="fetch":
        retrieve(pair,Path(sys.argv[3]))
    else:
        raise ValueError("unsupported stage")


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        import traceback
        print("Stopped",type(exc).__name__,[(Path(f.filename).name,f.lineno) for f in
              traceback.extract_tb(exc.__traceback__)[-6:]],file=sys.stderr)
        raise SystemExit(1) from None
