// A loopback-only, disposable HTTPS server. No actual accounts or music.
// The CA and its trust are process-local. Production contains no test switch.
const fs=require('node:fs')
const path=require('node:path')
const os=require('node:os')
const https=require('node:https')
const {execFileSync}=require('node:child_process')
const {randomBytes}=require('node:crypto')
const signal=require('./signal.cjs')
module.exports=async function synthetic() {
  const temp=fs.mkdtempSync(path.join(os.tmpdir(),'tinglan-ca-'))
  let key,cert
  try {
    fs.writeFileSync(path.join(temp,'config'),'[req]\ndistinguished_name=dn\nx509_extensions=ext\nprompt=no\n[dn]\nCN=127.0.0.1\n[ext]\nsubjectAltName=IP:127.0.0.1\nbasicConstraints=critical,CA:TRUE\n')
    execFileSync('openssl',['req','-newkey','rsa:2048','-nodes','-x509','-days','1','-keyout','key','-out','cert','-config','config'],
      {cwd:temp,stdio:'ignore'})
    key=fs.readFileSync(path.join(temp,'key'))
    cert=fs.readFileSync(path.join(temp,'cert'))
  } finally {fs.rmSync(temp,{recursive:true,force:true})}
  const prior=https.globalAgent
  const trusted=new https.Agent({ca:cert,keepAlive:false})
  const secret=randomBytes(32).toString('hex')
  const token=randomBytes(16).toString('hex')
  const api={requests:[],user:'3'.repeat(32),audio:signal(10),denied:0,leaked:false,redirected:false,logout:0,
    trust(){https.globalAgent=trusted},
    close(){server.closeAllConnections();server.close();trusted.destroy();https.globalAgent=prior},
    check:value=>!JSON.stringify(value).includes(token)&&!JSON.stringify(value).includes(secret)}
  const server=https.createServer({cert,key},async(req,res)=>{
    const route=new URL(req.url,'https://127.0.0.1')
    const auth=req.headers.authorization||''
    if (!api.check(req.url)) api.leaked=true
    const payload=[]
    for await (const chunk of req) payload.push(chunk)
    const body=Buffer.concat(payload).toString()
    const send=(code,data={})=>{res.writeHead(code,{'Content-Type':'application/json'});res.end(JSON.stringify(data))}
    const action=req.method+' '+route.pathname
    api.requests.push(action)
    if (!auth.startsWith('MediaBrowser ') || !auth.includes('DeviceId="')) return send(401)
    if (action==='POST /QuickConnect/Initiate') return send(200,{Code:'123456',Secret:secret})
    if (action==='POST /Users/AuthenticateWithQuickConnect' && JSON.parse(body).Secret===secret) {
      return send(200,{AccessToken:token,User:{Id:api.user,Name:api.reflect?token:'合成账户',Policy:{IsAdministrator:!!api.admin}},ServerId:'2'.repeat(32)})
    }
    if (!auth.includes('Token="'+token+'"')) return send(401)
    if (action==='POST /Sessions/Logout') {api.logout++;return send(204)}
    if (api.redirect) {
      if (route.pathname==='/forbidden') api.redirected=true
      res.writeHead(302,{Location:'/forbidden'})
      res.end()
      return
    }
    if (api.denied) return send(api.denied)
    if (action==='GET /Items' && route.searchParams.get('userId')===api.user && route.searchParams.get('includeItemTypes')==='Audio') {
      if (api.delay) await api.delay()
      const index=Number(route.searchParams.get('startIndex'))
      return send(200,{Items:index?[{Id:'5'.repeat(32),Type:'Audio',Name:'合成 · 第二条校准音',Album:api.reflect?secret:'',Container:'wav'},
        {Id:'../../private',Type:'Audio',Name:'不得出现'}, {Id:'6'.repeat(32),Type:'Movie',Name:'不得出现'}]:
        [{Id:'4'.repeat(32),Type:'Audio',Artists:['合成信号台'],Name:'合成 · 校准音',Container:'wav',RunTimeTicks:100000000,
          ImageTags:{Primary:'not-used'},Path:'private',UserData:{Secret:secret}}],TotalRecordCount:4})
    }
    if (/^GET \/Audio\/[45]{32}\/stream$/.test(action) && route.searchParams.get('static')==='true') {
      const range=req.headers.range?.match(/^bytes=(\d+)-(\d*)$/)
      const start=Number(range?.[1]||0),end=Number(range?.[2]||api.audio.length-1)
      const data=api.audio.subarray(start,end+1)
      const headers={'Content-Type':api.mime||'audio/wav','Content-Length':data.length,'Accept-Ranges':'bytes'}
      if (range) headers['Content-Range']='bytes '+start+'-'+end+'/'+api.audio.length
      res.writeHead(range?206:200,headers)
      if (api.hold) {res.write(data.subarray(0,128));return}
      res.end(data)
      return
    }
    send(404)
  })
  await new Promise((ok,fail)=>server.once('error',fail).listen(0,'127.0.0.1',ok))
  api.base='https://127.0.0.1:'+server.address().port
  return api
}
