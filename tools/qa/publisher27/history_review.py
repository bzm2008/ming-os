"""Read only four verified publisher refs and their immediate metadata ancestors."""
import base64
import configparser
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.request

PINS = {
    "net.xmind.XMind": ("XMIND LTD.", "xmind.net", "LicenseRef-proprietary", "25.08"),
    "com.rustdesk.RustDesk": ("RustDesk", "rustdesk.com", "AGPL-3.0-only", "25.08"),
    "md.obsidian.Obsidian": ("Obsidian", "obsidian.md", "LicenseRef-proprietary=https://obsidian.md/eula", "26.08"),
    "org.onlyoffice.desktopeditors": ("ONLYOFFICE", "onlyoffice.org", "AGPL-3.0-only", "25.08"),
}
REMOTE = "ming-flathub"
URL = "https://dl.flathub.org/repo/"
KEY = "8bdc20abc4e19c0796460beb5bfe0e7aa4138716999e19c6f2dbdd78cc41aeaa"
HOME = Path("/tmp/disposable-publisher")
SHA = re.compile(r"[0-9a-f]{64}")


def check(ok):
    if not ok:
        raise ValueError("unconfirmed")


def publisher(app, data):
    name, domain, license_id, version = PINS[app]
    meta = data["metadata"]
    prefix = "flathub::verification::"
    check(data["id"] == app and data["type"] == "desktop-application" and data["is_eol"] is False
          and data["developer_name"] == name and data["project_license"] == license_id
          and data["is_free_license"] is (license_id == "AGPL-3.0-only")
          and meta[prefix+"verified"] is True and meta[prefix+"method"] == "website"
          and meta[prefix+"website"] == domain and data["bundle"]["type"] == "flatpak"
          and data["bundle"]["runtime"] == "org.freedesktop.Platform/x86_64/" + version
          and data["bundle"]["value"] == "app/" + app + "/x86_64/stable")
    return data["bundle"]["value"]


class Strict(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError("redirect")


def fetch(url, limit):
    with urllib.request.build_opener(Strict()).open(url,timeout=22) as response:
        raw=response.read(limit+1)
        check(response.status == 200 and response.url == url and 0 < len(raw) <= limit)
        return raw


def ini(text):
    parser=configparser.ConfigParser(interpolation=None,delimiters=("=",))
    parser.optionxform=str
    parser.read_string(text)
    check(not parser.defaults())
    return parser


class FlatpakError(Exception):
    pass


def stopped(exc):
    return str(exc) if isinstance(exc,FlatpakError) else type(exc).__name__


def run(*args):
    check(args[0] in ("remote-add","remote-info","list"))
    p=subprocess.run(["/usr/bin/flatpak",args[0],"--user",*args[1:]], stdin=subprocess.DEVNULL,
                     stdout=subprocess.PIPE, stderr=subprocess.PIPE,timeout=70,check=False)
    if p.returncode:
        # No flatpak output, URLs or exception strings in CI.
        code = next((label for label, marker in (
            ("option", b"unknown option"), ("timeout", b"timed out"), ("signature", b"signature"),
            ("certificate", b"certificate"), ("key", b"keyring"), ("missing", b"not found"),
            ("denied", b"permission denied"), ("history", b"no such ref"),
            ("transport", b"download")) if marker in p.stderr.lower()), "other")
        raise FlatpakError(args[0]+"-"+code)
    check(len(p.stdout) <= 1048576)
    return p.stdout.decode().strip()


def source():
    cfg=ini(fetch(URL+"flathub.flatpakrepo",16384).decode())["Flatpak Repo"]
    check(cfg["Url"]==URL)
    key=base64.b64decode(cfg["GPGKey"],validate=True)
    check(hashlib.sha256(key).hexdigest()==KEY)
    path=HOME/"repo.gpg"
    with path.open("xb") as out:
        out.write(key)
    run("remote-add","--no-use-for-deps","--gpg-import="+str(path),REMOTE,URL)
    repo=HOME/".local/share/flatpak/repo"
    remote=ini((repo/"config").read_text())['remote "'+REMOTE+'"']
    check(remote["url"]==URL and remote["gpg-verify"]==remote["gpg-verify-summary"]=="true")
    check(not any(s in remote for s in ("gpgkeypath","contenturl","metalink","mirrorlist","tls-permissive","proxy")))
    check(not run("list","--columns=ref"))


def permissions(text, app):
    config=ini(text)
    check(config["Application"]["name"]==app)
    runtime=config["Application"]["runtime"]
    check(re.fullmatch(r"org\.freedesktop\.Platform/x86_64/[0-9.]+",runtime))
    ctx=dict(config["Context"])
    policy={k:dict(config[k]) for k in config.sections() if k in (
        "Context","Session Bus Policy","System Bus Policy","Environment") or k.startswith("Policy ")}
    fields={k:set(v.split(";")) for k,v in ctx.items()}
    fs=fields.get("filesystems",set())
    return dict(runtime=runtime,metadata_sha256=hashlib.sha256(text.encode()).hexdigest(),
                policy_sha256=hashlib.sha256(json.dumps(policy,sort_keys=True).encode()).hexdigest(),
                home=bool(fs & {"home","home:ro","home:create"}), host=bool(fs & {"host","host:ro"}),
                external_media=any(f.split(":")[0] in ("/media","/run/media") for f in fs),
                network="network" in fields.get("shared",set()), audio="pulseaudio" in fields.get("sockets",set()),
                all_devices="all" in fields.get("devices",set()),filesystem_entries=len(fs-{""}))


def inspect(app, result):
    result.update(stage="publisher")
    meta=fetch("https://flathub.org/api/v2/appstream/"+app,1048576)
    ref=publisher(app,json.loads(meta))
    result.update(stage="current",reference=ref,publisher_sha256=hashlib.sha256(meta).hexdigest(),
                  publisher=PINS[app][0],domain=PINS[app][1],license=PINS[app][2],history=[])
    current=run("remote-info","--show-commit",REMOTE,ref)
    check(SHA.fullmatch(current))
    for idx in range(3):
        result["stage"]="metadata-"+str(idx)
        text=run("remote-info","--show-metadata","--commit="+current,REMOTE,ref)
        result["history"].append(dict(commit=current,**permissions(text,app)))
        if idx==2:
            break
        result["stage"]="parent-"+str(idx)
        parent=run("remote-info","--show-parent","--commit="+current,REMOTE,ref)
        check(SHA.fullmatch(parent) and parent not in {r["commit"] for r in result["history"]})
        current=parent
    result.update(stage="metadata-read",same_permissions=len({r["policy_sha256"] for r in result["history"]})==1)


def main():
    check(sys.flags.isolated and __debug__ and os.getuid()==os.geteuid()==10001 and sys.platform=="linux"
          and Path("/.dockerenv").is_file() and Path.home()==HOME and not HOME.exists()
          and not os.environ.get("GH_TOKEN") and not os.environ.get("GITHUB_TOKEN") and len(sys.argv)==1)
    HOME.mkdir(mode=0o700)
    out=dict(stage="key-and-source",metadata_only=True,applications={},installed=False,executed=False,
             upgrade_verified=False,new_application_count=0,release_approved=False)
    try:
        source()
        out.update(source_gpg_checks=True,stage="refs")
        for app in PINS:
            row=out["applications"][app]={}
            try:
                inspect(app,row)
            except Exception as exc:
                row["stop"]=stopped(exc)
        check(not run("list","--columns=ref"))
        out.update(stage="complete",empty_deployment=True)
    except Exception as exc:
        out["stop"]=stopped(exc)
    print(json.dumps(out,sort_keys=True))
    return int(out["stage"]!="complete" or any(r["stage"]!="metadata-read" for r in out["applications"].values()))


if __name__=="__main__":
    raise SystemExit(main())
