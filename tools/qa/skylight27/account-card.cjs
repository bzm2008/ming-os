/** Exercise the real 铭荼 account card; no remote requests, accounts or credentials. */
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const path = require('node:path')
const {chromium} = require('playwright-core')

const root = path.resolve(__dirname, '../../../apps/ming-agent/app-chat')
const origin = 'https://account-test.invalid'
const mime = {'.css':'text/css','.html':'text/html','.mjs':'text/javascript','.js':'text/javascript',
  '.png':'image/png','.svg':'image/svg+xml','.webp':'image/webp','.woff2':'font/woff2'}
const paid = {loggedIn:true,systemManaged:true,mode:'paid',username:'合成用户',plan:{name:'合成套餐'},
  usage:{currency:'CNY',used:12,limit:12,balance:0},autoFree:{remaining:1},models:[{id:'auto'}]}

;(async()=>{
  const browser = await chromium.launch({executablePath:process.env.QA_CHROMIUM, headless:true, chromiumSandbox:true,
    args:['--no-first-run','--disable-background-networking','--disable-extensions']})
  try {
    const context = await browser.newContext({serviceWorkers:'block',locale:'zh-CN',viewport:{width:1100,height:760}})
    await context.setOffline(true)
    const page = await context.newPage()
    const faults=[], outbound=[]
    page.on('pageerror',error=>faults.push(error.message))
    let fixture=paid, reads=0
    await page.exposeFunction('testAccountRead',()=>{reads++;return fixture})
    await page.addInitScript(()=>{
      window.mingChat={getAccount:()=>window.testAccountRead(), listSessions:async()=>[], onEvent(){}}
    })
    await page.route('**/*',async route=>{
      const url=new URL(route.request().url())
      if(url.origin!==origin){outbound.push(url.origin);return route.abort()}
      const name=url.pathname.slice(1)
      if(!/^[a-z0-9._/-]+$/i.test(name)||name.split('/').includes('..')||!(path.extname(name) in mime))return route.abort()
      try {
        return await route.fulfill({contentType:mime[path.extname(name)],body:await fs.readFile(path.join(root,name))})
      } catch {
        return route.fulfill({status:404,body:''})
      }
    })
    await page.goto(origin+'/index.html')
    await page.click('#account-button',{timeout:4000})
    const card=page.locator('#account-content'), notice=card.locator('.account-balance-notice')
    const checks=[]
    const text=()=>card.innerText({timeout:4000})
    const refresh=async(value,expect)=>{
      fixture=value
      const before=reads
      await card.getByRole('button',{name:'刷新套餐与用量'}).click({timeout:4000})
      await page.waitForFunction(expect,undefined,{timeout:4000})
      assert(reads>before)
    }
    const shows=needle=>page.waitForFunction(text=>document.querySelector('#account-content').innerText.includes(text),needle,{timeout:4000})
    await shows('套餐内 Auto 剩余 1 次')
    assert.match(await text(),/套餐预算剩余\s*¥0\.00/)
    assert.doesNotMatch(await text(),/充值|可用额度/)
    assert.equal(await notice.count(),0)
    checks.push('paid-zero-budget-included-auto')
    await refresh({...paid,autoFree:{remaining:0}},"document.querySelector('.account-balance-notice')?.innerText.includes('套餐内 Auto 次数和套餐预算已用完')")
    assert.doesNotMatch(await text(),/充值/)
    checks.push('paid-both-exhausted')
    await refresh({...paid,mode:'free',plan:undefined,usage:{used:1,limit:2,remaining:1},autoFree:{remaining:1},models:[{id:'free'}]},
      "document.querySelector('#account-content').innerText.includes('Free 剩余次数')")
    assert.doesNotMatch(await text(),/套餐内 Auto|Auto 免费调用|充值|¥/)
    checks.push('free-does-not-display-auto')
    await refresh({...paid,mode:'payg',plan:undefined,usage:{currency:'CNY',balance:20},autoFree:undefined,models:[]},
      "document.querySelector('.account-balance-notice')?.innerText.includes('系统聊天不会使用这笔余额')")
    assert.doesNotMatch(await text(),/¥20|可用额度|套餐预算剩余|充值/)
    checks.push('wallet-only-not-system-entitlement')
    await refresh({...paid,systemManaged:false}, "document.querySelector('.account-balance-notice')?.innerText.includes('请前往 SCA 主站充值')")
    checks.push('standalone-billing-unchanged')
    await refresh({loggedIn:false,systemManaged:true,error:'expired'},
      "document.querySelector('#account-content').innerText.includes('打开系统账户设置')")
    assert.equal(await card.locator('.account-metrics').count(),0)
    assert.match(await page.locator('#account-status').innerText(),/登录已过期/)
    checks.push('expired-clears-account-usage')
    assert.deepEqual(faults,[])
    assert.deepEqual(outbound,[])
    console.log(JSON.stringify({ok:true,checks,synthetic:true,network:'intercepted fixture only'}))
  } finally { await browser.close() }
})().catch(error=>{console.error(error);process.exitCode=1})
