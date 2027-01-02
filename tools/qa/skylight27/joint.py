#!/usr/bin/env python3
"""One bounded loopback test against the reviewed site routes, with synthetic providers."""
import asyncio
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
TREE = HERE.parents[2]
NODE = shutil.which("node")
for folder in ("system/ming-ai", "apps/papyrus", "apps/ming-search", "assets"):
    sys.path.insert(0, str(TREE / folder))

from ming_sca import ScaBroker
import ming_sca_settings as settings
from workbench import documents, sca


class Memory:
    entry = None

    async def lookup(self):
        return self.entry

    async def store(self, item):
        self.entry = item

    async def clear(self):
        self.entry = None


async def check(site, directory, player=None):
    started = time.monotonic()
    env = {"HOME": directory, "XDG_RUNTIME_DIR": directory, "LC_ALL": "C.UTF-8",
           "PATH": "/usr/bin:/bin", "XDG_CONFIG_HOME": directory + "/config"}
    os.environ.clear()
    os.environ.update(env)
    server = await asyncio.create_subprocess_exec(NODE, str(HERE / "site.mjs"), str(site), env=env,
                                                 stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)

    async def command(**payload):
        if payload:
            server.stdin.write(json.dumps(payload).encode() + b"\n")
            await server.stdin.drain()
        return json.loads(await asyncio.wait_for(server.stdout.readline(), 5))

    broker = None
    try:
        origin = (await command())["origin"]
        address = urlsplit(origin)
        assert address.hostname == "127.0.0.1" and origin == f"http://127.0.0.1:{address.port}"
        calls = []
        def upstream(client, method, path, **kwargs):
            assert not kwargs["allow_redirects"]
            assert "X-Ming-Revision" not in kwargs["headers"]
            if path.endswith("/chat/completions"):
                calls.append(kwargs["json"]["model"])
            return client.request(method, origin + path, **kwargs)

        ring = Memory()
        broker = ScaBroker(directory, desktop=True, keyring=ring, request_upstream=upstream)
        await broker.start()
        local = asyncio.to_thread
        ticket = await local(settings.begin)
        assert (await command(approve=ticket["device"]))["status"] == 200
        login = await local(settings._request, "POST", "/login/poll", {"deviceCode": ticket["device"]})
        assert login == {"status": "approved", "username": "合成桌面"}
        revision, _ = await local(sca.account_state)
        assert revision == (await local(settings.session))["revision"]
        assert (await local(settings._request, "GET", "/account?refresh=1"))["mode"] == "free"
        timings = {}

        async def measure(name, coro, expected):
            start = time.monotonic()
            assert await coro == expected, name
            timings[name] = round((time.monotonic() - start) * 1000, 1)

        await measure("papyrus", local(documents.request_selection, "摘要", "合成资料", approved=True,
                                      target="Scallion", revision=revision), "合成响应")
        ai = runpy.run_path(str(TREE / "system/ming-ai/ming-ai"))["MingAI"]()
        ai.use_account(broker)
        await measure("ruoheng", local(ai.chat, "合成页面", {}), "合成响应")

        def helper(path, action, body):
            result = subprocess.run([sys.executable, "-IB", str(TREE / "apps" / path), action],
                                    env=env, input=body, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8)
            return json.loads(result.stdout)

        for program in ("ming-reader/summary.py", "ming-tools/assistant.py", "ming-search/broker.py"):
            packet = {"confirmed": runpy.run_path(str(TREE / "apps" / program))["preview"]("合成文字"),
                      "revision": revision}
            await measure(program, local(helper, program, "send", json.dumps(packet).encode()), {"answer": "合成响应"})
        await measure("media", local(helper, "ming-media-assist/cloud.py", "summary",
                                     revision.encode()+"合成字幕".encode()), {"answer": "合成响应"})

        def node(script):
            result = subprocess.run([NODE, "--input-type=module", "-e", script], cwd=TREE, env=env,
                                    stdout=subprocess.PIPE, check=True, timeout=12)
            return result.stdout.decode().strip()

        await measure("tinglan", local(node, """
          import {suggest} from './apps/ming-music/ming/assistant.cjs'
          const plan=await suggest('把合成曲目整理成歌单',async()=>true,AbortSignal.timeout(6000))
          console.log(plan.action,plan.query)
        """), "playlist 合成")
        await measure("citation", local(node, """
          import {getAccountState,summarizeCitation} from './apps/ming-agent/lib/sca-account.mjs'
          const {revision}=await getAccountState()
          const source={title:'合成',url:'https://example.test/'}
          console.log((await summarizeCitation({source,quote:{text:'合成资料'}},revision,AbortSignal.timeout(6000))).topic)
        """), "测试")
        await measure("tea-sse", local(node, """
          import {startScaProvider} from './apps/ming-agent/lib/sca-provider.mjs'
          const service=await startScaProvider()
          try {
            const reply=await fetch(service.baseUrl+'/chat/completions',{method:'POST',
              headers:{Authorization:'Bearer '+service.apiKey,'Content-Type':'application/json'},
              body:JSON.stringify({model:'auto',stream:true,messages:[{role:'user',content:'合成'}]})})
            const text=await reply.text()
            console.log(reply.ok && text.includes('合成响应') && text.includes('[DONE]'))
          } finally {await service.close()}
        """), "true")
        if player:
            executable, out = player
            assert executable.is_file() and out.is_dir() and not any(out.iterdir())
            def graphical():
                proc = subprocess.run([str(executable), str(HERE / "player.cjs"), str(out)],
                                      cwd=TREE, env=env, timeout=34)
                return proc.returncode == 0 and json.loads((out / "player.json").read_text())["ok"]
            await measure("tinglan-electron", local(graphical), True)
        assert calls == ["free"] * len(timings)
        for mode in ("paid", "payg"):
            assert (await command(mode=mode))["requests"] == len(timings)
            profile = await local(settings._request, "GET", "/account?refresh=1")
            assert profile.get("mode") == mode
            try:
                await local(settings._request, "POST", "/v1/chat/completions",
                            {"model": "auto", "messages": [{"role": "user", "content": "合成"}]}, revision=revision)
            except settings.AccountError as exc:
                assert exc.code == ("chat_unavailable" if mode=="paid" else "billing_blocked")
            else:
                raise AssertionError("unexpected paid post")
        assert (await command(mode="free"))["requests"] == len(timings)
        await local(settings.logout, revision)
        assert ring.entry is None and not (await local(settings.session))["loggedIn"]
        return {"fixture":"scallion-local", "site_controllers":True, "synthetic_model":True, "synthetic_storage":True,
                "real_login":False, "legacy_paid_blocked":True, "payg_blocked":True, "free_requests":calls.count("free"), "legacy_fixture_shim":True,
                "local_ms":timings, "total_ms":round((time.monotonic()-started)*1000)}
    finally:
        if broker:
            await broker.close()
        server.stdin.close()
        try:
            await asyncio.wait_for(server.wait(), 3)
        except TimeoutError:
            server.kill()
            await server.wait()


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) not in (2,4) or not NODE:
        raise SystemExit("Use Python 3.11+, aiohttp and Node 24+. Pass the reviewed Scallion checkout.")
    site = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        result = asyncio.run(asyncio.wait_for(check(site, directory, [Path(arg).resolve() for arg in sys.argv[2:]]), 75))
    print(json.dumps(result, indent=2))
