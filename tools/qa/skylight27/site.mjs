// Load the reviewed website controllers, never server.js or a production .env.
// Local synthetic storage, quotas and model transport. No vendor or DB connection.
import {createRequire, registerHooks} from 'node:module'
import {randomBytes} from 'node:crypto'
import {pathToFileURL} from 'node:url'
import {resolve, basename} from 'node:path'
import {createInterface} from 'node:readline'
import net from 'node:net'

const site = pathToFileURL(resolve(process.argv[2])+'/')
const require = createRequire(site)
const express = require('express')
process.env.JWT_SECRET = randomBytes(48).toString('hex')
const {connect} = net.Socket.prototype
net.Socket.prototype.connect = function (...args) {
  const opt = Array.isArray(args[0]) ? args[0][0] : args[0]
  if (opt?.host !== '127.0.0.1') throw Error('external transport disabled')
  return connect.apply(this,args)
}
let mode = 'free'
const user = {id: 27001, username:'合成桌面', is_member:false}
const dal = {
  async hotQuery(sql) {
    if (/SELECT \* FROM users WHERE id/.test(sql)) return [[user]]
    if (/CREATE TABLE IF NOT EXISTS user_package_entitlements/.test(sql)) return [[]]
    if (sql.includes('FROM user_package_entitlements')) {
      return [mode==='paid' && !sql.includes('briefly') ? [{entitlement_type:'pro'}] : []]
    }
    throw Error('unexpected storage operation')
  }
}
const devices = new Map()
const store = {
  async write(code,value) { devices.set(code,value) },
  async read(code) { return {backend:'memory',record:devices.get(code)} },
  async consume(code) { const obj=devices.get(code); devices.delete(code); return obj }
}
let requests=0
async function model(body) {
  if (body.model !== (mode==='paid'?'auto':'free')) throw Error('unverified model')
  if (body.metadata?.request_id?.length !== 32) throw Error('request id')
  requests++
  const system=String(body.messages[0].content)
  const content = system.includes('本地音乐关键词') ? '{"query":"合成","playlist":true}' :
    system.includes('引文整理') ? '{"topic":"测试","points":["合成"]}' : '合成响应'
  const response = {ok:true,attempts:[],model:'fixture',payload:{choices:[{message:{content}}]}}
  if (body.stream) response.stream=new ReadableStream({start(controller) {
    controller.enqueue(Buffer.from('data: '+JSON.stringify({choices:[{delta:{content}}]})+'\n\ndata: [DONE]\n\n'))
    controller.close()
  }})
  return response
}
globalThis.synthetic = {
  mingSpeechRoutes:()=>express.Router(),
  softwareTierQuota:async()=>({budget_rmb:100,used_rmb:0,remaining_rmb:100,exhausted:false}),
  softwareTierAutoQuota:async()=>({configured:true,limit:10,used:0,remaining:10,exhausted:false}),
  softwareAutoQuota:async()=>({monthly_limit:10,monthly_used:0,monthly_remaining:10,exhausted:false}),
  readCredit:async()=>({balanceRmb:mode==='payg'?1:0}),
  withSoftwareConcurrency:async()=>async()=>{},
  SOFTWARE_AUTO_PREFERENCE:['fixture'],
  ensureHealthFresh:()=>{},
  getListedProduct:async()=>({is_free:true}),
  paidModelAvailability:async()=>[],
  freeTierModelList:()=>({data:[{id:'free',available:true}]}),
  softwareModelContext:()=>({tokens:131072,label:'128K'}), CONTEXT_REJECT_RATIO:.9,
  contextLimitViolation:()=>false,
  prepareBody:body=>({body,hits:0}),
  reserveFreeAutoCall:async()=>({granted:true,remaining:9,reservationId:1}),
  reserveTierAutoCall:async()=>({granted:true,remaining:9,reservationId:2}),
  settleTierAutoCall:async()=>{}, markTierAutoCallProgress:async()=>{}, parseStreamUsage:()=>({}),
  callSoftwareFree:async(_dal,body)=>model(body),callSoftwareAuto:model
}
const allowed = new Set(['routes/devApi.js','routes/papyrus.js','middleware/auth.js','config/softwareTiers.js',
  'config/paidModelPrices.js','config/packagePlans.js','services/papyrusPlanAccess.js',
  'services/softwareReasoning.js','services/softwarePaidPool.js'])
// Only dependencies outside the reviewed set are replaced. Resolve the real
// softwareTierForUser / resolvePaidRequest against the synthetic DAL and prices.
registerHooks({
  resolve(specifier,context,next) {
    if (!context.parentURL?.startsWith(site.href) || !specifier.startsWith('.')) return next(specifier,context)
    const url = new URL(specifier,context.parentURL)
    if (allowed.has(url.href.slice(site.href.length))) return next(specifier,context)
    return {url:'fixture:'+basename(url.pathname),shortCircuit:true}
  },
  load(url,context,next) {
    if (url.startsWith('fixture:')) {
      const names = {
        'redis.js':'getRedis', 'database.js':'', 'providerSecret.js':'decryptSecret',
        'adminCheck.js':'resolveIsAdmin','openaiStream.js':'consumeOpenAIStream streamResultToPayload',
        'reasoningModels.js':'applyReasoningMaxTokensFloor','modelCatalog.js':'contextWindowForModel contextWindowTokensForModel',
        'feedbackService.js':'saveWebsiteFeedback', 'mingSpeech.js':'mingSpeechRoutes',
        'devApiService.js':'callListedModel createApiKey updateApiKeyMode dashboardForUser deleteApiKey listApiKeys listModelProducts getListedProduct apiAccessForUser touchApiKey usageForUser userFromApiKey ensureDevApiTables papyrusQuota',
        'newApiClient.js':'buildSsoUrl buildTicketSsoUrl ensureNewApiAccount getAccount getConfig',
        'aiProviderClient.js':'getPersistedNewApiAutoStatus callImageGenerationJson getAiModelForProduct',
        'softwareFreeModel.js':'callSoftwareFree freePoolHasModel', 'softwareConcurrency.js':'withSoftwareConcurrency',
        'softwareModelContext.js':'contextLimitViolation softwareModelContext CONTEXT_REJECT_RATIO',
        'chatBilling.js':'hasChatContent markChatChargeProgress',
        'balanceService.js':'debitFen creditFen withBalanceTransaction', 'imageTaskService.js':'submitImageTask getImageTask',
        'softwareCredit.js':'debitCredit creditCredit readCredit','blocklist.js':'prepareBody blockedResponse',
        'softwareSettlement.js':'markReservationProgress releasePaidReservation reservePaidRequest settlePaidReservation',
        'softwareAutoPool.js':'SOFTWARE_AUTO_PREFERENCE autoPoolModels readInventory callSoftwareAuto ensureHealthFresh freeTierModelList markTierAutoCallProgress parseStreamUsage readHealth releaseTierAutoCall reserveFreeAutoCall reserveTierAutoCall settleTierAutoCall softwareAutoQuota softwareTierAutoQuota'
      }[url.slice(8)]
      if (names===undefined) throw Error('unreviewed dependency '+url)
      const source = 'export default null;'+names.split(' ').filter(Boolean).map(name=>
        'export const '+name+'=globalThis.synthetic.'+name+'??(()=>{throw Error("unexpected '+name+'")});').join('')
      return {format:'module',source,shortCircuit:true}
    }
    const mod=next(url,context)
    if (url === new URL('services/softwarePaidPool.js',site).href) {
      // Skip private credit/health operations in the source module. Its
      // entitlement lookup, pricing and requested-model checks run unchanged.
      let source=String(mod.source)
      for (const name of ['softwareTierQuota','paidModelAvailability']) {
        const marker='export async function '+name+'('
        if (!source.includes(marker)) throw Error('unexpected '+name+' declaration')
        source=source.replace(marker,'export const '+name+'=globalThis.synthetic.'+name+'; async function unused_'+name+'(')
      }
      return {...mod,source}
    }
    return mod
  }
})
const {default:devApi} = await import(new URL('routes/devApi.js',site))
const {papyrusDeviceRoutes} = await import(new URL('routes/papyrus.js',site))
const {generateToken,authenticateToken} = await import(new URL('middleware/auth.js',site))
const app=express()
app.use(express.json({limit:'2mb'}))
app.use('/api/ming-agent/auth',papyrusDeviceRoutes(dal,{store,client:'ming-agent',
  authorizePath:'/device/authorize',verificationOrigin:'https://sca-hub.cn'}))
// Synthetic structured-answer companion for the pre-contract site checkout.
// No old chat route. The real included-budget controller is tested separately.
app.post('/api/dev-api/software-auto/v1/ming-os/chat/completions',authenticateToken,async(req,res)=>{
  if (mode!=='free'||req.body.model!=='free') return res.sendStatus(404)
  res.set('X-Scallion-Billing-Source','free')
  res.set('X-Request-ID',req.get('Idempotency-Key'))
  const answer=await model(req.body)
  if (!answer.stream) return res.json(answer.payload)
  res.type('text/event-stream')
  for await (const chunk of answer.stream) res.write(chunk)
  res.end()
})
app.use('/api/dev-api',devApi(dal))
const server=app.listen(0,'127.0.0.1')
await new Promise(resolve=>server.once('listening',resolve))
const origin='http://127.0.0.1:'+server.address().port
function output(value) { process.stdout.write(JSON.stringify(value)+'\n') }
output({origin})
const deadline=setTimeout(()=>process.exit(2),90000)
for await (const line of createInterface({input:process.stdin})) {
  const command=JSON.parse(line)
  if (command.approve) {
    const {request}=await import('node:http')
    const status=await new Promise((resolve,reject)=>{
      const req=request(origin+'/api/ming-agent/auth/approve',{method:'POST',headers:{
        'Content-Type':'application/json',Authorization:'Bearer '+generateToken(user)}},response=>{
        response.resume()
        resolve(response.statusCode)
      })
      req.once('error',reject)
      req.end(JSON.stringify({deviceCode:command.approve}))
    })
    output({status})
  } else if (['free','paid','payg'].includes(command.mode)) {
    mode=command.mode
    output({mode,requests})
  } else throw Error('unknown test command')
}
clearTimeout(deadline)
server.closeAllConnections()
server.close()
