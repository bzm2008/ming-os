"""Optional unprivileged Ming OTA v1 hybrid transport, never an update authority."""
from dataclasses import dataclass
import ctypes
import fcntl
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from urllib.parse import parse_qs, urlsplit

BASE = "https://downloads.sca-hub.cn/ota/"
# Discovery and immutable payloads have disjoint, exact authorities.
NATIVE_TRACKER = "https://ming.sca-hub.cn/ota/tracker/announce"
WEB_TRACKER = "wss://ming.sca-hub.cn/ota/tracker/ws"
COMMENT = "Ming OS OTA Torrent v1"
MAX_META = 2 * 1024**2
MAX_ISO = 8 * 1024**3
RESERVE = 32 * 1024**2
HEX64 = re.compile(r"[a-f0-9]{64}")
HEX40 = re.compile(r"[a-f0-9]{40}")
NAME = re.compile(r"ming-os-[A-Za-z0-9._-]+\.iso")


class Refused(ValueError):
    pass


class Cancelled(Exception):
    pass


def require(test, reason):
    if not test:
        raise Refused(reason)


def bencode(value):
    if type(value) is int:
        return b"i" + str(value).encode("ascii") + b"e"
    if type(value) is bytes:
        return str(len(value)).encode("ascii") + b":" + value
    if type(value) is list:
        return b"l" + b"".join(map(bencode, value)) + b"e"
    if type(value) is dict and all(type(key) is bytes for key in value):
        return b"d" + b"".join(bencode(key) + bencode(value[key]) for key in sorted(value)) + b"e"
    raise Refused("unsupported bencode")


def bdecode(raw):
    require(type(raw) is bytes and 0 < len(raw) <= MAX_META, "torrent too large")
    cursor = 0
    nodes = 0

    def parse(depth):
        nonlocal cursor, nodes
        nodes += 1
        require(depth <= 16 and nodes <= 1024 and cursor < len(raw), "invalid bencode tree")
        char = raw[cursor:cursor+1]
        if char in (b"d", b"l"):
            cursor += 1
            result = {} if char == b"d" else []
            last = None
            while raw[cursor:cursor+1] != b"e":
                if type(result) is list:
                    result.append(parse(depth+1))
                else:
                    key = parse(depth+1)
                    require(type(key) is bytes and (last is None or last < key), "duplicate or unordered key")
                    last = key
                    result[key] = parse(depth+1)
            cursor += 1
            return result
        if char == b"i":
            end = raw.find(b"e", cursor+1, cursor+22)
            require(end != -1, "invalid integer")
            digits = raw[cursor+1:end]
            require(re.fullmatch(rb"0|[1-9][0-9]{0,18}",digits), "noncanonical integer")
            cursor = end+1
            return int(digits)
        end = raw.find(b":", cursor, cursor+10)
        require(end != -1, "invalid byte length")
        digits = raw[cursor:end]
        require(re.fullmatch(rb"0|[1-9][0-9]{0,7}",digits), "noncanonical byte length")
        start = end+1
        cursor = start + int(digits)
        require(cursor <= len(raw), "truncated bencode")
        return raw[start:cursor]

    result = parse(0)
    require(cursor == len(raw) and bencode(result) == raw, "noncanonical or trailing metadata")
    return result


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "duplicate JSON field")
            result[key] = value
        return result
    require(len(raw) <= 256*1024, "JSON too large")
    doc = json.loads(raw, object_pairs_hook=pairs)
    require(type(doc) is dict, "invalid JSON")
    return doc


def verify_json(raw, public_key, *, descriptor=False):
    doc = strict_json(raw)
    signature = doc.get("signature") or doc.get("minisign_signature")
    comment = doc.get("trusted_comment") or doc.get("minisign_trusted_comment")
    require(type(signature) is str and 0 < len(signature) <= 4096
            and type(comment) is str and (comment == COMMENT if descriptor else
                re.fullmatch(r"Ming OS OTA(?:[ :/_-].*)?",comment)), "wrong release signature namespace")
    require(public_key.is_file() and not public_key.is_symlink(), "missing release key")
    with tempfile.TemporaryDirectory(prefix="ming-ota-signed-") as temp:
        msg, sig = Path(temp)/"body", Path(temp)/"body.minisig"
        msg.write_bytes(subprocess.check_output(["jq","del(.signature, .minisign_signature)"], input=raw, timeout=10))
        sig.write_text(signature.rstrip("\n")+"\n",encoding="utf-8")
        check = subprocess.run(["minisign","-V","-q","-p",str(public_key),"-m",str(msg),"-x",str(sig)],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        require(check.returncode == 0, "release signature refused")
    return doc


@dataclass(frozen=True)
class Release:
    name: str
    size: int
    sha256: str
    url: str

    @property
    def torrent_url(self):
        return BASE+self.sha256+".torrent"


def release_origin(release):
    require(release.url in (BASE+release.sha256+".iso","https://downloads.sca-hub.cn/"+release.name),
            "ISO web seed is outside the R2 authority")


def https_role(url):
    """Recognize only the two exact HTTPS roles, never a domain-wide allowlist."""
    require(type(url) is str, "invalid HTTPS target")
    if url.startswith(NATIVE_TRACKER+"?"):
        query=url[len(NATIVE_TRACKER)+1:]
        require(0<len(query)<=4096 and all(32<ord(c)<127 and c not in ("#",chr(92)) for c in query),
                "invalid tracker query")
        return "tracker"
    match=re.fullmatch(re.escape(BASE)+r"[a-f0-9]{64}\.(iso|torrent|torrent\.json)",url)
    if match:
        return {"iso":"iso","torrent":"torrent","torrent.json":"descriptor"}[match[1]]
    if re.fullmatch(r"https://downloads\.sca-hub\.cn/ming-os-[A-Za-z0-9._-]+\.iso",url):
        return "iso"
    raise Refused("HTTPS target outside its fixed authority")


def from_manifest(doc):
    version=doc.get("version") or doc.get("latest_version")
    require(type(version) is str and re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}[A-Za-z0-9._-]*",version),
            "invalid release")
    name=doc.get("filename") or doc.get("iso_name") or ("ming-os-"+version+".iso")
    size=doc.get("size")
    digest=doc.get("checksum") or doc.get("sha256")
    require(type(name) is str and NAME.fullmatch(name) and type(size) is int and 0 < size <= MAX_ISO
            and type(digest) is str and HEX64.fullmatch(digest.lower()),"invalid ISO identity")
    require(doc.get("schema") == "ming.update.discovery.v1" and doc.get("ready",True) is True
            and doc.get("update_type","major") == "major"
            and doc.get("has_update",doc.get("update_available",doc.get("available"))) is True,
            "not a ready major release")
    digest=digest.lower()
    urls=[doc.get("download_url"),doc.get("url")]
    mirrors=doc.get("download_mirrors",[])
    require(type(mirrors) is list and len(mirrors)<=8,"invalid mirror list")
    allowed=(BASE+digest+".iso","https://downloads.sca-hub.cn/"+name)
    url=next((x for x in allowed if x in urls+mirrors),None)
    require(url is not None,"no signed official HTTPS web seed")
    return Release(name,size,digest,url)


@dataclass(frozen=True)
class Metadata:
    infohash: str
    native_trackers: list
    piece_size: int
    pieces: bytes
    info: dict


def validate_metainfo(raw, doc, release):
    release_origin(release)
    require(type(doc.get("schema_version")) is int and doc["schema_version"]==1
            and doc.get("iso_sha256")==release.sha256 and doc.get("filename")==release.name
            and type(doc.get("size")) is int and doc["size"]==release.size
            and doc.get("trusted_comment")==COMMENT and doc.get("torrent_url")==release.torrent_url
            and doc.get("torrent_sha256")==hashlib.sha256(raw).hexdigest()
            and type(doc.get("infohash")) is str and HEX40.fullmatch(doc["infohash"]),
            "signed torrent does not match authorized release")
    meta=bdecode(raw)
    require(type(meta) is dict and set(meta) <= {b"info",b"announce",b"announce-list",b"url-list",
            b"creation date",b"created by",b"comment",b"encoding"}, "unsupported torrent metadata")
    info=meta.get(b"info")
    require(type(info) is dict and {b"name",b"length",b"piece length",b"pieces"} <= set(info)
            and set(info)<={b"name",b"length",b"piece length",b"pieces",b"private"}
            and info[b"name"]==release.name.encode("ascii") and type(info[b"length"]) is int
            and info[b"length"]==release.size and info.get(b"private",0) in (0,1),
            "not the authorized single file v1 torrent")
    size,pieces=info[b"piece length"],info[b"pieces"]
    require(type(size) is int and 16384<=size<=4*1024**2 and not size&(size-1)
            and type(pieces) is bytes and len(pieces)==20*((release.size+size-1)//size),
            "invalid piece list")
    require(hashlib.sha1(bencode(info)).hexdigest()==doc["infohash"],"infohash mismatch")
    announce, tiers = meta.get(b"announce"), meta.get(b"announce-list")
    require(type(announce) is bytes and type(tiers) is list and 1<=len(tiers)<=8
            and all(type(t) is list and 1<=len(t)<=8 and all(type(u) is bytes for u in t) for t in tiers),
            "invalid tracker set")
    urls=[u.decode("ascii") for tier in tiers for u in tier]
    require(announce.decode("ascii") in urls and set(urls)=={NATIVE_TRACKER,WEB_TRACKER} and len(urls)==len(set(urls)),
            "unexpected tracker")
    seed=meta.get(b"url-list")
    require(seed in (release.url.encode("ascii"),[release.url.encode("ascii")]),"unbound HTTPS web seed")
    return Metadata(doc["infohash"],[NATIVE_TRACKER],size,pieces,info)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def open_https(url, headers=None):
    role=https_role(url)
    require((role=="iso" and set(headers or {})=={"Range"}) or
            (role!="iso" and not headers), "HTTPS request outside its role")
    return urllib.request.build_opener(NoRedirect()).open(
        urllib.request.Request(url,headers={"Accept-Encoding":"identity","User-Agent":"Ming-OS-OTA",**(headers or {})}),
        timeout=12)


def fetch(url, limit, *, opener=open_https):
    require(https_role(url) in ("descriptor","torrent"), "not a torrent metadata authority")
    deadline=time.monotonic()+30
    body=bytearray()
    with opener(url) as response:
        require(response.status==200 and response.geturl()==url and
                response.headers.get("Content-Encoding","identity")=="identity","invalid HTTPS metadata response")
        while True:
            require(time.monotonic()<deadline,"metadata deadline")
            block=response.read(min(65536,limit+1-len(body)))
            if not block:
                break
            body.extend(block)
            require(len(body)<=limit,"oversized HTTPS metadata")
    return bytes(body)


def safe_file(path, *, absent=True):
    if not os.path.lexists(path):
        require(absent,"missing payload")
        return False
    st=path.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_uid==os.geteuid() and st.st_nlink==1 and st.st_mode&0o022==0,
            "unsafe partial file")
    return True


def complete(path, release):
    if not safe_file(path) or path.stat().st_size!=release.size:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()==release.sha256


def prefix(path, metadata, release):
    if not safe_file(path):
        return 0
    total=0
    with path.open("rb") as stream:
        for i in range(0,len(metadata.pieces),20):
            length=min(metadata.piece_size,release.size-total)
            chunk=stream.read(length)
            if len(chunk)!=length or hashlib.sha1(chunk).digest()!=metadata.pieces[i:i+20]:
                break
            total+=length
    return total


def salvage_prefix(source, target, metadata, release):
    new=prefix(source,metadata,release)
    old=target.stat().st_size if safe_file(target) else 0
    if new<=old or (new==release.size and not complete(source,release)):
        return 0
    with source.open("r+b") as out:
        out.truncate(new)
        out.flush()
        os.fsync(out.fileno())
    os.replace(source,target)
    return new


def private_dir(path):
    if not os.path.lexists(path):
        path.mkdir(mode=0o700)
    st=path.lstat()
    require(stat.S_ISDIR(st.st_mode) and st.st_uid==os.geteuid() and st.st_mode&0o077==0,
            "unsafe hybrid directory")


def seed_prefix(source,dest,metadata,release):
    if safe_file(dest):
        return
    length=prefix(source,metadata,release)
    if length==0:
        return
    with source.open("rb") as original, dest.open("xb") as out:
        while length:
            block=original.read(min(length,1024**2))
            require(bool(block),"partial changed during resume")
            out.write(block)
            length-=len(block)
        out.flush()
        os.fsync(out.fileno())


class Gateway(socketserver.ThreadingMixIn,http.server.HTTPServer):
    daemon_threads=True
    block_on_close=False

    def handle_error(self,request,client_address):
        pass


class WebSeed(http.server.BaseHTTPRequestHandler):
    protocol_version="HTTP/1.1"

    def log_message(self,*args):
        pass

    def do_HEAD(self):
        self.reply(True)

    def do_GET(self):
        if urlsplit(self.path).path==self.server.tracker_path:
            self.announce()
        else:
            self.reply(False)

    def announce(self):
        origin=self.server
        if not origin.tracker_slots.acquire(blocking=False):
            self.send_error(503)
            return
        sent=False
        try:
            query=urlsplit(self.path).query
            require(0<len(query)<=4096 and all(32<ord(c)<127 for c in query),"invalid announce")
            values=parse_qs(query,encoding="latin-1",max_num_fields=24)
            require(values.get("info_hash")==[bytes.fromhex(origin.infohash).decode("latin-1")],
                    "announce target differs from signed infohash")
            require(origin.tracker==NATIVE_TRACKER, "unexpected gateway tracker")
            url=origin.tracker+"?"+query
            require(https_role(url)=="tracker", "wrong tracker origin")
            deadline=time.monotonic()+20
            body=bytearray()
            with origin.opener(url) as response:
                require(response.status==200 and response.geturl()==url
                        and response.headers.get("Content-Encoding","identity")=="identity",
                        "untrusted tracker response")
                while True:
                    require(time.monotonic()<deadline,"tracker deadline")
                    chunk=response.read(min(16384,131073-len(body)))
                    if not chunk:
                        break
                    body.extend(chunk)
                    require(len(body)<=131072,"oversized tracker response")
            self.send_response(200)
            self.send_header("Content-Length",str(len(body)))
            self.send_header("Connection","close")
            self.end_headers()
            sent=True
            self.wfile.write(body)
        except (Refused,OSError,ValueError):
            if not sent:
                self.send_error(502)
        finally:
            self.close_connection=True
            origin.tracker_slots.release()

    def reply(self,head):
        origin=self.server
        if self.path!=origin.path:
            self.send_error(404)
            return
        if not origin.slots.acquire(blocking=False):
            self.send_error(503)
            return
        sent=False
        try:
            value=self.headers.get("Range")
            match=re.fullmatch(r"bytes=([0-9]+)-([0-9]*)",value or "")
            require(value is None or match is not None,"invalid range")
            start=int(match[1]) if match else 0
            end=int(match[2]) if match and match[2] else origin.release.size-1
            require(0<=start<=end<origin.release.size,"range outside ISO")
            wanted=end-start+1
            release_origin(origin.release)
            require(https_role(origin.release.url)=="iso", "wrong payload authority")
            headers={"Range":f"bytes={start}-{end}"}
            with origin.opener(origin.release.url,headers) as response:
                require(response.status==206 and response.geturl()==origin.release.url
                        and response.headers.get("Content-Range")==f"bytes {start}-{end}/{origin.release.size}"
                        and response.headers.get("Content-Length")==str(wanted)
                        and response.headers.get("Content-Encoding","identity")=="identity","untrusted HTTPS range")
                self.send_response(206 if match else 200)
                self.send_header("Content-Length",str(wanted))
                if match:
                    self.send_header("Content-Range",f"bytes {start}-{end}/{origin.release.size}")
                self.send_header("Connection","close")
                self.end_headers()
                sent=True
                if not head:
                    while wanted:
                        block=response.read(min(wanted,64*1024))
                        require(bool(block),"short HTTPS range")
                        self.wfile.write(block)
                        wanted-=len(block)
        except (Refused,OSError,ValueError):
            if not sent:
                self.send_error(502)
        finally:
            self.close_connection=True
            origin.slots.release()


def aria_args(exe,torrent,folder,limit,*,stall=30):
    require(type(limit) is int and 1<=limit<=1024,"explicit upload limit required")
    return [exe,"--no-conf=true","--continue=true","--check-integrity=true","--file-allocation=none",
            "--auto-file-renaming=false","--allow-overwrite=false","--enable-dht=false","--enable-dht6=false",
            "--enable-peer-exchange=false","--bt-enable-lpd=false","--bt-seed-unverified=false",
            "--seed-time=0","--bt-stop-timeout="+str(stall),"--bt-tracker-connect-timeout=10",
            "--bt-tracker-timeout=15","--max-tries=2","--retry-wait=1","--timeout=20","--connect-timeout=12",
            "--max-overall-upload-limit="+str(limit)+"K","--max-upload-limit="+str(limit)+"K",
            "--bt-max-peers=16","--max-connection-per-server=4","--split=4","--min-split-size=1M",
            "--enable-rpc=false","--async-dns=false","--summary-interval=5","--console-log-level=warn","--check-certificate=true",
            "--auto-save-interval=1","--dir="+str(folder),"--torrent-file="+str(torrent)]


def child_guard():
    parent=os.getpid()
    libc=ctypes.CDLL(None,use_errno=True)
    def guard():
        # Stop a peer process even if the parent is abruptly killed. Linux-only
        # entry point, called before starting the gateway thread.
        if libc.prctl(1,signal.SIGTERM,0,0,0)!=0 or os.getppid()!=parent:
            os._exit(126)
    return guard


def stop_process(proc):
    if proc.poll() is None:
        try:
            os.killpg(proc.pid,signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=5)


def transfer(release, metadata, target, limit, *, exe="/usr/bin/aria2c", opener=open_https, deadline=1200, stall=30):
    require(sys.platform=="linux" and os.geteuid()!=0,"peer transfer requires ordinary Linux user")
    release_origin(release)
    require(metadata.native_trackers==[NATIVE_TRACKER], "invalid native tracker authority")
    target=Path(target)
    require(target.is_absolute() and target.parent.resolve()==target.parent,"unsafe destination")
    private_dir(target.parent)
    safe_file(target)
    if complete(target,release):
        return "cache"
    folder=target.with_name(target.name+"."+metadata.infohash+".bt")
    private_dir(folder)
    payload=folder/release.name
    tor=folder/"native.torrent"
    control=folder/(release.name+".aria2")
    require(set(folder.iterdir())<={payload,tor,control},"unexpected hybrid cache")
    for p in (payload,tor,control):
        safe_file(p)
    allocated=payload.stat().st_blocks*512 if payload.exists() else 0
    require(shutil.disk_usage(folder).free + allocated >= release.size+RESERVE,"not enough private torrent space")
    seed_prefix(target,payload,metadata,release)
    proc=worker=None
    preserve=False
    with Gateway(("127.0.0.1",0),WebSeed) as origin:
        origin.release=release
        origin.opener=opener
        nonce="/"+secrets.token_hex(16)+"/"
        origin.path=nonce+release.name
        origin.tracker_path=nonce+"announce"
        origin.tracker=metadata.native_trackers[0]
        origin.infohash=metadata.infohash
        origin.slots=threading.BoundedSemaphore(4)
        origin.tracker_slots=threading.BoundedSemaphore(2)
        local_announce=f"http://127.0.0.1:{origin.server_port}{origin.tracker_path}".encode("ascii")
        native={b"info":metadata.info,b"announce":local_announce,
                b"announce-list":[[local_announce]],
                b"url-list":[f"http://127.0.0.1:{origin.server_port}{origin.path}".encode("ascii")]}
        tor.write_bytes(bencode(native))
        try:
            proc=subprocess.Popen(aria_args(exe,tor,folder,limit,stall=stall),stdin=subprocess.DEVNULL,
                                  start_new_session=True,preexec_fn=child_guard())
            worker=threading.Thread(target=origin.serve_forever,daemon=True)
            worker.start()
            try:
                rc=proc.wait(timeout=deadline)
            except subprocess.TimeoutExpired:
                rc=1
            finally:
                stop_process(proc)
            if complete(payload,release):
                with payload.open("rb") as stream:
                    os.fsync(stream.fileno())
                os.replace(payload,target)
                fd=os.open(target.parent,os.O_RDONLY|os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
                return "torrent"
            salvage_prefix(payload,target,metadata,release)
            raise Refused("torrent did not finish with the release SHA256")
        except Cancelled:
            preserve=True
            raise
        finally:
            if proc is not None:
                stop_process(proc)
            if worker is not None:
                origin.shutdown()
                worker.join(3)
            if not preserve:
                for p in (payload,tor,control):
                    if safe_file(p):
                        p.unlink()
                folder.rmdir()


def main(args):
    require(len(args)==4,"invalid invocation")
    manifest,key,target,cap=args
    require(sys.platform=="linux" and os.geteuid()!=0 and not any(k in urllib.request.getproxies() for k in ("http","https","all")),
            "P2P disabled for administrator or configured network proxy")
    require(re.fullmatch(r"[1-9][0-9]{0,3}",cap) and int(cap)<=1024
            and os.access("/usr/bin/aria2c",os.X_OK),"P2P client or consent unavailable")
    release=from_manifest(verify_json(Path(manifest).read_bytes(),Path(key)))
    descriptor=verify_json(fetch(release.torrent_url+".json",64*1024),Path(key),descriptor=True)
    raw=fetch(release.torrent_url,MAX_META)
    meta=validate_metainfo(raw,descriptor,release)
    transfer(release,meta,Path(target),int(cap))


if __name__=="__main__":
    def interrupted(*_):
        raise Cancelled()
    signal.signal(signal.SIGINT,interrupted)
    signal.signal(signal.SIGTERM,interrupted)
    try:
        main(sys.argv[1:])
    except Cancelled:
        sys.exit(130)
    except (Refused,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as exc:
        # No remote data, credentials, addresses or traceback in UI logs.
        print("混合下载不可用，保留安全的续传进度。",file=sys.stderr)
        sys.exit(1)
