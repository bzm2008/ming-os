"""Set up an offline updater interoperability test. Never stage or publish an image."""
from pathlib import Path
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile

# C04's exact installer sources. Check the actual candidate payload too.
CLI = "42d5566bcb280d8a5feaf701a7b27e92336a23d178c5194036e6e2b8ac8410f7"
MIRRORS = "2fb540a858b1463f7872252d059f9b823fea8075cb08d71ea66be44bf1527683"
PUBLIC = "a6b66e6d1c7891479ac30e9ef79691a7b036f122421941b966c8295ddf91798a"
SOURCE = "840c035ac465630abb3e45ed395cd2292239c8bb"
TARGET = "52710716424 84ad76c9fafe1da13b44617e6963f26f17b89466 d0d65b5b961a19419282bca0a771155283082fa421ca928f4311609d4bc13d44 1882224640"
OLD = "27.0.0-rc.3"
NEW = "27.0.0"
NOTE = "Ming OS OTA DISPOSABLE OFFLINE CHECK ONLY "
HOME = Path("/sealed")
OUTPUT = Path("/prepared")
ISO = HOME / "ming-os-27.0.0-amd64.iso"


def check(ok):
    if not ok:
        raise ValueError("discovery fixture not bound")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def identity(data, pin):
    check(pin.strip() == TARGET)
    run, commit, value, count = pin.split()
    check(re.fullmatch(r"[1-9][0-9]{6,13}", run) and re.fullmatch(r"[a-f0-9]{40}", commit)
          and re.fullmatch(r"[a-f0-9]{64}", value) and re.fullmatch(r"[1-9][0-9]{9}", count))
    check(commit != SOURCE and 1024**3 < int(count) < 3*1024**3 and data["iso_sha256"] == value
          and data["source_commit"] == commit and data["version"] == NEW and data["architecture"] == "amd64"
          and data["iso_size"] == int(count) and data["profile"] == "release-candidate"
          and data["release_eligible"] is True and data["xiahai_included"] is False
          and re.fullmatch(r"2700-release-" + commit[:12] + r"-[0-9]{8}T[0-9]{6}Z", data["build_id"]))
    return dict(run=run, source_commit=commit, iso_sha256=value, iso_size=int(count), build_id=data["build_id"])


def offer(record, channel):
    check(channel in ("preview", "stable"))
    return dict(schema="ming.update.discovery.v1", channel=channel, prerelease=False, version=NEW,
                build_id=record["build_id"], capability="transactional-slot-v1", ready=True,
                available=True, has_update=True, delivery="iso", update_type="major", architecture="amd64",
                filename=ISO.name, size=record["iso_size"], checksum=record["iso_sha256"],
                download_url="https://downloads.sca-hub.cn/ota/"+record["iso_sha256"]+".iso",
                trusted_comment=NOTE+record["build_id"], release_notes="一次性断网验收，禁止分发。")


def command(*args):
    return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          timeout=160, check=True).stdout


def put(name, data):
    path = OUTPUT / name
    check(path.parent == OUTPUT and not path.is_symlink() and not path.exists())
    with path.open("xb") as stream:
        stream.write(data)
    path.chmod(0o644)


def capsule(record, body):
    # Only an ephemeral test key. Its private half exists in /tmp (tmpfs)
    # during this call only. Nothing from this fixture is a release artifact.
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        keys = Path(tmp)
        public, secret = keys / "test.pub", keys / "test.key"
        command("/usr/bin/minisign", "-G", "-W", "-p", public, "-s", secret)
        check(file_digest(public) != PUBLIC)
        put("test.pub", public.read_bytes())
        docs = {}
        for mode, meta in body.items():
            check(meta["trusted_comment"] == NOTE+record["build_id"])
            message = keys / mode
            canonical = subprocess.run(("/usr/bin/jq", "del(.signature, .minisign_signature)"),
                                      input=json.dumps(meta).encode(), check=True, timeout=5,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
            message.write_bytes(canonical)
            command("/usr/bin/minisign","-S","-s",secret,"-m",message,"-t",meta["trusted_comment"])
            command("/usr/bin/minisign","-V","-p",public,"-m",message)
            docs[mode]=dict(meta, signature=(keys / (mode+".minisig")).read_text())
    check(not secret.exists() and not keys.exists())
    docs["changed"] = dict(docs["preview"], release_notes="合成改动")
    docs["wrong-comment"] = dict(docs["preview"], trusted_comment=NOTE+"another")
    for key,entry in docs.items():
        put(key+".json", (json.dumps(entry, ensure_ascii=False)+"\n").encode())


def main():
    check(__debug__ and sys.flags.isolated and sys.dont_write_bytecode and os.getuid() == os.geteuid() != 0
          and Path("/.dockerenv").is_file() and set(os.listdir("/sys/class/net")) == {"lo"}
          and Path.cwd() == Path("/qa") and not list(OUTPUT.iterdir())
          and OUTPUT.stat().st_uid == os.getuid() and not OUTPUT.stat().st_mode & 0o077)
    for p in (ISO, HOME/"build.json",HOME/"profile.json",HOME/"audit.json"):
        check(p.resolve(strict=True)==p and p.is_file() and os.statvfs(p).f_flag & os.ST_RDONLY)
    rec=json.loads((HOME/"build.json").read_bytes())
    profile=json.loads((HOME/"profile.json").read_bytes())
    record=identity(rec,Path("/qa/request").read_text())
    check(profile["production_signed"] is False and profile["ship_authorized"] is False
          and profile["run"]==int(record["run"]) and json.loads((HOME/"audit.json").read_bytes())["ok"]
          and ISO.stat().st_size==record["iso_size"] and file_digest(ISO)==record["iso_sha256"])
    with tempfile.TemporaryDirectory(dir="/work") as tmp:
        sq=Path(tmp)/"system.sqfs"
        command("/usr/bin/xorriso","-osirrox","on","-indev",ISO,"-extract","/live/filesystem.squashfs",sq)
        def payload(name):
            data=command("/usr/bin/unsquashfs","-cat",sq,name)
            check(0<len(data)<2*1024**2)
            return data
        client=payload("usr/local/bin/ming-update")
        mirrors=payload("usr/lib/ming-os/ming_ota_mirrors.py")
        check(digest(client)==CLI and digest(mirrors)==MIRRORS
              and digest(payload("etc/ming-update/ota-release.minisign.pub"))==PUBLIC
              and payload("etc/ming-version").decode().strip()==NEW)
        embedded=json.loads(payload("etc/ming-os-build.json"))
        check(all(embedded[k]==rec[k] for k in ("build_id","version","source_commit","profile","architecture")))
    put("client",client)
    put("mirrors",mirrors)
    for kind,v,bid in (("c04", OLD, "2700-rc3-840c035ac465-20261228T071309Z"),
                       ("same",NEW,record["build_id"]),("higher","27.0.1","synthetic-future-only")):
        put(kind+"-version",(v+"\n").encode())
        put(kind+"-build",json.dumps({"build_id":bid,"version":v,"architecture":"amd64"}).encode())
    put("receipt.json", json.dumps(dict(record, cli=CLI,mirror=MIRRORS,reference=SOURCE)).encode())
    docs={c:offer(record,c) for c in ("stable","preview")}
    docs["rc"]=dict(docs["stable"],prerelease=True,version=OLD)
    capsule(record,docs)


if __name__=="__main__":
    if sys.argv[1:] == ["pin"]:
        text = Path(__file__).with_name("request").read_text()
        check(text.rstrip("\n") == TARGET and len(text) <= len(TARGET)+1)
        print(TARGET)
    else:
        check(len(sys.argv) == 1)
        main()
