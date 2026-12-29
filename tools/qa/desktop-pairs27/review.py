"""CI-only static review stages. The credentialed step cannot download binaries."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import runpy
import ssl
import sys
import urllib.error

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import catalog as policy
from catalog import require

TOKEN = "DESKTOP_PAIR_API_TOKEN"
API = "api.github.com"
MAX_JSON = 4*1024**2


def release_path(app,index):
    require(type(index) is int and index in (0,1),"release-index")
    row=policy.releases(app)[index]
    return f"/repos/{policy.REPOSITORIES[app]}/releases/{row['release_id']}"


def check_metadata(app,index,doc):
    obj=policy.releases(app)[index]
    repo=policy.REPOSITORIES[app]
    base=f"https://github.com/{repo}/releases"
    require(type(doc) is dict and doc.get("id")==obj["release_id"] and doc.get("tag_name")==obj["tag"]
            and doc.get("draft") is doc.get("prerelease") is False
            and doc.get("published_at")==obj["published_at"]
            and doc.get("html_url")==base+"/tag/"+obj["tag"]
            and type(doc.get("assets")) is list and len(doc["assets"])<=1000, "release-mismatch")
    rows=[r for r in doc["assets"] if r.get("id")==obj["asset_id"] or r.get("name")==obj["name"]]
    require(len(rows)==1,"ambiguous-asset")
    asset=rows[0]
    require(asset.get("id")==obj["asset_id"] and asset.get("state")=="uploaded"
            and asset.get("name")==obj["name"] and asset.get("browser_download_url")==obj["url"]
            and asset.get("size")==obj["bytes"] and asset.get("digest")=="sha256:"+obj["sha256"],"asset-mismatch")


def github(app,index):
    # This is the sole credentialed request. No URL arguments, redirects,
    # proxy handlers, auth retry or opener reuse; even the origin is literal.
    path=release_path(app,index)
    value=os.environ.get(TOKEN,"")
    require(1<=len(value)<=4096 and value.isprintable() and value.isascii(),"metadata-auth")
    client=http.client.HTTPSConnection(API,443,timeout=25,context=ssl.create_default_context())
    try:
        client.request("GET",path,headers={"Authorization":"Bearer "+value,
            "Accept":"application/vnd.github+json","User-Agent":"Ming-OS-Pair-Review/1","Accept-Encoding":"identity"})
        response=client.getresponse()
        require(response.status==200 and response.getheader("Location") is None,"metadata-http")
        data=response.read(MAX_JSON+1)
        require(0<len(data)<=MAX_JSON,"metadata-length")
        check_metadata(app,index,json.loads(data))
    finally:
        client.close()


def license_url(app,index):
    lock=policy.releases(app)[index]
    return f"https://raw.githubusercontent.com/{policy.REPOSITORIES[app]}/{lock['tag']}/{lock['license_name']}"


def ente_source_url(index):
    require(type(index) is int and index in (0,1),"release-index")
    row=policy.releases("ente-photos")[index]
    require(row["tag"] in ("v2.0.1","v2.0.0") and row["license_name"]=="LICENSE","split-source")
    return f"https://raw.githubusercontent.com/ente/ente/photos-desktop-{row['tag']}/LICENSE"


def gpl2_structure(body):
    normalized=b" ".join(body.lower().split())
    markers=(b"gnu general public license version 2, june 1991",
             b"terms and conditions for copying, distribution and modification",
             b"no warranty",b"end of terms and conditions")
    return normalized.startswith(markers[0]) and all(marker in normalized for marker in markers[1:])


def check_license(lock,body,app=None):
    require(len(body)==lock["license_bytes"] and hashlib.sha256(body).hexdigest()==lock["license_sha256"],
            "license-identity")
    if lock["license_spdx"]=="NOASSERTION" or app=="xournalpp":
        require(policy.xournal_text(app,lock) and lock in policy.releases("xournalpp")
                and gpl2_structure(body),"tag-license-not-confirmed")
        return "GPL-v2-June-1991-text-only"
    text=b" ".join(body.lower().split())
    tokens={"GPL-3.0":(b"gnu general public license",b"version 3"),
            "AGPL-3.0":(b"gnu affero general public license",b"version 3"),
            "MIT":(b"permission is hereby granted",b"without warranty"),
            "Apache-2.0":(b"apache license",b"version 2.0")}
    require(lock["license_spdx"] in tokens and all(word in text for word in tokens[lock["license_spdx"]]),"license-text")
    return "source-document-matched"


def save(path,record):
    temp=path.with_suffix(".pending")
    with temp.open("x") as f:
        json.dump(record,f,ensure_ascii=False,indent=2)
        f.write("\n")
    temp.replace(path)


def require_runner():
    require(__debug__ and sys.flags.isolated and sys.platform=="linux" and os.getuid()!=0
            and os.environ.get("GITHUB_ACTIONS")=="true"
            and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
            and os.environ.get("GITHUB_REPOSITORY")=="bzm2008/ming-os"
            and os.environ.get("GITHUB_REF")=="refs/heads/codex/ming-os-27-release"
            and re.fullmatch("[0-9a-f]{40}",os.environ.get("GITHUB_SHA","")),"ci")


def verify_sources(app,versions,small):
    # All URLs are constructed from the independently pinned release pairs.
    # The Ente asset repo is distinct from its publishing monorepo.
    rows=policy.releases(app)
    for i,row in enumerate(rows):
        result=check_license(row,small(license_url(app,i),256*1024),app)
        if app=="ente-photos":
            url=ente_source_url(i)
            require(check_license(row,small(url,256*1024),app)==result,"split-source")
            versions[i].update(paired_license_url=url,paired_tag_license_verified=True)
        versions[i]["source_text_evidence"]=result
        versions[i]["source_text_verified"]=True


def public_inputs(app,packets,versions):
    require(not any(key in os.environ for key in (TOKEN,"GH_TOKEN","GITHUB_TOKEN","DAILY27_GITHUB_API_TOKEN")),
            "credential-present")
    source=runpy.run_path(str(policy.DAILY/"pins_source.py"))
    source["guarded_runner"]()
    require(source["GH_BINARY_HOSTS"]=={"github.com","release-assets.githubusercontent.com",
            "objects.githubusercontent.com","github-releases.githubusercontent.com"},"host-scope")
    require(packets.resolve()==packets and packets.is_dir() and packets.stat().st_uid==os.getuid()
            and not packets.stat().st_mode & 0o077 and not list(packets.iterdir()),"packets")
    rows=policy.releases(app)
    # Check both tagged licenses before ever requesting the first large file.
    verify_sources(app,versions,source["small"])
    for i,(key,row) in enumerate(zip(policy.LABELS,rows)):
        result=source["download"](row,packets/(key+".deb"),github=True)
        require(result==dict(size=row["bytes"],sha256=row["sha256"],download_verified=True),"binary-identity")
        versions[i]["bytes_verified"]=True


def execute(mode,app,root):
    require(mode in ("plan","metadata","retrieve","inspect") and app in policy.REPOSITORIES,"stage")
    if mode!="inspect":
        require_runner()
    else:
        require(sys.flags.isolated and sys.platform=="linux" and os.geteuid()!=0 and Path("/.dockerenv").is_file()
                and set(os.listdir("/sys/class/net"))=={"lo"} and TOKEN not in os.environ,"offline-only")
    initial=policy.initial(app)
    report=root/"evidence/report.json"
    if mode=="plan":
        require(not os.path.lexists(report),"occupied")
        initial.update(schema="ming.desktop-pairs.static.v1",source_commit=os.environ["GITHUB_SHA"],
                       lock_sha256=policy.LOCK_DIGEST,
                       stage="selected" if initial["fetch_allowed"] else "skipped", pair_static_verified=False,
                       versions=[dict(row,label=key,release_api="https://"+API+release_path(app,i),
                           license_url=license_url(app,i),release_page=f"https://github.com/{initial['repository']}/releases/tag/{row['tag']}",
                                   source_text_verified=False,release_metadata_verified=False,bytes_verified=False)
                                 for i,(key,row) in enumerate(zip(policy.LABELS,policy.releases(app)))])
        save(report,initial)
        print("fetch="+str(initial["fetch_allowed"]).lower())
        return
    obj=policy.read(report)
    require(initial["fetch_allowed"] and all(obj[k]==v for k,v in initial.items())
            and obj["source_commit"]==os.environ.get("GITHUB_SHA") and obj["stage"]==
            {"metadata":"selected","retrieve":"metadata-verified","inspect":"downloaded"}[mode],"stage-order")
    versions=obj["versions"]
    require(len(versions)==2 and all(all(r.get(k)==v for k,v in lock.items())
            for r,lock in zip(versions,policy.releases(app))),"record-drift")
    try:
        if mode=="metadata":
            for index,item in enumerate(versions):
                github(app,index)
                item["release_metadata_verified"]=True
            obj["stage"]="metadata-verified"
        elif mode=="retrieve":
            require(all(r["release_metadata_verified"] is True for r in versions),"metadata-missing")
            public_inputs(app,root/"packets",versions)
            obj["stage"]="downloaded"
        else:
            require(all(r[k] is True for r in versions for k in
                    ("release_metadata_verified","source_text_verified","bytes_verified")),"unverified")
            if app=="ente-photos":
                require(all(v.get("paired_tag_license_verified") is True and v.get("paired_license_url")==ente_source_url(i)
                            for i,v in enumerate(versions)),"split-source")
            from archive_review import pair
            pair(obj,root/"packets")
            obj["stage"]="inspected"
    except Exception as exc:
        obj.update(stage=mode+"-failed",failure="unverified")
        if isinstance(exc,policy.Refusal):
            # All reasons used here are fixed labels, never arbitrary server or archive text.
            obj["failure"]=str(exc)
        elif isinstance(exc,urllib.error.HTTPError) and 400<=exc.code<=599:
            obj["http_status"]=exc.code
        raise
    finally:
        save(report,obj)


if __name__=="__main__":
    try:
        execute(sys.argv[1],sys.argv[2],Path(sys.argv[3]))
    except Exception:
        raise SystemExit("Static pair review stopped. No package admitted.") from None
