const {test} = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const http = require('node:http')
const {once} = require('node:events')
const {suggest} = require('../assistant.cjs')
const phrase = '请把青岚的歌放进歌单'
const valid = {query:'青岚',playlist:true}

test('AI intent requires confirmation and a stable account, has no direct actions',async t=>{
  const old = process.env.XDG_RUNTIME_DIR
  const root = await fs.mkdtemp('/tmp/tinglan-ai-')
  await fs.mkdir(root+'/ming-ai',{mode:0o700})
  const path = root+'/ming-ai/sca.sock'
  process.env.XDG_RUNTIME_DIR = root
  let revision = 'a'.repeat(64), result = valid, status = 200, sends = 0, switching = false
  const server = http.createServer(async(req,res)=>{
    const reply = value=>res.end(JSON.stringify(value))
    if (req.url === '/account-state') return reply({loggedIn:true,username:'合成',revision})
    assert.equal(req.url,'/v1/chat/completions')
    assert.equal(req.headers['x-ming-app'],'ming-music')
    assert.equal(req.headers['x-ming-revision'],revision)
    assert.equal(req.headers.authorization,undefined)
    let raw=''
    for await (const chunk of req) raw += chunk
    const payload = JSON.parse(raw)
    assert.deepEqual(payload.messages.slice(1),[{role:'user',content:phrase}])
    assert.equal(payload.model,'auto')
    assert.equal(payload.tools,undefined)
    sends++
    if (switching) revision='b'.repeat(64)
    res.statusCode=status
    if (status !== 200) return reply({error:{code:'denied',message:'internal'}})
    reply({choices:[{message:{content:JSON.stringify(result)}}]})
  })
  t.after(async()=>{
    server.closeAllConnections()
    server.close()
    if (old === undefined) delete process.env.XDG_RUNTIME_DIR
    else process.env.XDG_RUNTIME_DIR=old
    await fs.rm(root,{recursive:true,force:true})
  })
  server.listen(path)
  await once(server,'listening')
  await fs.chmod(path,0o600)
  const ask = (ok=true,signal=AbortSignal.timeout(2500)) => suggest(phrase,async(name,text)=>{
    assert.equal(name,'合成')
    assert.equal(text,phrase)
    return ok
  },signal)
  assert.equal(await ask(false),null)
  assert.equal(sends,0)
  await assert.rejects(suggest('/private/path',()=>true,AbortSignal.timeout(100)),/路径/)
  assert.deepEqual(await ask(),{action:'playlist',query:'青岚'})
  for (result of [{...valid,open:'cmd'},{...valid,query:'/private/path'},null,{query:'',playlist:false}]) {
    await assert.rejects(ask(),/无法解析/)
  }
  result=valid
  status=403
  await assert.rejects(ask(),/听岚权限/)
  status=200
  switching=true
  await assert.rejects(ask(),/账户已变化/)
  const count=sends
  assert.equal(await ask(true,AbortSignal.abort()),null)
  assert.equal(sends,count)
  await fs.chmod(path,0o666)
  await assert.rejects(ask(),/暂不可用/)
})
