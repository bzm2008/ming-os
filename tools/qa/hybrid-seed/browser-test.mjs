import { chromium } from 'playwright'
const phase=process.argv[2]
if(!['rtc','webseed'].includes(phase)||process.env.MING_HYBRID_ARM!=='reviewed')throw new Error('fixture guard')
const browser=await chromium.launch({executablePath:process.env.CHROME_BIN||undefined,headless:true,
  args:['--no-sandbox','--ignore-certificate-errors','--disable-features=WebRtcHideLocalIpsWithMdns',
        '--disable-background-networking','--no-default-browser-check','--no-first-run']})
try{
  const page=await browser.newPage({ignoreHTTPSErrors:true})
  page.on('pageerror',e=>console.log(JSON.stringify({event:'page-error',reason:e.message})))
  page.on('console',msg=>{if(msg.type()==='error')console.log(JSON.stringify({event:'page-console',reason:msg.text().slice(0,160)}))})
  await page.goto('https://10.206.23.1:18083',{waitUntil:'networkidle'})
  await page.waitForFunction(()=>typeof window.runWitness==='function',{timeout:20000})
  const r=await page.evaluate(p=>window.runWitness(p),phase)
  console.log(JSON.stringify({event:'complete',...r}))
}finally{await browser.close()}
