#!/usr/bin/env python3
"""Installed Scallion clients over a private broker with in-memory simulated upstream."""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import runpy
import struct
import sys
import tempfile
import time

HERE=Path(__file__).resolve().parent


class ContractError(AssertionError):
    pass


def expect(condition, checkpoint):
    if not condition:
        raise ContractError(checkpoint)

def from_file(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    mod=importlib.util.module_from_spec(spec)
    sys.modules[name]=mod
    spec.loader.exec_module(mod)
    return mod

async def invoke(cmd):
    child=await asyncio.create_subprocess_exec(*cmd,stdout=asyncio.subprocess.PIPE,
                                               stderr=asyncio.subprocess.PIPE)
    try:
        out,_=await asyncio.wait_for(child.communicate(),15)
        if child.returncode:
            raise RuntimeError(f'installed test client exited rc={child.returncode}')
        return json.loads(out)
    finally:
        if child.returncode is None:
            child.kill()
            await child.wait()

async def browser():
    child=await asyncio.create_subprocess_exec('/usr/lib/ming-os/ming-browser-host','--ndjson',
           stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
    try:
        q=json.dumps({'type':'text-stream-v1','prompt':'qa-browser'}).encode()
        child.stdin.write(struct.pack('=I',len(q))+q)
        await child.stdin.drain()
        results=[]
        while True:
            # Native host cancels if stdin closes before the terminal event.
            line=await asyncio.wait_for(child.stdout.readline(),15)
            if not line:
                raise RuntimeError('browser native host closed without terminal event')
            item=json.loads(line)
            results.append(item)
            if item.get('type') in {'done','error'}:
                return results
            if len(results)>10:
                raise RuntimeError('unexpected number of mock browser chunks')
    finally:
        child.stdin.close()
        try:
            await asyncio.wait_for(child.wait(),3)
        except asyncio.TimeoutError:
            child.kill()
            await child.wait()

async def run():
    base=from_file('qa_installed_base',HERE/'run-installed-workload.py')
    base.installed_build()
    fake=from_file('qa_mock',HERE/'mock-upstream.py')
    from_installed=from_file('ming_sca',Path('/usr/local/lib/ming-os/ming_sca.py'))
    account=runpy.run_path('/usr/local/bin/ming-sca-account')
    sys.path.insert(0,'/usr/share/ming-papyrus')
    from workbench import sca
    node='/usr/local/lib/ming-os/ming-agent/bin/node'
    agent_source='/usr/local/lib/ming-os/ming-agent/lib/sca-account.mjs'
    js=f'''
import {{ getAccountStatus, connectBroker, brokerHttpRequest }} from {json.dumps(agent_source)};
const result=await getAccountStatus();
if(result.loggedIn){{
    const signal=AbortSignal.timeout(5000);
    const sock=await connectBroker(signal);
    try {{
        const body=Buffer.from(JSON.stringify({{model:"auto",stream:false,messages:[{{role:"user",content:"qa-ming-agent"}}]}}));
        const response=await brokerHttpRequest(sock,{{method:"POST",path:"/v1/chat/completions",body,signal}});
        const chunks=[];
        for await(const c of response) chunks.push(c);
        if(response.statusCode!==200) throw Error("Agent mock chat failed");
        result.reply=JSON.parse(Buffer.concat(chunks)).choices[0].message.content;
    }} finally {{ sock.destroy(); }}
}}
console.log(JSON.stringify(result));
'''
    fixture=fake.FakeUpstream()
    keyring=fake.TestKeyring()
    with tempfile.TemporaryDirectory(prefix='ming-sca-qa.',dir='/tmp') as scratch:
        os.environ['XDG_RUNTIME_DIR']=scratch
        os.environ.pop('MING_AI_LOCAL_MODEL_PORT',None)
        os.environ.pop('PAPYRUS_LOCAL_MODEL_PORT',None)
        broker=from_installed.ScaBroker(scratch,keyring=keyring,request_upstream=fixture.request)
        await broker.start()
        try:
            async def setting(method,route,payload=None):
                return await asyncio.to_thread(account['request'],method,route,payload,timeout=8)
            async def office():
                return await asyncio.to_thread(sca.request,'POST','/v1/chat/completions',
                     {'model':'auto','stream':False,'messages':[{'role':'user','content':'qa-papyrus'}]},8)
            async def blocked(code, papyrus_phrase):
                b=await browser()
                expect(len(b)==1 and b[0]['type']=='error' and b[0]['code']==code, 'BROWSER BLOCK '+code.upper())
                try:
                    await office()
                except sca.WorkbenchError as exc:
                    expect(papyrus_phrase in str(exc), 'PAPYRUS ERROR '+code.upper())
                else:
                    raise ContractError('PAPYRUS BLOCK '+code.upper())
                a=await invoke([node,'--input-type=module','-e',js])
                expect(not a['loggedIn'], 'AGENT BLOCK '+code.upper())
                expect(a.get('error')==('expired' if code=='expired' else None), 'AGENT ERROR '+code.upper())
            expect((await setting('GET','/account?status=1'))=={'loggedIn':False}, 'INITIAL STATUS')
            await blocked('auth','登录')
            d=await setting('POST','/login/start')
            expect('token' not in d, 'DEVICE RESPONSE')
            approved=await setting('POST','/login/poll',{'deviceCode':d['deviceCode']})
            expect(approved=={'status':'approved','username':fake.USERNAME}, 'DEVICE APPROVAL')
            state=await setting('GET','/account?status=1')
            a=await invoke([node,'--input-type=module','-e',js])
            b=await browser()
            p=await office()
            expect(state['loggedIn'] and a['loggedIn'] and state['sessionRevision']==a['sessionRevision'], 'SESSION REVISION')
            expect(a['reply']==p['choices'][0]['message']['content']==fake.ANSWER, 'AGENT PAPYRUS REPLIES')
            expect(any(x.get('text')==fake.ANSWER for x in b) and b[-1]['type']=='done', 'BROWSER SSE')
            expect(fixture.logins==fixture.polls==1 and set(fixture.chats)=={'qa-browser','qa-papyrus','qa-ming-agent'}, 'SHARED UPSTREAM')
            expect(len(fixture.chats)==3, 'CHAT COUNT')
            expect(fake.USERNAME==state['username']==a['username'], 'SHARED USERNAME')
            expect(fixture.token not in json.dumps([d,approved,state,a,b,p]), 'NO TOKEN DISCLOSURE')
            keyring.entry['token']=fake.synthetic_token(time.time()-60)
            await blocked('expired','过期')
            expect(await setting('POST','/logout')=={'loggedIn':False}, 'SYSTEM LOGOUT')
            await blocked('auth','登录')
            expect(fixture.logins==1 and len(fixture.chats)==3, 'BLOCKED UPSTREAM')
        finally:
            await broker.close()
            expect(not broker.path.exists(), 'BROKER CLEANUP')
        print('MING QA SCALLION MOCK OK',flush=True)

if __name__=='__main__':
    try:
        asyncio.run(run())
    except ContractError as exc:
        print(f'MING QA SCALLION MOCK ERROR {exc}',flush=True)
        sys.exit(1)
    except Exception as exc:
        # Do not print any raw response, prompt or token in hosted logs.
        print(f'MING QA SCALLION MOCK ERROR {type(exc).__name__}',flush=True)
        sys.exit(1)
