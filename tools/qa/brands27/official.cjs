// Use the publisher's normal visible download control with an empty isolated
// browser context. Never generate a token or persist a short-lived URL.
const {chromium}=require('playwright-core');
const fs=require('node:fs');
const path=require('node:path');
const expected='https://wps-linux-personal.wpscdn.cn/wps/download/ep/Linux2023/30327/wps-office_12.1.2.30327.AK.preread.sw.Personal_873350_amd64.deb';
const site='https://linux.wps.cn/';
const hosts=new Set(['linux.wps.cn','www.wps.cn','dl.op.wpscdn.cn','cdnjs.cloudflare.com','wps-linux-personal.wpscdn.cn']);
let phase='boundary';
async function check() {
  const output=process.argv[2];
  if(process.env.RUNNER_ENVIRONMENT!=='github-hosted' || process.getuid()===0 ||
     path.resolve(output)!==path.join(process.env.RUNNER_TEMP,'packet','official.deb') ||
     fs.existsSync(output)) throw Error();
  phase='sandboxed-browser';
  const browser=await chromium.launch({executablePath:'/usr/bin/google-chrome',headless:true,chromiumSandbox:true});
  try {
    const context=await browser.newContext({acceptDownloads:true,locale:'zh-CN',serviceWorkers:'block'});
    await context.route('**/*',route=>{
      const u=new URL(route.request().url());
      if(u.protocol!=='https:' || u.port || u.username || u.password || !hosts.has(u.hostname) ||
         route.request().method()!=='GET' || (u.hostname==='wps-linux-personal.wpscdn.cn' && u.origin+u.pathname!==expected))
         return route.abort();
      return route.continue();
    });
    const page=await context.newPage();
    phase='official-page';
    const response=await page.goto(site,{waitUntil:'domcontentloaded',timeout:40000});
    if(!response.ok() || !['linux.wps.cn','www.wps.cn'].includes(new URL(page.url()).hostname)) throw Error();
    phase='download-dialog';
    await page.locator('#banner_btn').click({timeout:15000});
    phase='exact-x64-deb';
    const button=page.locator('.version_ul li').filter({hasText:/64位\s*Deb格式/i}).locator('a:visible');
    if(!String(await button.getAttribute('onclick',{timeout:15000})).includes(expected)) throw Error();
    phase='publisher-response';
    const received=new Promise((resolve,reject)=>{
      for(const p of context.pages()) p.once('download',resolve);
      context.on('page',p=>p.once('download',resolve));
      setTimeout(()=>reject(Error()),75000).unref();
    });
    await button.click({timeout:15000});
    const download=await received;
    const u=new URL(download.url());
    if(u.origin+u.pathname!==expected || u.username || u.password || u.hash) throw Error();
    phase='save-transfer';
    await download.saveAs(output);
    process.stdout.write('official-browser-download\n');
  } finally { await browser.close(); }
}
check().catch(()=>{process.stderr.write('official-browser-stop:'+phase+'\n');process.exitCode=1;});
