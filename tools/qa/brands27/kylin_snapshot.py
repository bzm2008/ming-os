"""Read pinned public OEM metadata only. Never installs a repository or grants app eligibility."""
import gzip
import hashlib
import http.client
import io
import json
import lzma
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import urlsplit

BASE = "https://archive.kylinos.cn/kylin/KYLIN-ALL/"
PARTNER = "https://archive2.kylinos.cn/deb/kylin/production/PART-V10-SP1/custom/partner/V10-SP1/"
SOURCE = {
    "key.deb": (BASE+"pool/main/k/kylin-keyring/kylin-keyring_2020.07.20_all.deb",6140,
                "7b04cb1a4ab8b02549ae3c941a7f911b8e59cc1b9903ee71591d1eeb8e3d7bb5"),
    "base.release": (BASE+"dists/10.1/InRelease",91914,
                     "794a7464528479f512abceb455a1c153a49fb2a6051dd2036bc707afb41cf2f7"),
    "base.gz": (BASE+"dists/10.1/main/binary-amd64/Packages.gz",3316059,
                "b428cd87864ff675369411ca551dc606088fa40b819ada25753760127b3b4a7e"),
    "partner.release": (PARTNER+"dists/default/InRelease",9331,
                        "5752cae8ab1400d07601d3e1d2f746150ef5e086ca67296ad0f4242d0d313e5e"),
    "partner.gz": (PARTNER+"dists/default/all/binary-amd64/Packages.gz",1512486,
                   "aaae55420f8ffd30058e9891ff58a87d847dadc68bab3cd66cc33ee15000571a"),
}
RING_DIGEST = "b3b477c4f2126efb2bc56997206dc52fd44f3a63a25714b5d31d664564c20a46"
CLAIMED_SIGNER = "33104E0C61AEB52790AB3010F49EC40DDCE76770"
MARK = "20261230-partner-review"
LIMIT = 32*1024**2


def check(value, name):
    if not value:
        raise ValueError(name)


def sha(buf):
    return hashlib.sha256(buf).hexdigest()


def pinned(label, data):
    _,size,expected=SOURCE[label]
    check(len(data)==size and sha(data)==expected,"object-changed")
    return data


def receive(label):
    url,size,_=SOURCE[label]
    u=urlsplit(url)
    check(u.scheme=="https" and u.netloc in ("archive.kylinos.cn","archive2.kylinos.cn")
          and not u.query and not u.fragment, "origin")
    for attempt in range(3):
        conn=http.client.HTTPSConnection(u.netloc, timeout=26,context=ssl.create_default_context())
        try:
            conn.request("GET",u.path,headers={"Accept-Encoding":"identity","User-Agent":"Ming-Store/1"})
            r=conn.getresponse()
            check(r.status==200 and r.getheader("Content-Encoding","identity")=="identity",
                  "unexpected-http-response")
            return pinned(label, r.read(size+1))
        except (TimeoutError, ssl.SSLEOFError, ConnectionResetError):
            if attempt>=2:
                raise
            time.sleep(1+attempt)
        finally:
            conn.close()


def ring_bytes(blob):
    # Parse the one exact public key package in memory. Never extract its filesystem
    # or call package tools. No private key data or other files are used here.
    pinned("key.deb",blob)
    check(blob[:8]==b"!<arch>\n", "not-deb")
    offset=8
    archive=None
    while offset<len(blob):
        head=blob[offset:offset+60]
        offset+=60
        check(len(head)==60 and head[58:]==b"\x60\n","header")
        size=int(head[48:58])
        check(0<size<=len(blob)-offset, "member")
        if head[:16].strip().rstrip(b"/")==b"data.tar.xz":
            check(archive is None, "duplicate")
            archive=blob[offset:offset+size]
        offset+=size+(size%2)
    check(archive is not None and offset==len(blob),"data")
    decoder=lzma.LZMADecompressor(memlimit=24*1024**2)
    raw=decoder.decompress(archive,512*1024)
    check(decoder.eof and not decoder.unused_data and len(raw)<512*1024,"limit")
    paths={"./etc/apt/trusted.gpg.d/kylin-archive-keyring.gpg","./usr/share/keyrings/kylin-archive-keyring.gpg"}
    keys={}
    with tarfile.open(fileobj=io.BytesIO(raw),mode="r:") as members:
        for item in members:
            if item.name in paths:
                check(item.name not in keys and item.isfile() and item.size==2259,"key-file")
                data=members.extractfile(item).read(2260)
                check(sha(data)==RING_DIGEST,"ring-changed")
                keys[item.name]=data
    check(set(keys)==paths and len(set(keys.values()))==1, "ring-identity")
    return next(iter(keys.values()))


def signature(status, rc):
    fields=[line.split() for line in status.splitlines() if line.startswith("[GNUPG:] ")]
    codes=[row[1] for row in fields if len(row)>1]
    denied={"BADSIG","ERRSIG","EXPKEYSIG","EXPSIG","REVKEYSIG","NO_PUBKEY","KEYEXPIRED","NODATA","FAILURE"}
    valid=[row[2] for row in fields if len(row)>2 and row[1]=="VALIDSIG"]
    return dict(valid_with_packaged_key=rc==0 and not (set(codes)&denied) and codes.count("GOODSIG")==1
                and len(valid)==1 and bool(re.fullmatch("[0-9A-F]{40}",valid[0])),
                matches_claimed_signer=valid==[CLAIMED_SIGNER],
                no_matching_key="NO_PUBKEY" in codes,rejected_status=bool(set(codes)&denied))


def hash_line(text,file,content):
    pattern=r"^ ([a-f0-9]{64})[ \t]+([0-9]+)[ \t]+"+re.escape(file)+r"$"
    found=re.findall(pattern,text,re.M)
    check(found==[(sha(content),str(len(content)))],"index-pair")


def packages(data):
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
        expanded=stream.read(LIMIT+1)
    check(len(expanded)<=LIMIT, "index-size")
    for stanza in expanded.split(b"\n\n"):
        row={}
        for line in stanza.splitlines():
            key, sep, value = line.partition(b": ")
            if sep and key in (b"Package",b"Version",b"Architecture",b"Size",b"SHA256",b"Filename"):
                check(key not in row,"duplicate-field")
                row[key]=value
        if row:
            yield row


def key_record(data):
    obj,=[r for r in packages(data) if r.get(b"Package")==b"kylin-keyring" and r.get(b"Version")==b"2020.07.20"]
    url,size,value=SOURCE["key.deb"]
    check(obj.get(b"Architecture")==b"all" and obj.get(b"Size")==str(size).encode() and
          obj.get(b"SHA256")==value.encode() and obj.get(b"Filename")==url[len(BASE):].encode(), "key-record")


def offline(folder,report):
    check(Path("/.dockerenv").is_file() and os.listdir("/sys/class/net")==["lo"]
          and folder==Path("/snapshot") and os.statvfs(folder).f_flag & os.ST_RDONLY,"disposable-only")
    items={name:pinned(name,(folder/name).read_bytes()) for name in SOURCE}
    key=ring_bytes(items["key.deb"])
    report.update(keyring_pair_checked=True,keyring_sha256=RING_DIGEST)
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        ring=Path(tmp)/"archive.gpg"
        with ring.open("xb") as f:f.write(key)
        for name,component in (("base","main"),("partner","all")):
            result=subprocess.run(["/usr/bin/gpgv","--homedir",tmp,"--keyring",str(ring),
                                   "--status-fd=1",str(folder/(name+".release"))],
                                  env={"HOME":tmp,"PATH":"/usr/bin:/bin","LC_ALL":"C"},
                                  stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                                  timeout=16,check=False)
            check(len(result.stdout)<=32768,"status")
            proof=signature(result.stdout.decode("utf-8","replace"),result.returncode)
            content=items[name+".gz"]
            hash_line(items[name+".release"].decode("utf-8"),component+"/binary-amd64/Packages.gz",content)
            report[name]=dict(proof, release_sha256=sha(items[name+".release"]), index_sha256=sha(content),
                              index_bytes=len(content), hash_link=True)
    key_record(items["base.gz"])
    report.update(base_key_reference_matches=True,comparison_complete=True,
        consistent_with_packaged_key=all(report[k]["valid_with_packaged_key"] for k in ("base","partner"))
            and report["partner"]["matches_claimed_signer"])


def main():
    check(sys.flags.isolated and sys.dont_write_bytecode and os.getuid()==os.geteuid()!=0,"isolation")
    if sys.argv[1:2]==["capture"]:
        check(os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
              and os.environ.get("GITHUB_REPOSITORY")=="bzm2008/ming-os"
              and os.environ.get("GITHUB_REF")=="refs/heads/codex/ming-os-27-release"
              and os.environ.get("RUNNER_TEMP")=="/home/runner/work/_temp", "ci")
        folder=Path(os.environ["RUNNER_TEMP"])/"kylin-snapshot"
        folder.mkdir(mode=0o700)
        for label in SOURCE:
            print(label,flush=True)
            with (folder/label).open("xb") as f:f.write(receive(label))
    elif sys.argv[1:]==["verify"]:
        report=dict(schema="ming.kylin.public-metadata.v1",observation=MARK,network="none",
                    installation=False,repository_added=False,publisher_authorization=False,
                    independently_trusted=False,applications_fetched=0,eligible=0,comparison_complete=False)
        offline(Path("/snapshot"),report)
        print(json.dumps(report,sort_keys=True))
    else:
        raise ValueError("mode")


if __name__=="__main__":
    main()
