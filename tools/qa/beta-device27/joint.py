"""Local website + actual Scallion Unix socket + ephemeral signed text, never stage or install."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import aiohttp

TREE=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(TREE/"system/ming-ai"))
import ming_beta as beta
from ming_beta_manifest import BASE, ReleasePolicy, Error, parse, require
from ming_sca import ScaBroker


class Synthetic(ReleasePolicy):
    def eligible_image(self,doc):
        require(doc["filename"]=="ming-os-local-fixture-do-not-install.iso"
                and doc["build_id"]=="local-synthetic-only"
                and doc["trusted_comment"]=="Ming OS OTA local synthetic fixture"
                and 0<doc["size"]<8192)


class MemoryKeys:
    def __init__(self):
        self.value=None
    async def lookup(self):
        return self.value
    async def clear(self):
        self.value=None
    async def store(self,entry):
        self.value=entry


async def exercise(root,details):
    origin=details["origin"]
    assert details["synthetic"] is True and re.fullmatch(r"http://127[.]0[.]0[.]1:[0-9]{1,5}",origin)
    assert details["source"]=="27.0.0-preview.1" and details["target"]=="27.0.0-beta.1"
    verification_key=Path(details["publicKey"])
    assert verification_key.is_file() and not verification_key.is_symlink()
    fixture=Synthetic()
    fixture.origin=origin
    fixture.key=verification_key
    fixture.verifier=shutil.which("minisign")
    fixture.jq=shutil.which("jq")
    assert fixture.verifier and fixture.jq
    report={"scope":"local Scallion site, temporary MySQL/Redis, Unix socket, in-memory credential storage",
            "installed":False,"public_endpoints":False,"tests":[]}
    def mark(test):
        report["tests"].append(test)
        print("PASS",test,flush=True)

    async with aiohttp.ClientSession(trust_env=False,timeout=aiohttp.ClientTimeout(total=10)) as website:
        async def remote(method,path,token=None,body=None,expected=200,headers=None):
            fields=dict(headers or {})
            if token:
                fields["Authorization"]="Bearer "+token
            async with website.request(method,origin+path,allow_redirects=False,headers=fields,json=body) as r:
                assert r.status==expected,(method,expected,r.status)
                if r.status==200 and r.content_type=="application/json":
                    return await r.json()
        async def account(name):
            return (await remote("POST","/__fixture/website-session",body={"identity":name}))["token"]
        assert (await remote("GET","/__fixture/health"))["synthetic"] is True
        approved,other,admin=await asyncio.gather(*[account(n) for n in ("approved","pending","admin")])
        general=MemoryKeys()
        device=MemoryKeys()
        records=[]
        def upstream(client,method,path,**options):
            assert options.get("allow_redirects") is False
            assert path.startswith(BASE+"/") or path=="/api/auth/me"
            auth=options.get("headers",{}).get("Authorization","")
            if path.startswith(BASE):
                for jwt in (approved,other,admin):
                    assert jwt not in auth
                assert not auth or re.fullmatch("Bearer [a-zA-Z0-9_-]{43}",auth)
            if "/objects/" in path:
                records.append(options["headers"]["Range"])
            return website.request(method,origin+path,**options)
        runtime=root/"run"
        runtime.mkdir(mode=0o700)
        broker=ScaBroker(runtime,keyring=general,request_upstream=upstream)
        channel=beta.BetaChannel(broker,device)
        channel.home=root
        channel.policy=fixture
        channel.version=lambda:details["source"]
        broker.beta=channel
        # Several controlled HTTP slices of a small text-only object.
        beta.CHUNK=713
        await broker.start()
        try:
            async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(broker.path)),
                     trust_env=False,timeout=aiohttp.ClientTimeout(total=25)) as local:
                async def call(action,params=None,expected=200):
                    path="/logout" if action=="logout" else "/beta/"+action
                    async with local.post("http://localhost"+path,json=params or {}) as r:
                        assert r.status==expected,(action,r.status,expected)
                        reply=await r.read()
                        for jwt in (approved,other,admin):
                            assert jwt.encode() not in reply
                        obj=json.loads(reply)
                        assert not set(obj).intersection({"token","pollToken","userId","deviceId"})
                        return obj
                async def pair(jwt=approved,wrong=False):
                    await general.store({"token":jwt})
                    created=await call("start")
                    assert created.get("status")=="pending", created.get("reason")
                    device_id=created["verificationUrl"].split("&device=")[1]
                    assert (await call("poll"))["status"]=="pending"
                    body={"deviceId":device_id,"userCode":created["userCode"]}
                    await remote("POST",BASE+"/auth/approve",other,body,403)
                    await remote("POST",BASE+"/auth/approve",approved,body)
                    await asyncio.sleep(created["interval"]+.05)
                    result=await call("poll")
                    if wrong:
                        assert result.get("reason")=="identity" and device.value is None
                    else:
                        assert result["status"]=="linked" and len(device.value["token"])==43
                assert (await call("check"))["reason"]=="offline_device"
                await call("start",expected=401)
                await pair(other,wrong=True)
                mark("unpaired, unapproved and wrong-account denied")
                await pair()
                mark("paired with a distinct device-only token; no JWT crossed the updater boundary")
                for old in ("26.4.0",details["target"],"27.0.0-rc.2","27.0.0"):
                    channel.version=lambda:old
                    assert (await call("check"))["status"]=="current"
                channel.version=lambda:details["source"]
                mark("minimum version, already installed, newer RC2 and stable withheld")
                info=await call("check")
                assert info["status"]=="available",info
                args={"checksum":info["checksum"]}
                first=await call("fetch",args)
                assert first["downloaded"]==713 and not first["ready"]
                assert (await call("cancel"))["status"]=="paused"
                assert (await call("check"))["downloaded"]==713
                for _ in range(16):
                    result=await call("fetch",args)
                    if result.get("ready"):
                        break
                assert result["ready"] is True
                assert records[:2]==["bytes=0-712","bytes=713-1425"]
                folder=channel.folder()
                image=(folder/"image.iso").read_bytes()
                assert image.startswith(b"Ming OS 27 synthetic OTA.") and len(image)==result["size"]
                assert hashlib.sha256(image).hexdigest()==args["checksum"]
                raw=(folder/"release.json").read_bytes()
                assert fixture.verify(raw,details["source"])["checksum"]==args["checksum"]
                mark("real Range resume, temporary Minisign key, length and SHA256 checked")
                for key,bad in (("channel","stable"),("version","28.0.0-beta.1"),("size",1),
                                ("trusted_comment","Ming OS OTA fake"),("build_id","other"),
                                ("download_url",origin+"/other"),("architecture","arm64")):
                    data=parse(raw)
                    data[key]=bad
                    try:
                        fixture.verify(json.dumps(data).encode(),details["source"])
                    except Error:
                        continue
                    raise RuntimeError("invalid manifest accepted")
                try:
                    ReleasePolicy().verify(raw,details["source"])
                except Error:
                    pass
                else:
                    raise RuntimeError("production accepted a synthetic object")
                mark("altered field and protected URL rejection; synthetic object excluded from staging")
                first_token=device.value["token"]
                assert (await call("logout"))=={"loggedIn":False}
                assert device.value is None and not any(folder.iterdir())
                await remote("GET",BASE+"/objects/"+args["checksum"],first_token,
                             expected=401,headers={"Range":"bytes=3-"})
                mark("system logout, local purge and remote revocation")
                await pair()
                await call("fetch",args)
                await remote("POST","/api/ming-os/beta/admin/members/1/revoke",admin,{})
                refused=await call("fetch",args)
                assert refused["reason"]=="ineligible" and not any(folder.iterdir()) and device.value is None
                mark("administrator revocation rejects further transfer and clears partial file")
        finally:
            await broker.close()
        report.update(passed=True,object_bytes=len(image),range_requests=len(records))
        return report


async def main(site):
    assert __debug__ and (site/"scripts/beta-fixture/run.mjs").is_file()
    fixture_id=subprocess.check_output(["git","-C",str(site),"rev-parse","HEAD"]).decode().strip()
    with tempfile.TemporaryDirectory(prefix="mingjoint.",dir="/tmp") as tmp:
        folder=Path(tmp).resolve()
        ready=folder/"ready.json"
        env=dict(PATH=os.environ["PATH"],HOME=str(folder),TMPDIR=str(folder),
                 MING_BETA_FIXTURE_READY_FILE=str(ready),MING_BETA_FIXTURE_PORT="0")
        proc=await asyncio.create_subprocess_exec(shutil.which("node"),"scripts/beta-fixture/run.mjs","start",
                    cwd=site,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            for _ in range(160):
                if ready.exists() or proc.returncode is not None:
                    break
                await asyncio.sleep(.5)
            assert ready.exists(),"temporary website did not start"
            details=json.loads(ready.read_bytes())
            assert details["pid"]==proc.pid
            report=await asyncio.wait_for(exercise(folder,details),timeout=135)
        finally:
            if proc.returncode is None:
                proc.terminate()
            await asyncio.wait_for(proc.wait(),timeout=25)
        assert not Path(details["publicKey"]).exists()
        report.update(website_source=fixture_id,temporary_server_closed=True)
        print(json.dumps(report,ensure_ascii=False))


if __name__=="__main__":
    asyncio.run(main(Path(sys.argv[1]).resolve(strict=True)))
