import {chromium} from 'playwright'
import {existsSync} from 'node:fs'
import {join} from 'node:path'
if(process.env.MING_HYBRID_SPEED!=='1')throw Error('fixture only')
const browser=await chromium.launch({executablePath:process.env.CHROME_BIN,headless:true,args:['--no-sandbox','--ignore-certificate-errors','--disable-features=WebRtcHideLocalIpsWithMdns','--disable-background-networking','--no-first-run']})
try {
 const page=await browser.newPage({ignoreHTTPSErrors:true})
 page.on('console',msg=>{if(msg.text().startsWith('ADAPT:'))console.log(msg.text().slice(6))})
 page.on('pageerror',e=>console.log(JSON.stringify({event:'pageerror',reason:e.message})))
 for(let n=0;n<2;n++){
   try {await page.goto('https://10.206.23.3:18083',{waitUntil:'networkidle'});break}
   catch(e){if(n||!String(e.message).includes('ERR_NETWORK_CHANGED'))throw e
     console.log(JSON.stringify({event:'fixture_navigation_retry'}));await new Promise(r=>setTimeout(r,500))}
 }
 await page.waitForFunction(()=>typeof window.runSpeedWitness==='function',{timeout:15000})
 if(process.env.MING_HYBRID_DYNAMIC==='1'){
   const work=process.argv[2]
   if(!work?.startsWith('/tmp/ming-hybrid-speed-'))throw Error('fixture only')
   let ended=false,force=false,released=false,answer,error
   const result=page.evaluate(()=>window.runSpeedWitness()).then(v=>{answer=v;ended=true},e=>{error=e;ended=true})
   while(!ended){
     const next=existsSync(join(work,'force-stats-unknown'))
     if(next!==force){await page.evaluate(v=>{globalThis.__speedForceUnknown=v},next);force=next}
     if(!released&&existsSync(join(work,'release-speed'))){await page.evaluate(()=>window.releaseSpeedWitness());released=true}
     await new Promise(r=>setTimeout(r,150))
   }
   await result;if(error)throw error;console.log(JSON.stringify(answer))
 }else console.log(JSON.stringify(await page.evaluate(()=>window.runSpeedWitness())))
}finally{await browser.close()}
