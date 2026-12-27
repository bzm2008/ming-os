"""Fixed-policy verification of Ming OS's opt-in, authenticated ISO channel.

Shared between the unprivileged broker and the independent local staging
operation. No channel, key, destination or executable is supplied by an app.
"""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import tempfile

ORIGIN = "https://sca-hub.cn"
BASE = "/api/onion-update/beta"
CAPABILITY = "ming-os-beta-iso-v1"
PUBKEY = Path("/etc/ming-update/ota-release.minisign.pub")
MAX_JSON = 65536
SHA = re.compile(r"[0-9a-f]{64}")
PART = r"(?:0|[1-9][0-9]{0,5})"
VERSION = re.compile(r"("+PART+r"(?:\."+PART+r"){1,3})(?:-(preview|beta|rc)\.("+PART+r"))?")
NAME = re.compile(r"ming-os-[0-9A-Za-z._-]{1,128}\.iso")
IDENTITY = re.compile(r"[a-zA-Z0-9._-]{1,160}")


class Error(Exception):
    """Only finite, non-sensitive error codes reach UI callers."""
    def __init__(self, code="unverified"):
        super().__init__(code)
        self.code = code


def require(condition, code="unverified"):
    if not condition:
        raise Error(code)


def version_key(value):
    match = VERSION.fullmatch(value) if type(value) is str else None
    require(match, "version")
    number, tag, revision = match.groups()
    components = tuple(int(piece) for piece in number.split("."))
    return (components+(0,)*(4-len(components)), ("preview","beta","rc",None).index(tag), int(revision or 0))


def local_version():
    require(platform.machine()=="x86_64", "unsupported")
    value = Path("/etc/ming-version").read_text(encoding="ascii").strip()
    version_key(value)
    return value


def parse(data):
    def unique(items):
        obj = dict(items)
        require(len(items) == len(obj))
        return obj
    def invalid(_):
        raise Error()
    try:
        require(0 < len(data) <= MAX_JSON)
        obj = json.loads(data.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)
        require(type(obj) is dict)
        return obj
    except (ValueError, RecursionError, OverflowError, UnicodeError) as e:
        raise Error() from e


def private_dir(folder, uid, create=False):
    if create:
        folder.mkdir(mode=0o700,exist_ok=True)
    info=folder.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid==uid and stat.S_IMODE(info.st_mode)==0o700,"storage")


def cache_root(home, uid, create=False):
    require(home.is_absolute() and home.resolve(strict=True)==home and home.stat().st_uid==uid,"storage")
    folder = home/".cache"
    if create:
        folder.mkdir(mode=0o700,exist_ok=True)
    info=folder.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid==uid and not info.st_mode&0o022,"storage")
    beta = folder/"ming-os-beta"
    private_dir(beta,uid,create)
    return beta


def file_stamp(info,uid):
    require(stat.S_ISREG(info.st_mode) and info.st_uid==uid and info.st_nlink==1
            and stat.S_IMODE(info.st_mode)==0o600, "storage")
    return (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns)


class ReleasePolicy:
    origin = ORIGIN
    key = PUBKEY
    verifier = "/usr/bin/minisign"
    jq = "/usr/bin/jq"

    def signature(self, raw, doc):
        sig = doc.get("signature")
        comment = doc.get("trusted_comment")
        require("minisign_signature" not in doc and "minisign_trusted_comment" not in doc)
        require(isinstance(sig,str) and 0<len(sig)<8192 and isinstance(comment,str) and 0<len(comment)<512)
        require(comment.isprintable() and re.fullmatch(r"Ming OS OTA(?:[ :/_-].*)?",comment))
        rows = sig.splitlines()
        require(len(rows)==4 and rows[0].startswith("untrusted comment: ")
                and rows[2]=="trusted comment: "+comment and "\x00" not in sig)
        try:
            key_stat = self.key.lstat()
            require(stat.S_ISREG(key_stat.st_mode) and not key_stat.st_mode & 0o022
                    and 0<key_stat.st_size<=4096 and self.key.resolve()==self.key)
            if self.key==PUBKEY:
                require(key_stat.st_uid==0)
            canonical = subprocess.run([self.jq,"del(.signature, .minisign_signature)"],
                input=raw,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=5,check=True).stdout
            with tempfile.TemporaryDirectory(prefix="ming-check-") as folder:
                message = Path(folder)/"manifest"
                detached = Path(folder)/"signature"
                message.write_bytes(canonical)
                detached.write_bytes(sig.encode("utf-8"))
                subprocess.run([self.verifier,"-V","-q","-p",str(self.key),"-m",str(message),"-x",str(detached)],
                    stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=8,check=True)
        except (OSError,UnicodeError,subprocess.SubprocessError) as e:
            raise Error() from e

    def eligible_image(self, doc):
        # A joint-test text object can never enter the installation path.
        require(32*1024**2<=doc["size"]<=12*1024**3)
        require(doc["build_id"]!="local-synthetic-only" and "fixture" not in doc["filename"].lower())
        require(doc["filename"].startswith("ming-os-"+doc["version"]+"-"))

    def verify(self,raw,current):
        doc=parse(raw)
        require(doc.get("schema")=="ming.update.discovery.v1" and doc.get("channel")=="beta"
                and doc.get("architecture")=="amd64" and doc.get("capability")==CAPABILITY)
        installed=version_key(current)
        if doc.get("available") is False:
            require(doc.get("delivery")=="none" and doc.get("current_version")==current
                    and not any(k in doc for k in ("download_url","signature","version","checksum")))
            return None
        require(doc.get("delivery")=="iso" and doc.get("update_type")=="major"
                and all(doc.get(k) is True for k in ("prerelease","available","ready","has_update")))
        require(not doc.get("error") and not any(key in doc for key in ("patch_script_url","script","command","mirrors","url")))
        require(all(type(doc.get(k)) is str for k in
                    ("checksum","download_url","build_id","filename","min_version","version")))
        require(SHA.fullmatch(doc["checksum"]) and IDENTITY.fullmatch(doc["build_id"])
                and NAME.fullmatch(doc["filename"]) and type(doc.get("size")) is int and doc["size"]>0)
        require(doc["download_url"]==self.origin+BASE+"/objects/"+doc["checksum"])
        target=version_key(doc["version"])
        require(version_key(doc["min_version"]) <= installed < target and target[1] in (1,2), "version")
        self.eligible_image(doc)
        self.signature(raw,doc)
        return doc


def matches(stream, doc, write_to=None, progress=None):
    digest=hashlib.sha256()
    count=0
    while True:
        chunk=stream.read(1024*1024)
        if not chunk:
            break
        count+=len(chunk)
        require(count<=doc["size"], "integrity")
        digest.update(chunk)
        if write_to is not None:
            write_to.write(chunk)
        if progress:
            progress(count)
    require(count==doc["size"] and digest.hexdigest()==doc["checksum"], "integrity")
