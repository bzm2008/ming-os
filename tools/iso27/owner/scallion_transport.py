#!/usr/bin/python3 -ISB
"""Unprivileged socket-activated HTTPS relay; no local account data or keys."""
import json
import ssl
import sys
import urllib.request

BASE="https://sca-hub.cn/api/ming-os/recovery/v1/"
LIMIT=16384


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise ValueError("redirect refused")


def relay(obj):
    if type(obj) is not dict or set(obj)!={"action","body"} or obj["action"] not in ("issue","consume"):
        raise ValueError()
    body=obj["body"]
    if type(body) is not dict or set(body)!=({"request","signature"} if obj["action"]=="issue" else {"challenge","proof"}):
        raise ValueError()
    data=json.dumps(body,separators=(",",":")).encode("ascii")
    if len(data)>8192:
        raise ValueError()
    # Never trust environment proxy configuration, redirects, caller endpoints
    # or caller TLS settings. Root independently verifies Ed25519 receipts.
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect(),
                                      urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    req=urllib.request.Request(BASE+obj["action"],data=data,headers={"Content-Type":"application/json"},method="POST")
    with opener.open(req,timeout=10) as reply:
        if reply.status!=200 or not reply.headers.get("Content-Type","").startswith("application/json"):
            raise ValueError()
        out=reply.read(LIMIT+1)
        if len(out)>LIMIT:
            raise ValueError()
        return json.loads(out)


def main():
    try:
        if not 0<__import__("os").geteuid():
            raise ValueError()
        value=sys.stdin.buffer.read(LIMIT+1)
        if not 0<len(value)<=LIMIT:
            raise ValueError()
        out=json.dumps(relay(json.loads(value)),separators=(",",":")).encode("ascii")
        if len(out)>LIMIT:
            raise ValueError()
        sys.stdout.buffer.write(out)
        sys.stdout.buffer.flush()
    except Exception:
        return 1
    return 0


if __name__=="__main__":
    raise SystemExit(main())
