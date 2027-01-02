"""Read only an exact public 27.0.2 ISO for the private migration lab.

No credentials or install. An HTTP redirect or an incorrect block is terminal.
A sample reads just one signed range; it must not stage the old installer.
"""
import hashlib
import http.client
import json
import os
from pathlib import Path
import sys
import time
import urllib.error

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]/"assets"))
import ming_ota_torrent as transport

SHA = "b01f488a1715594e844f2b81432f4d99cfb5bc642831d9a7ed99faac67dd5ffc"
SIZE = 1_898_618_880
TEMP = Path("/home/runner/work/_temp")


def check():
    public = HERE.parents[2]/"assets/trusted-keys/ota-release.minisign.pub"
    assert hashlib.sha256(public.read_bytes()).hexdigest() == "a6b66e6d1c7891479ac30e9ef79691a7b036f122421941b966c8295ddf91798a"
    folder = HERE/"official"
    doc = transport.verify_json((folder/"stable.json").read_bytes(), public)
    assert doc["version"] == "27.0.2" and doc["build_id"] == "2702-release-9bf7a20f919e-20270101T161358Z"
    release = transport.from_manifest(doc)
    assert release == transport.Release("ming-os-27.0.2-amd64.iso", SIZE, SHA, transport.BASE+SHA+".iso")
    side = transport.verify_json((folder/"descriptor.json").read_bytes(), public, descriptor=True)
    meta = transport.validate_metainfo((folder/"release.torrent").read_bytes(), side, release)
    assert meta.infohash == "85a6a3e1dbd496724fbe1a9b795369a62cdc6d7b" and meta.piece_size == 4194304
    return release, meta


class FullBody(Exception):
    """Start a fresh, bounded sequential fetch instead of seeking a 200."""


def read(release, meta, start, stop, prior):
    lo,hi = start*meta.piece_size, min(SIZE,stop*meta.piece_size)-1
    headers = {"Range":f"bytes={lo}-{hi}"}
    if prior:
        headers["If-Range"] = prior
    with transport.open_https(release.url,headers) as response:
        tag = response.headers.get("ETag")
        assert response.geturl()==release.url
        if response.status==200:
            print("Requested range ignored",lo,hi,"response",response.status,
                  response.headers.get("Content-Length"),response.headers.get("Content-Type"), flush=True)
            assert response.headers.get("Content-Range") is None
            assert response.headers.get("Content-Encoding","identity")=="identity"
            if response.headers.get("Content-Length") is not None:
                assert response.headers["Content-Length"]==str(SIZE)
            raise FullBody()
        assert response.status==206, "bounded range required"
        assert response.headers.get("Content-Length")==str(hi-lo+1)
        assert response.headers.get("Content-Range")==f"bytes {lo}-{hi}/{SIZE}"
        assert response.headers.get("Content-Encoding","identity")=="identity"
        assert tag and tag.startswith('"') and tag.endswith('"') and (not prior or tag==prior)
        body=response.read(hi-lo+2)
    if len(body)!=hi-lo+1:
        raise EOFError("short range")
    for i in range(start,stop):
        offset=(i-start)*meta.piece_size
        assert hashlib.sha1(body[offset:offset+meta.piece_size]).digest()==meta.pieces[20*i:20*i+20]
    return tag,body


def get(release,meta,start,stop,tag):
    for k in range(4):
        try:
            return read(release,meta,start,stop,tag)
        except urllib.error.HTTPError as e:
            print("Release server status",e.code,flush=True)
            if e.code not in (408,429,500,502,503,504) or k==3:
                raise
        except (OSError,EOFError,http.client.HTTPException):
            if k==3:
                raise
        time.sleep(2**k)


def sequential(release, meta, output):
    # A distinct byte-zero GET, with the same strict TLS, no redirects,
    # no credentials, and no reuse of a body from a failed range.
    request=urllib.request.Request(release.url, headers={"Accept-Encoding":"identity","User-Agent":"Ming-OS-OTA"})
    with urllib.request.build_opener(transport.NoRedirect()).open(request,timeout=50) as response:
        assert response.status==200 and response.geturl()==release.url
        assert response.headers.get("Content-Encoding","identity")=="identity"
        assert not response.headers.get("Content-Range")
        if response.headers.get("Content-Length") is not None:
            assert response.headers["Content-Length"]==str(SIZE)
        old=0 if output is None else output.tell()
        assert old==0 or old%meta.piece_size==0
        for i in range(len(meta.pieces)//20):
            length=min(meta.piece_size,SIZE-i*meta.piece_size)
            data=response.read(length)
            assert len(data)==length and hashlib.sha1(data).digest()==meta.pieces[20*i:20*i+20]
            if output is None:
                print("verified signed initial piece on separate sequential GET",len(data))
                return
            if i*meta.piece_size>=old:
                output.write(data)
        assert not response.read(1) and output.tell()==SIZE


def main(mode):
    release,meta=check()
    if mode=="check":
        print("authenticated public 27.0.2 release, descriptor and v1 torrent")
        return
    if not (sys.platform=="linux" and os.getuid()!=0 and os.environ.get("GITHUB_REF")=="refs/heads/codex/qa-2703-fault02"
            and os.environ.get("GITHUB_REPOSITORY")=="bzm2008/ming-os" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
            and os.environ.get("RUNNER_TEMP")==str(TEMP) and TEMP.resolve()==TEMP):
        raise SystemExit("isolated CI only")
    if mode=="sample":
        try:
            tag,data=get(release,meta,4,5,None)
            print("verified signed piece 4", len(data),flush=True)
        except FullBody:
            sequential(release,meta,None)
        return
    assert mode=="fetch"
    folder=TEMP/"old2702"
    folder.mkdir(mode=0o700)
    target=folder/release.name
    digest=hashlib.sha256()
    tag=None
    count=len(meta.pieces)//20
    ranges=True
    with target.open("xb") as output:
        try:
            for i in range(0,count,4):
                tag,data=get(release,meta,i,min(count,i+4),tag)
                output.write(data)
                digest.update(data)
                if i%48==0:
                    print("verified",output.tell(),flush=True)
            assert output.tell()==SIZE and digest.hexdigest()==SHA
        except FullBody:
            ranges=False
            sequential(release,meta,output)
        output.flush()
        os.fsync(output.fileno())
    assert transport.complete(target,release)
    with (TEMP/"old2702-readback.json").open("x") as f:
        json.dump(dict(sha256=SHA,size=SIZE,pieces=count,infohash=meta.infohash,
                       if_range=ranges,verified=True),f)


if __name__=="__main__":
    if not __debug__ or not sys.flags.isolated or len(sys.argv)!=2:
        raise SystemExit(2)
    main(sys.argv[1])
