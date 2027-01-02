"""Scallion beta device authorization. General account credentials never leave the broker."""
import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from urllib.parse import urlencode

import aiohttp
from aiohttp import web

from ming_beta_manifest import (BASE, CAPABILITY, SHA, MAX_JSON, Error, ReleasePolicy, cache_root,
                                file_stamp, local_version, matches, parse, require)

DEVICE = re.compile(r"[0-9a-f]{32}")
CODE = re.compile(r"[A-F0-9]{10}")
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
CHUNK = 16*1024*1024
ROUTES = {"start","poll","check","fetch","confirm","cancel","unlink","state"}


def identity(value):
    require(type(value) in (int,str) and re.fullmatch(r"[1-9][0-9]{0,9}",str(value))
            and int(value)<=2147483647, "identity")
    return str(value)


def credential(value):
    require(type(value) is str and TOKEN.fullmatch(value),"device")
    return value


async def read_small(response):
    body = bytearray()
    async for chunk in response.content.iter_chunked(8192):
        require(len(body)+len(chunk)<=MAX_JSON)
        body.extend(chunk)
    return bytes(body)


def put(folder, name, data):
    with tempfile.NamedTemporaryFile(dir=folder,delete=False) as temp:
        try:
            temp.write(data)
            temp.flush()
            os.fsync(temp.fileno())
            temp.close()
            os.replace(temp.name,folder/name)
        finally:
            with suppress(FileNotFoundError):
                os.unlink(temp.name)


class BetaChannel:
    """One user, one independent token and one download. No automatic installation."""
    def __init__(self, broker, keyring):
        self.broker=broker
        self.keyring=keyring
        self.home=Path.home()
        self.policy=ReleasePolicy()
        self.version=local_version
        self.lock=asyncio.Lock()
        self.pending=None
        self.denied=False
        self.active=set()

    def folder(self, create=False):
        return cache_root(self.home,os.getuid(),create)

    def enrolled(self):
        if self.denied:
            return False
        try:
            item=self.folder()/"paired"
            file_stamp(item.lstat(),os.getuid())
            with os.fdopen(os.open(item,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as stream:
                file_stamp(os.fstat(stream.fileno()),os.getuid())
                return stream.read(3)==b"1\n"
        except (OSError,Error):
            return False

    def purge(self, marker=False):
        try:
            folder=self.folder()
        except (FileNotFoundError,Error):
            return
        for name in (("paired",) if marker else ())+("image.part","image.iso","release.json","incoming.json"):
            path=folder/name
            with suppress(FileNotFoundError):
                file_stamp(path.lstat(),os.getuid())
                path.unlink()

    def stop(self):
        self.pending=None
        for task in tuple(self.active):
            if task!=asyncio.current_task():
                task.cancel()

    def outstanding(self):
        return bool(self.active or (self.pending and time.monotonic()<self.pending["deadline"]))

    def request(self,method,path,device=None,body=None,headers=None,seconds=15):
        # Only the fixed upstream transport is reachable. Credentials are never
        # accepted from the UI; these paths cannot receive the general JWT.
        require(path.startswith(BASE+"/") and not any(c in path for c in ("#","\\","..")))
        fields={"Accept":"application/json","Accept-Encoding":"identity","Cache-Control":"no-store"}
        if headers:
            fields.update(headers)
        if device is not None:
            fields["Authorization"]="Bearer "+credential(device)
        return self.broker.request_upstream(self.broker.client,method,path,headers=fields,
                            json=body,allow_redirects=False,
                            timeout=aiohttp.ClientTimeout(total=seconds,connect=6,sock_read=min(30,seconds)))

    @staticmethod
    def http(response, expected=(200,)):
        if response.status in (401,403):
            raise Error("ineligible")
        if response.status in (404,410):
            raise Error("unavailable")
        if response.status==429:
            raise Error("limited")
        if response.status>=500:
            raise Error("offline")
        require(response.status in expected,"response")
        require(response.headers.get("Content-Encoding","identity").lower()=="identity","response")

    async def json(self,method,path,device=None,body=None):
        async with self.request(method,BASE+path,device,body) as response:
            self.http(response)
            return parse(await read_small(response))

    async def user(self, request):
        token,_ = await self.broker.credentials(request)
        # Website identity is server confirmed, never inferred from a username
        # or decoded JWT payload. None of /me's fields enter the updater.
        me=await self.broker.upstream_json("GET","/api/auth/me",token=token,timeout=7)
        current=me.get("user")
        require(type(current) is dict,"identity")
        return identity(current.get("id")),self.broker.revision(token)

    async def revoke(self,device):
        try:
            async with self.request("DELETE",BASE+"/session",device,seconds=4) as response:
                return response.status in (204,401,403)
        except (Error,OSError,aiohttp.ClientError,asyncio.TimeoutError):
            return False

    async def disconnect(self, *, remote=True):
        """Suppress local use synchronously, even if keyring or network is locked."""
        was_enrolled=self.enrolled()
        self.stop()
        self.denied=True
        with suppress(OSError,Error):
            self.purge(marker=True)
        if not was_enrolled:
            return True
        grant=None
        try:
            async with asyncio.timeout(3):
                grant=await self.keyring.lookup()
        except Exception:
            pass
        cleared=False
        try:
            async with asyncio.timeout(5):
                await self.keyring.clear()
                cleared=True
        except Exception:
            pass
        if remote and isinstance(grant,dict) and grant.get("token"):
            ok=await self.revoke(grant["token"])
            return cleared and ok
        return cleared and not remote

    async def grant(self,request):
        require(self.enrolled(),"offline_device")
        entry=await self.keyring.lookup()
        require(isinstance(entry,dict) and type(entry.get("until")) is int and
                time.time()<entry["until"]<=time.time()+30*86400+30,"device")
        uid,revision=await self.user(request)
        require(uid==entry.get("uid"),"identity")
        return credential(entry.get("token")),revision

    async def start(self,request):
        require(not self.enrolled(),"already_linked")
        uid,revision=await self.user(request)
        data=await self.json("POST","/auth/device",body={})
        device=data.get("deviceId")
        code=data.get("userCode")
        require(isinstance(device,str) and DEVICE.fullmatch(device)
                and isinstance(code,str) and CODE.fullmatch(code)
                and type(data.get("expiresIn")) is int and 0<data["expiresIn"]<=600
                and type(data.get("interval")) is int and 3<=data["interval"]<=30,"device")
        url=self.policy.origin+"/device/authorize?client=ming-os-beta&device="+device
        require(data.get("verificationUrl")==url,"device")
        now=time.monotonic()
        self.pending={"uid":uid,"revision":revision,"device":device,"poll":credential(data.get("pollToken")),
                      "next":now+data["interval"],"deadline":now+data["expiresIn"],"interval":data["interval"]}
        return {"status":"pending","userCode":code,"verificationUrl":url,"expiresIn":data["expiresIn"],
                "interval":data["interval"]}

    async def poll(self,request):
        pending=self.pending
        now=time.monotonic()
        if not pending or now>=pending["deadline"]:
            self.pending=None
            return {"status":"expired"}
        token,_=await self.broker.credentials(request)
        require(self.broker.revision(token)==pending["revision"],"identity")
        if now<pending["next"]:
            return {"status":"pending"}
        pending["next"]=now+pending["interval"]
        data=await self.json("POST","/auth/token",pending["poll"],{"deviceId":pending["device"]})
        if data.get("status")=="pending":
            return {"status":"pending"}
        self.pending=None
        if data.get("status")=="expired":
            return {"status":"expired"}
        require(data.get("status")=="approved","device")
        device=credential(data.get("token"))
        try:
            uid,revision=await self.user(request)
            require(uid==pending["uid"]==identity(data.get("userId")) and revision==pending["revision"]
                    and time.monotonic()<pending["deadline"],"identity")
            seconds=data.get("expiresIn")
            require(type(seconds) is int and 0<seconds<=30*86400,"device")
            folder=self.folder(True)
            await self.keyring.store({"token":device,"uid":uid,"until":int(time.time())+seconds})
            put(folder,"paired",b"1\n")
            self.denied=False
        except BaseException:
            with suppress(Exception):
                await self.keyring.clear()
            await self.revoke(device)
            raise
        return {"status":"linked"}

    async def discover(self,device):
        installed=self.version()
        query=urlencode(dict(version=installed,arch="amd64",capabilities=CAPABILITY))
        async with self.request("GET",BASE+"/check?"+query,device) as response:
            self.http(response)
            raw=await read_small(response)
        doc=await asyncio.to_thread(self.policy.verify,raw,installed)
        if not doc:
            self.purge()
        return doc,raw

    def cached(self,doc):
        folder=self.folder()
        expected=(folder/"incoming.json")
        try:
            prior=file_stamp(expected.lstat(),os.getuid())
            require(prior[2]<=MAX_JSON,"storage")
            with os.fdopen(os.open(expected,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as stream:
                require(file_stamp(os.fstat(stream.fileno()),os.getuid())==prior,"storage")
                same=parse(stream.read(MAX_JSON+1))==doc
        except FileNotFoundError:
            same=False
        if not same:
            self.purge()
            return 0,False
        for name,complete in (("image.iso",True),("image.part",False)):
            try:
                amount=file_stamp((folder/name).lstat(),os.getuid())[2]
                require(amount<=doc["size"] and (not complete or amount==doc["size"]),"integrity")
                return amount,complete
            except FileNotFoundError:
                continue
        return 0,False

    def offer(self,doc):
        done,complete=self.cached(doc)
        return {"status":"available","version":doc["version"],"build":doc["build_id"],"size":doc["size"],
                "checksum":doc["checksum"],"downloaded":done,"ready":complete}

    async def fetch(self,device,doc,raw):
        # Each slice gets a fresh upstream entitlement check. Interrupted
        # bytes are reusable only with an identical signed manifest.
        offset,complete=self.cached(doc)
        if complete:
            return
        folder=self.folder()
        require(shutil.disk_usage(folder).free >= doc["size"]-offset+256*1024**2,"space")
        put(folder,"incoming.json",raw)
        part=folder/"image.part"
        end=min(doc["size"], offset+CHUNK)-1
        if offset<=end:
            path=BASE+"/objects/"+doc["checksum"]
            interval=f"bytes={offset}-{end}"
            headers={"Range":interval,"Accept":"application/octet-stream"}
            async with self.request("GET",path,device,headers=headers,seconds=85) as response:
                full=not offset and end+1==doc["size"]
                self.http(response,(200,206) if full else (206,))
                if response.status==206:
                    require(response.headers.get("Content-Range")==f"bytes {offset}-{end}/{doc['size']}","range")
                require(response.content_length==end-offset+1,"range")
                flags=os.O_WRONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_APPEND|os.O_CREAT
                with os.fdopen(os.open(part,flags,0o600),"ab") as output:
                    require(file_stamp(os.fstat(output.fileno()),os.getuid())[2]==offset,"storage")
                    async for chunk in response.content.iter_chunked(256*1024):
                        offset+=len(chunk)
                        require(offset<=end+1,"range")
                        output.write(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                require(offset==end+1,"range")
        if offset==doc["size"]:
            await self.verify_file(part,doc)
            updated,_=await self.discover(device)
            require(updated==doc,"conflict")
            os.replace(part,folder/"image.iso")
            put(folder,"release.json",raw)

    async def verify_file(self,file,doc):
        def verify():
            with os.fdopen(os.open(file,os.O_NOFOLLOW|os.O_NONBLOCK|os.O_RDONLY),"rb") as stream:
                before=file_stamp(os.fstat(stream.fileno()),os.getuid())
                matches(stream,doc)
                require(file_stamp(file.lstat(),os.getuid())==before,"integrity")
        await asyncio.to_thread(verify)

    async def run(self,action,params,request):
        require(action in ROUTES and type(params) is dict,"request")
        needs_digest=action in ("confirm","fetch")
        require(set(params)==({"checksum"} if needs_digest else set()), "request")
        if needs_digest:
            require(isinstance(params["checksum"],str) and SHA.fullmatch(params["checksum"]),"request")
        if action=="cancel":
            self.stop()
            return {"status":"paused"}
        if action=="unlink":
            return {"status":"unlinked","confirmed":await self.disconnect()}
        if action=="state":
            return {"status":"linked" if self.enrolled() else "offline_device"}
        if self.lock.locked():
            raise Error("busy")
        async with self.lock:
            task=asyncio.current_task()
            self.active.add(task)
            try:
                if action=="start":
                    return await self.start(request)
                if action=="poll":
                    return await self.poll(request)
                token,revision=await self.grant(request)
                doc,raw=await self.discover(token)
                if not doc:
                    return {"status":"current"}
                if needs_digest:
                    require(params["checksum"]==doc["checksum"],"conflict")
                if action=="fetch":
                    await self.fetch(token,doc,raw)
                elif action=="confirm":
                    _,verified=self.cached(doc)
                    require(verified,"incomplete")
                    await self.verify_file(self.folder()/"image.iso",doc)
                    other,_=await self.discover(token)
                    require(other==doc,"conflict")
                    current,_=await self.broker.credentials(request)
                    require(self.broker.revision(current)==revision,"identity")
                    return {"status":"confirmed","checksum":doc["checksum"]}
                return self.offer(doc)
            except Error as e:
                if e.code in ("identity","device","ineligible","unavailable"):
                    await self.disconnect(remote=e.code!="ineligible")
                elif e.code in ("integrity","unverified","version","range","conflict"):
                    with suppress(OSError,Error):
                        self.purge()
                raise
            finally:
                self.active.discard(task)

    async def handle(self,request):
        headers={"Cache-Control":"no-store"}
        try:
            body=await asyncio.wait_for(read_small(request),5)
            params=parse(body) if body else {}
            data=await self.run(request.raw_path.rsplit("/",1)[1],params,request)
        except Error as error:
            data={"status":"blocked","reason":error.code}
        return web.json_response(data,headers=headers)
