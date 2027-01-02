#!/usr/bin/env python3
"""Run the actual Scallion included-only controller on loopback. No real HOME or keyring."""
import asyncio
import collections
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import aiohttp

HERE = Path(__file__).resolve().parent
TREE = HERE.parents[2]
NODE = shutil.which("node")
for folder in ("system/ming-ai", "apps/papyrus", "apps/ming-search", "assets"):
    sys.path.insert(0, str(TREE / folder))
sys.path.insert(0, str(HERE))
import ming_sca
import ming_sca_settings as settings
from workbench import documents, sca
from joint import Memory

EXPECTED = '75ec6a369eb799b3ab4237cae05d4395790d13f6'
URL = '/v1/chat/completions'
CHAT = ming_sca.MODEL_API + '/ming-os/chat/completions'
USAGE = ming_sca.MODEL_API + '/usage'


@asynccontextmanager
async def fixture(site, env):
    previous = set(Path('/tmp').glob('skylight.????????'))
    server = await asyncio.create_subprocess_exec(
        '/bin/bash', 'tests/fixtures/skylight/run.sh', '--serve', cwd=site,
        env={**env, 'PATH':str(Path(NODE).parent)+':/usr/bin:/bin'}, start_new_session=True,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    directory = None
    try:
        async with asyncio.timeout(45):
            while True:
                line = await server.stdout.readline()
                if not line:
                    raise RuntimeError("isolated launcher exited during startup")
                match = re.fullmatch(rb'SKYLIGHT_FIXTURE_ORIGIN=(http://127\.0\.0\.1:\d+)\s*', line)
                if match:
                    origin = match.group(1).decode()
                    break
        for item in set(Path('/tmp').glob('skylight.????????')) - previous:
            pid = item/'mysql.pid'
            if (not item.is_symlink() and item.stat().st_uid == os.getuid() and pid.is_file()
                    and not pid.is_symlink() and os.getpgid(int(pid.read_text())) == server.pid):
                directory = item
        assert directory and (directory/'redis.sock').is_socket()
        def sql(statement):
            sock = directory/'mysql.sock'
            assert server.returncode is None and sock.is_socket() and not sock.is_symlink()
            assert os.getpgid(int((directory/'mysql.pid').read_text())) == server.pid
            result = subprocess.run([str(site.parent/'tools/mysql/bin/mysql'), '--no-defaults',
                                     '--protocol=SOCKET', '--socket='+str(sock), '-uroot', '-N', '-B', 'skylight_fixture'],
                                    input=statement.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=5)
            if result.returncode:
                raise RuntimeError('isolated ledger query failed')
            return result.stdout.strip()
        yield origin, sql
    finally:
        if server.returncode is None:
            os.killpg(server.pid, signal.SIGINT)
            await asyncio.wait_for(server.wait(), 18)
        if directory is not None:
            assert not directory.exists(), "isolated service directory not removed"


class Site:
    def __init__(self, origin):
        self.origin = origin
        self.calls = []
        self.billing = collections.Counter()
        self.legacy = False
        self.replay = False
        self.previous = None

    @asynccontextmanager
    async def upstream(self, client, method, path, **kwargs):
        assert not kwargs['allow_redirects'] and path.startswith('/api/')
        assert 'X-Ming-Revision' not in kwargs['headers'] and 'X-Ming-App' not in kwargs['headers']
        if path.endswith('/chat/completions'):
            assert path == CHAT
            body = kwargs['json']
            assert set(body) == {'model','metadata','stream','messages','max_tokens'}
            assert body['metadata'] == {'request_id': kwargs['headers']['Idempotency-Key']}
            if self.replay:
                kwargs['headers']['Idempotency-Key'] = self.previous
                body['metadata']['request_id'] = self.previous
            self.previous = body['metadata']['request_id']
        self.calls.append('chat' if path == CHAT else 'usage' if path == USAGE else 'other')
        address = self.origin + ('/legacy' if self.legacy and path == CHAT else '') + path
        async with client.request(method, address, **kwargs) as response:
            if path == CHAT and response.status == 200:
                billing = response.headers['X-Scallion-Billing-Source']
                assert billing in ('free', 'package', 'included_auto')
                self.billing[billing] += 1
            yield response


async def apps(broker, revision, env):
    times = {}
    local = asyncio.to_thread
    async def measure(name, coro, expected):
        start = time.monotonic()
        assert await coro == expected, name
        times[name] = round((time.monotonic() - start) * 1000, 1)

    await measure("papyrus", local(documents.request_selection, "摘要", "合成资料", approved=True,
                                  target="Scallion", revision=revision), "合成回复")
    ai = runpy.run_path(str(TREE / "system/ming-ai/ming-ai"))["MingAI"]()
    ai.use_account(broker)
    await measure("ruoheng", local(ai.chat, "合成页面", {}), "合成回复")

    def helper(path, action, body):
        result = subprocess.run([sys.executable, "-IB", str(TREE / "apps" / path), action],
                                env=env, input=body, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8)
        return json.loads(result.stdout)

    for program in ("ming-reader/summary.py", "ming-tools/assistant.py", "ming-search/broker.py"):
        packet = {"confirmed": runpy.run_path(str(TREE / "apps" / program))["preview"]("合成文字"),
                  "revision": revision}
        await measure(program, local(helper, program, "send", json.dumps(packet).encode()), {"answer": "合成回复"})
    await measure("media", local(helper, "ming-media-assist/cloud.py", "summary",
                                 revision.encode()+"合成字幕".encode()), {"answer": "合成回复"})

    def node(script):
        result = subprocess.run([NODE, "--input-type=module", "-e", script], cwd=TREE, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, timeout=12)
        assert result.returncode == 0, 'Node client failed'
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
      const plan=await summarizeCitation({source,quote:{text:'合成资料'}},revision,AbortSignal.timeout(6000))
      console.log(plan.topic,plan.points.join(','))
    """), "测试 合成")
    await measure("tinglan_reject_non_json", local(node, """
      import {suggest} from './apps/ming-music/ming/assistant.cjs'
      try { await suggest('把合成曲目整理成歌单。',async()=>true,AbortSignal.timeout(6000)) }
      catch (e) { console.log(e.message.includes('无法解析')) }
    """), "true")
    await measure("citation_reject_non_json", local(node, """
      import {getAccountState,summarizeCitation} from './apps/ming-agent/lib/sca-account.mjs'
      const {revision}=await getAccountState()
      const source={title:'合成',url:'https://example.test/'}
      try { await summarizeCitation({source,quote:{text:'非结构示例'}},revision,AbortSignal.timeout(6000)) }
      catch (e) { console.log(e.name==='SyntaxError') }
    """), "true")
    await measure("tea-sse", local(node, """
      import {getAccountState} from './apps/ming-agent/lib/sca-account.mjs'
      import {startScaProvider} from './apps/ming-agent/lib/sca-provider.mjs'
      const service=await startScaProvider({revision:(await getAccountState()).revision})
      try {
        const reply=await fetch(service.baseUrl+'/chat/completions',{method:'POST',
          headers:{Authorization:'Bearer '+service.apiKey,'Content-Type':'application/json'},
          body:JSON.stringify({model:'fake-paid',stream:true,max_tokens:8192,
            tools:[{type:'untrusted'}],messages:[{role:'user',content:[{type:'text',text:'合成'}]}]})})
        const text=await reply.text()
        console.log(reply.ok && text.includes('合成回复') && text.includes('[DONE]'))
      } finally {await service.close()}
    """), "true")
    if len(sys.argv) == 4:
        executable, out = [Path(arg).resolve(strict=True) for arg in sys.argv[2:]]
        assert executable.is_file() and out.is_dir() and not any(out.iterdir())
        def graphical():
            proc = subprocess.run([str(executable), str(HERE / "player.cjs"), str(out)],
                                  cwd=TREE, env=env, timeout=34)
            return proc.returncode == 0 and json.loads((out / "player.json").read_text())["ok"]
        await measure("tinglan-electron", local(graphical), True)
    return times


async def run(site, env, sql, client, broker, ring):
    local = asyncio.to_thread
    # Only this process accepts the fixture's exact HTTP verification origin.
    def verify(url):
        assert url.startswith(site.origin + '/device/authorize?')
        return url
    ming_sca.verification_url = verify

    async def login(account, expected):
        async with client.post('/login/start') as response:
            assert response.status == 200, 'device issue'
            device = await response.json()
        async with broker.client.get(verify(device['verificationUrl']), allow_redirects=False) as response:
            assert response.status == 200
        async with broker.client.post(site.origin+'/fixture/authorize', allow_redirects=False,
                                      json={'account':account,'code':device['userCode']}) as response:
            assert response.status == 200
        async with client.post('/login/poll', json={'deviceCode':device['deviceCode']}) as response:
            assert response.status == 200 and (await response.json())['status'] == 'approved'
        async with client.get('/account?refresh=1') as response:
            profile = await response.json()
            assert profile.get("mode") == expected and not profile.get('error'), 'usage and models'
            return profile['revision']

    def body(text, stream=False):
        return {'model':'auto','messages':[{'role':'user','content':text}],'stream':stream,
                'billing_mode':'credit','tier':'max','wallet':True,'tools':[{'type':'private'}]}

    async def ask(text='hello', rev=None, app='ming-tea'):
        headers = {'X-Ming-App':app}
        if rev:
            headers['X-Ming-Revision'] = rev
        async with client.post(URL, json=body(text), headers=headers) as response:
            data = await response.json()
            return (response.status, data.get('error',{}).get('code') if response.status != 200 else
                    response.headers.get('X-Scallion-Billing-Source'))

    async def disconnect(revoke):
        async with client.post(URL, json=body('cancel', True)) as response:
            assert response.status == 200
            assert '合成回复' in (await asyncio.wait_for(response.content.readline(), 4)).decode()
            if revoke:
                await local(settings.preferences, ('ming-tea.chat',False))
                try:
                    await asyncio.wait_for(response.read(), 2)
                except aiohttp.ClientError:
                    pass
                else:
                    raise AssertionError('live revocation did not interrupt stream')
                await local(settings.preferences, ('ming-tea.chat',True))
        for _ in range(60):
            if not broker.active_models and sql("SELECT COUNT(*) FROM dev_api_usage_logs WHERE status='reserved'")==b'0':
                return
            await asyncio.sleep(.05)
        raise AssertionError('stream cleanup')

    def balance():
        return sql('SELECT balance_rmb,month_spent_rmb FROM software_credit ORDER BY user_id')
    before = balance()
    assert len(before.splitlines()) == 4
    free = await login('free','free')
    site.legacy = True
    start = len(site.calls)
    assert await ask() == (404,'chat_unavailable')
    assert site.calls[start:] == ['usage','chat']
    site.legacy = False
    assert await ask() == (200,'free')
    site.replay = True
    start = len(site.calls)
    assert await ask() == (409,'conflict')
    assert site.calls[start:] == ['usage','chat','usage']
    site.replay = False
    assert await ask() == (200,'free')
    assert await ask() == (429,'quota')
    plan = await login('plan','paid')
    assert free != plan
    start = len(site.calls)
    assert await ask(rev=free) == (409,'conflict')
    await local(settings.preferences, ('ming-music.chat',False))
    assert await ask(app='ming-music') == (403,'denied')
    assert len(site.calls) == start
    await local(settings.preferences, ('ming-music.chat',True))
    times = await apps(broker,plan,env)
    assert await ask('wait') == (504,'timeout')
    assert await ask('fail') == (502,'server')
    await disconnect(False)
    await disconnect(True)
    await login('race','free')
    assert await ask() == (200,'free')
    pair = sorted(await asyncio.gather(ask('race'),ask('race')))
    assert pair == [(200,'free'), (429,'quota')]
    await login('switched','paid')
    start = len(site.calls)
    assert await ask('expire-on-fallback') == (409,'conflict')
    assert site.calls[start:] == ['usage','chat','usage']
    assert await ask() == (403,'billing_blocked')
    await login('payg','payg')
    start = len(site.calls)
    assert await ask() == (403,'billing_blocked')
    assert site.calls[start:] == ['usage']
    cap = await login('cap','paid')
    assert await ask('fallback') == (200,'package')
    # Synthetic count and budget fixtures, only in the newly-created socket-only
    # instance owned by our own process group. Matches the site's cap test.
    sql("""INSERT INTO dev_api_usage_logs (user_id,provider,model_id,source,billing_mode,status)
           SELECT 6,'synthetic','seed','software-tier-auto','call','success'
           FROM users a CROSS JOIN users b CROSS JOIN users c LIMIT 100""")
    assert await ask() == (200,'package')
    sql("""INSERT INTO software_paid_usage (user_id,tier,model_id,cost_rmb,status)
           VALUES (6,'go','seed',7.5,'success')""")
    assert await ask() == (402,'quota')
    await local(settings.logout, cap)
    assert ring.entry is None and await ask() == (401,'auth')
    assert before == balance()
    for query in ('SELECT COUNT(*) FROM points_transaction_log','SELECT COUNT(*) FROM users WHERE points<>12',
                  'SELECT COUNT(*) FROM software_paid_usage WHERE credit_reserved_rmb<>0 OR balance_reserved_cents<>0',
                  "SELECT COUNT(*) FROM dev_api_usage_logs WHERE status='reserved'",
                  "SELECT COUNT(*) FROM software_paid_usage WHERE status='reserved'"):
        assert sql(query)==b'0'
    return {'fixture_commit':EXPECTED,'database':'isolated MySQL + Redis','model':'synthetic text and structured replies', 'application_paths_passed':9, 'malformed_replies_rejected':2,
            'production':False,'real_keyring':False,'timings_ms':times,'successful_billing_headers':dict(site.billing),
            'rejected':{'legacy':404,'stale_session':409,'duplicate':409,'payg':403,'tier_expired':409,
                        'permission':403,'budget':402,'quota':429,'logout':401,'timeout':504,'upstream':502},
            'parallel_last_call':[code for code,_ in pair],'conflict_refresh_without_resend':True,
            'cancel_and_live_revoke':True,'open_reservations':0,'wallet_unchanged':True,
            'points_writes':0,'balance_reservations':0,'legacy_paid_route_posts':0}


async def main(source, directory):
    env = {"HOME":directory, "XDG_RUNTIME_DIR":directory, "LC_ALL":"C.UTF-8",
           "PATH":"/usr/bin:/bin", "XDG_CONFIG_HOME":directory+"/config"}
    os.environ.clear()
    os.environ.update(env)
    async with fixture(source, env) as (origin, sql):
        site = Site(origin)
        ring = Memory()
        broker = ming_sca.ScaBroker(directory, desktop=True, keyring=ring, request_upstream=site.upstream)
        await broker.start()
        try:
            async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(broker.path)),
                                             base_url='http://localhost') as client:
                async with asyncio.timeout(70):
                    result = await run(site,env,sql,client,broker,ring)
        finally:
            await broker.close()
    result["fixture_cleanup"] = True
    return result


if __name__=='__main__':
    if not __debug__ or len(sys.argv) not in (2,4) or not NODE:
        raise SystemExit("Pass the isolated Scallion site checkout. Python 3.11+, aiohttp and Node 24+ required.")
    source = Path(sys.argv[1]).resolve(strict=True)
    head = subprocess.check_output(['git','-C',str(source),'rev-parse','HEAD']).decode().strip()
    assert head == EXPECTED
    with tempfile.TemporaryDirectory(dir='/tmp') as directory:
        print(json.dumps(asyncio.run(main(source,directory)), indent=2))
