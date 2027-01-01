import {chromium} from 'playwright'
if(process.env.MING_HYBRID_SPEED!=='1')throw Error('fixture only')
const browser=await chromium.launch({executablePath:process.env.CHROME_BIN,headless:true,args:['--no-sandbox','--ignore-certificate-errors','--disable-features=WebRtcHideLocalIpsWithMdns','--disable-background-networking','--no-first-run']})
try {
 const page=await browser.newPage({ignoreHTTPSErrors:true})
 page.on('pageerror',e=>console.log(JSON.stringify({event:'pageerror',reason:e.message})))
 for(let n=0;n<2;n++){
   try {await page.goto('https://10.206.23.3:18083',{waitUntil:'networkidle'});break}
   catch(e){if(n||!String(e.message).includes('ERR_NETWORK_CHANGED'))throw e
     console.log(JSON.stringify({event:'fixture_navigation_retry'}));await new Promise(r=>setTimeout(r,500))}
 }
 await page.waitForFunction(()=>typeof window.runSpeedWitness==='function',{timeout:15000})
 console.log(JSON.stringify(await page.evaluate(()=>window.runSpeedWitness())))
}finally{await browser.close()}
