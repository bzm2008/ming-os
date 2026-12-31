import { chromium } from 'playwright'
import { existsSync } from 'node:fs'
import { join } from 'node:path'
const phase=process.argv[2]
if(!['rtc','webseed','rtc-pair'].includes(phase)||process.env.MING_HYBRID_ARM!=='reviewed')throw new Error('fixture guard')
const pair=phase==='rtc-pair',work=process.argv[3]
if(pair&&(!work?.startsWith('/tmp/ming-hybrid-')||process.env.MING_HYBRID_PAIR!=='1'))throw Error('pair fixture only')
const browser=await chromium.launch({executablePath:process.env.CHROME_BIN||undefined,headless:true,
  args:['--no-sandbox','--ignore-certificate-errors','--disable-features=WebRtcHideLocalIpsWithMdns',
        '--disable-background-networking','--no-default-browser-check','--no-first-run']})
try{
  const page=await browser.newPage({ignoreHTTPSErrors:true})
  page.on('pageerror',e=>console.log(JSON.stringify({event:'page-error',reason:e.message})))
  page.on('console',msg=>{if(pair&&msg.text().startsWith('PAIR:')){console.log(msg.text().slice(5));return}if(msg.type()==='error')console.log(JSON.stringify({event:'page-console',reason:msg.text().slice(0,160)}))})
  await page.goto('https://10.206.23.1:18083',{waitUntil:'networkidle'})
  await page.waitForFunction(()=>typeof window.runWitness==='function',{timeout:20000})
  const result=page.evaluate(p=>window.runWitness(p),phase)
  result.catch(()=>{})
  if(pair){
    const deadline=Date.now()+110000
    while(!existsSync(join(work,'release-browser'))&&Date.now()<deadline)await new Promise(r=>setTimeout(r,20))
    if(!existsSync(join(work,'release-browser')))throw Error('synchronized release not authorized')
    await page.waitForFunction(()=>typeof window.releaseWitness==='function',{timeout:3000})
    await page.evaluate(()=>window.releaseWitness())
    console.log(JSON.stringify({event:'released',ms:Date.now()}))
  }
  const r=await result
  console.log(JSON.stringify({event:'complete',...r}))
}finally{await browser.close()}
